"""Fit an album photo onto a Realita canvas and describe where the photo lands in the generated video."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image, ImageFilter

if TYPE_CHECKING:
    from da_bridge.flashhead_portrait_framing import WholeScene

# Canvas aspect ratios (width / height). A small fixed set keeps torch.compile shapes few and cacheable.
BUCKET_ASPECTS = (9 / 16, 2 / 3, 3 / 4, 1.0, 4 / 3, 3 / 2, 16 / 9)
_STEP = 32
_MIN_SIDE = 256
_MAX_SIDE = 1024
# A bucket may exceed the pixel budget by this much when that keeps its aspect ratio exact.
_BUDGET_SLACK = 1.03


@dataclass(frozen=True)
class CanvasPlan:
    width: int
    height: int
    left: int
    top: int
    inner_width: int
    inner_height: int

    @property
    def source(self) -> dict[str, float]:
        """The photo's rectangle inside the generated frame, normalized."""
        return {"x": self.left / self.width, "y": self.top / self.height,
                "width": self.inner_width / self.width, "height": self.inner_height / self.height}

    def scene(self) -> WholeScene:
        full = {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}
        return {"crop": full, "source": self.source}  # type: ignore[typeddict-item]

    def render(self, photo: Image.Image) -> Image.Image:
        """The photo scaled into the canvas; any margin is a blurred stretch of the photo, hidden by ``source``."""
        rgb = photo.convert("RGB")
        canvas = rgb.resize((self.width, self.height), Image.Resampling.BILINEAR).filter(
            ImageFilter.GaussianBlur(radius=max(self.width, self.height) / 24))
        canvas.paste(rgb.resize((self.inner_width, self.inner_height), Image.Resampling.LANCZOS), (self.left, self.top))
        return canvas


def bucket(aspect: float, pixels: int) -> tuple[int, int]:
    """Canvas (width, height), multiples of 32, near ``pixels`` and ``aspect``."""
    best: tuple[float, int, int] | None = None
    for width in range(_MIN_SIDE, _MAX_SIDE + 1, _STEP):
        for height in range(_MIN_SIDE, _MAX_SIDE + 1, _STEP):
            if width * height > pixels * _BUDGET_SLACK:
                continue
            score = abs(math.log(width * height / pixels)) + 2 * abs(math.log(width / height / aspect))
            if best is None or score < best[0]:
                best = (score, width, height)
    if best is None:
        raise ValueError("pixel budget is below the smallest canvas")
    return best[1], best[2]


def fit_canvas(size: tuple[int, int], pixels: int) -> CanvasPlan:
    """Contain a ``size`` (width, height) photo in the bucket whose aspect needs the least padding."""
    photo_w, photo_h = size
    if photo_w <= 0 or photo_h <= 0:
        raise ValueError("photo must have a positive size")
    aspect = photo_w / photo_h
    target = min(BUCKET_ASPECTS, key=lambda a: abs(math.log(a / aspect)))
    width, height = bucket(target, pixels)
    scale = min(width / photo_w, height / photo_h)
    inner_w = min(width, max(1, round(photo_w * scale)))
    inner_h = min(height, max(1, round(photo_h * scale)))
    return CanvasPlan(width, height, (width - inner_w) // 2, (height - inner_h) // 2, inner_w, inner_h)


@dataclass(frozen=True)
class RealitaPortrait:
    """A photo staged for one Realita session: the canvas PNG sent to the service and its still frame."""

    plan: CanvasPlan
    png: bytes
    still_bgr: np.ndarray

    @property
    def width(self) -> int:
        return self.plan.width

    @property
    def height(self) -> int:
        return self.plan.height

    @property
    def scene(self) -> WholeScene:
        return self.plan.scene()

    @classmethod
    def prepare(cls, photo: Image.Image, pixels: int) -> RealitaPortrait:
        plan = fit_canvas(photo.size, pixels)
        canvas = plan.render(photo)
        output = io.BytesIO()
        canvas.save(output, format="PNG")
        still = np.ascontiguousarray(np.asarray(canvas)[:, :, ::-1])
        return cls(plan, output.getvalue(), still)
