"""Slide decks for the PPT presenter: text extraction (python-pptx) and slide images (LibreOffice + Poppler).

Text is what the LLM reads; images are only shown to the user. Rendering is optional: without
``soffice``/``pdftoppm`` the presenter still works and the client falls back to slide text.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import itertools
import logging
import re
import shutil
import tempfile
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.exc import PackageNotFoundError

log = logging.getLogger(__name__)

PPTX_MAGIC = b"PK\x03\x04"
_PAGE_NUMBER_RE = re.compile(r"^\s*\d{1,3}\s*(?:/|／)\s*\d{1,3}\s*$")
_SPACES_RE = re.compile(r"[ \t\u3000]+")
# CJK ideographs and Latin letters: a title needs a few real words, not "3.09" or "›".
_WORD_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z]")
_GENERIC_TITLES = {"presentation", "powerpoint presentation", "演示文稿", "powerpoint 演示文稿", "幻灯片"}


class DeckError(Exception):
    """The file is not a readable .pptx deck."""


@dataclass
class Slide:
    number: int
    title: str
    text: str
    notes: str = ""
    hidden: bool = False


@dataclass
class Deck:
    deck_id: str
    file_name: str
    title: str
    slides: list[Slide]
    source_path: str = ""
    source_request_id: str | None = None
    video_slides: frozenset[int] = frozenset()
    website_slide: int | None = None
    workdir: Path | None = None
    images: dict[int, Path] = field(default_factory=dict)

    @property
    def slide_count(self) -> int:
        return len(self.slides)

    def slide(self, number: int) -> Slide | None:
        return self.slides[number - 1] if 1 <= number <= len(self.slides) else None

    def visible_numbers(self) -> list[int]:
        return [s.number for s in self.slides if not s.hidden]

    def cleanup(self) -> None:
        if self.workdir is not None:
            shutil.rmtree(self.workdir, ignore_errors=True)
            self.workdir = None
        self.images = {}


@dataclass
class _Block:
    top: int
    left: int
    text: str
    size: float
    height: int = 0

    @property
    def bottom(self) -> int:
        return self.top + max(self.height, 1)


def _clean(text: str) -> str:
    lines = (_SPACES_RE.sub(" ", line).strip() for line in text.replace("\r", "\n").replace("\v", "\n").split("\n"))
    return "\n".join(line for line in lines if line)


def _max_font_size(shape: Any) -> float:
    size = 0.0
    for paragraph in shape.text_frame.paragraphs:
        candidates = [paragraph.font.size, *(run.font.size for run in paragraph.runs)]
        for value in candidates:
            if value is not None:
                size = max(size, value.pt)
    return size


def _iter_shapes(shapes: Iterable[Any], dx: int = 0, dy: int = 0) -> Iterator[tuple[Any, int, int]]:
    for shape in shapes:
        left = (shape.left or 0) + dx
        top = (shape.top or 0) + dy
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            yield from _iter_shapes(shape.shapes, dx, dy)
        else:
            yield shape, top, left


def _blocks(slide: Any) -> list[_Block]:
    blocks: list[_Block] = []
    for shape, top, left in _iter_shapes(slide.shapes):
        height = shape.height or 0
        if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
            text = _clean(shape.text_frame.text)
            if text:
                blocks.append(_Block(top, left, text, _max_font_size(shape), height))
        elif getattr(shape, "has_table", False) and shape.has_table:
            rows = [" | ".join(_clean(cell.text).replace("\n", " ") for cell in row.cells) for row in shape.table.rows]
            text = "\n".join(row for row in rows if row.strip(" |"))
            if text:
                blocks.append(_Block(top, left, text, 0.0, height))
        elif getattr(shape, "has_chart", False) and shape.has_chart:
            chart = shape.chart
            title = _clean(chart.chart_title.text_frame.text) if chart.has_title else ""
            blocks.append(_Block(top, left, f"[图表] {title}".strip(), 0.0, height))
    return blocks


def _same_row(a: _Block, b: _Block) -> bool:
    overlap = min(a.bottom, b.bottom) - max(a.top, b.top)
    return overlap > 0.5 * min(a.bottom - a.top, b.bottom - b.top)


def _reading_text(blocks: list[_Block]) -> str:
    """Rows of vertically overlapping boxes, top to bottom, each read left to right.

    Keeps a big number next to the unit set beside it ("40.28 万人"), which a plain top-then-left
    sort splits onto different lines because the two boxes start at different heights.
    """
    rows: list[list[_Block]] = []
    for block in sorted(blocks, key=lambda b: (b.top, b.left)):
        row = next((r for r in rows if any(_same_row(block, other) for other in r)), None)
        if row is None:
            rows.append([block])
        else:
            row.append(block)
    lines = []
    for row in sorted(rows, key=lambda r: min(b.top for b in r)):
        parts = sorted(row, key=lambda b: b.left)
        line = parts[0].text
        for previous, part in itertools.pairwise(parts):
            line += (" " if len(previous.text) <= 8 else " | ") + part.text
        lines.append(line)
    return "\n".join(lines)


def _notes(slide: Any) -> str:
    if not slide.has_notes_slide:
        return ""
    frame = slide.notes_slide.notes_text_frame
    return _clean(frame.text) if frame is not None else ""


def _title_of(blocks: list[_Block]) -> str:
    """Largest-font block with at least four word characters (decorative numbers and arrows are skipped)."""
    candidates = [b for b in blocks if len(_WORD_CHAR_RE.findall(b.text)) >= 4 and len(b.text) <= 80] or [
        b for b in blocks if _WORD_CHAR_RE.search(b.text)]
    if not candidates:
        return ""
    best = max(candidates, key=lambda b: (b.size, -b.top))
    return best.text.replace("\n", " ")[:120]


def parse_pptx(data: bytes, *, file_name: str, deck_id: str, max_slide_chars: int = 1500) -> Deck:
    """Extract per-slide titles, text and notes. Text repeated on most slides (headers, footers) is dropped."""
    if not data.startswith(PPTX_MAGIC):
        raise DeckError("not a .pptx file")
    try:
        presentation = Presentation(io.BytesIO(data))
    except (PackageNotFoundError, KeyError, ValueError) as exc:
        raise DeckError(f"cannot read deck: {exc.__class__.__name__}") from exc

    raw: list[tuple[list[_Block], str, bool]] = []
    for slide in presentation.slides:
        hidden = slide._element.get("show") == "0"
        raw.append((_blocks(slide), _notes(slide), hidden))

    # Headers/footers such as "公司名 / 章节" or the deck name repeat on most slides and drown the content.
    counts: Counter[str] = Counter()
    for blocks, _, _ in raw:
        counts.update({b.text for b in blocks})
    threshold = max(3, int(len(raw) * 0.4)) if len(raw) >= 5 else len(raw) + 1
    boilerplate = {text for text, n in counts.items() if n >= threshold}

    slides: list[Slide] = []
    for number, (blocks, notes, hidden) in enumerate(raw, start=1):
        content = [b for b in blocks if b.text not in boilerplate and not _PAGE_NUMBER_RE.match(b.text)]
        text = _reading_text(content)
        if len(text) > max_slide_chars:
            text = text[:max_slide_chars] + "…"
        slides.append(Slide(number=number, title=_title_of(content), text=text, notes=notes[:max_slide_chars],
                            hidden=hidden))

    core_title = (presentation.core_properties.title or "").strip()
    title = core_title if core_title.lower() not in _GENERIC_TITLES else ""
    if not title and slides:
        title = slides[0].title or Path(file_name).stem
    return Deck(deck_id=deck_id, file_name=file_name, title=title[:200] or Path(file_name).stem, slides=slides)


async def _run(cmd: list[str], timeout_s: float) -> None:
    proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout_s)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.wait()
        raise
    if proc.returncode != 0:
        raise DeckError(f"{Path(cmd[0]).name} exited {proc.returncode}: {stderr.decode(errors='replace')[-300:]}")


def renderer_available(soffice: str, pdftoppm: str) -> bool:
    return all(shutil.which(tool) is not None for tool in (soffice, pdftoppm, _pdfinfo_for(pdftoppm)))


def _pdfinfo_for(pdftoppm: str) -> str:
    """``pdfinfo`` ships with ``pdftoppm`` (Poppler); look for it next to the configured binary."""
    sibling = Path(pdftoppm).with_name("pdfinfo")
    return str(sibling) if sibling.parent != Path(".") else "pdfinfo"


async def _pdf_pages(pdfinfo: str, pdf: Path, timeout_s: float) -> int:
    proc = await asyncio.create_subprocess_exec(pdfinfo, str(pdf), stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.DEVNULL)
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout_s)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        raise
    match = re.search(r"^Pages:\s+(\d+)", stdout.decode(errors="replace"), re.MULTILINE)
    if match is None:
        raise DeckError("pdfinfo did not report a page count")
    return int(match.group(1))


PageCallback = Callable[[int, Path], Awaitable[None]]


async def render_slides(pptx_path: Path, out_dir: Path, *, slide_count: int, visible: list[int], soffice: str,
                        pdftoppm: str, width: int, timeout_s: float, priority: list[int] | None = None,
                        on_page: PageCallback | None = None, parallel: int = 4) -> dict[int, Path]:
    """PPTX → PDF (LibreOffice), then one PNG per slide (Poppler), keyed by 1-based slide number.

    Pages are rasterised ``parallel`` at a time, slides in ``priority`` first, and each finished
    slide is reported through ``on_page`` so the client can show it before the whole deck is done.
    LibreOffice skips hidden slides when exporting, so pages map to visible slides unless the page
    count equals the full slide count.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s

    def remaining() -> float:
        return max(1.0, deadline - loop.time())

    with tempfile.TemporaryDirectory(prefix="da-lo-") as profile:
        await _run([
            soffice, f"-env:UserInstallation=file://{profile}", "--headless", "--norestore", "--nologo",
            "--convert-to", "pdf", "--outdir", str(out_dir), str(pptx_path),
        ], remaining())
    pdf = out_dir / (pptx_path.stem + ".pdf")
    if not await asyncio.to_thread(pdf.exists):
        raise DeckError("LibreOffice produced no PDF")
    pages = await _pdf_pages(_pdfinfo_for(pdftoppm), pdf, remaining())
    if pages == slide_count:
        numbers = list(range(1, slide_count + 1))
    elif pages == len(visible):
        numbers = visible
    else:
        raise DeckError(f"PDF has {pages} pages for {slide_count} slides")
    page_of = {number: page for page, number in enumerate(numbers, start=1)}
    first = [n for n in (priority or []) if n in page_of]
    order = first + [n for n in numbers if n not in first]

    images: dict[int, Path] = {}
    gate = asyncio.Semaphore(max(1, parallel))

    async def rasterise(number: int) -> None:
        page = page_of[number]
        target = out_dir / f"slide-{number}"
        async with gate:
            await _run([pdftoppm, "-png", "-singlefile", "-f", str(page), "-l", str(page), "-scale-to-x", str(width),
                        "-scale-to-y", "-1", str(pdf), str(target)], remaining())
        images[number] = target.with_suffix(".png")
        if on_page is not None:
            await on_page(number, images[number])

    try:
        await asyncio.gather(*(rasterise(n) for n in order))
    finally:
        await asyncio.to_thread(pdf.unlink, True)
    return images
