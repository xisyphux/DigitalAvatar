"""realita_live server against the OAC-side client, with a fake engine (no GPU).

Run with OAC's venv (numpy):  third_party/OpenAvatarChat/.venv/bin/python -m pytest services/realita-live/tests
"""

import asyncio
import io
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
for path in (ROOT / "services/realita-live", ROOT / "services/avatar-adapter/oac_handlers"):
    sys.path.insert(0, str(path))

from da_bridge.realita_client import RealitaClient, RealitaServiceError, describe_motions  # noqa: E402
from realita_live import library  # noqa: E402
from realita_live.server import RealitaServer  # noqa: E402

TOKEN = "secret-token"
SAMPLES = 11200


class FakeSession:
    def __init__(self, engine, width, height):
        self.engine, self.size = engine, (height, width)
        self.index, self.emitted_frames, self.num_chunks, self.open_seconds = 0, 0, 6, 0.01
        self.closed = False

    def next_audio_samples(self):
        return SAMPLES

    def step(self, samples, motion):
        self.engine.motions.append((self.index, motion))
        self.index += 1
        if self.index == 1:
            return None, {}
        frames = np.full((17, *self.size, 3), self.index, np.uint8)
        self.emitted_frames += 17
        return frames, {}

    def close(self):
        self.closed = True


class FakeEngine:
    fps, frames_per_chunk = 24, 17

    def __init__(self):
        self.motions = []
        self.sessions = []

    def open(self, image, *, width, height, seed, max_seconds, global_prompt, motion):
        assert image.startswith(b"\x89PNG") and "<Picture 1>" in global_prompt
        session = FakeSession(self, width, height)
        self.sessions.append(session)
        return session


@pytest.fixture
def service():
    engine, lib = FakeEngine(), library.load()
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    holder = {}

    async def main():
        stop = holder["stop"] = asyncio.Event()
        server = RealitaServer(lambda: engine, lib, max_pixels=384 * 640, token=TOKEN)
        await server.load()
        listener = await asyncio.start_server(server.handle, "127.0.0.1", 0)
        holder["port"] = listener.sockets[0].getsockname()[1]
        ready.set()
        async with listener:
            await stop.wait()

    thread = threading.Thread(target=lambda: loop.run_until_complete(main()), daemon=True)
    thread.start()
    assert ready.wait(5)
    yield engine, lib, holder["port"]
    loop.call_soon_threadsafe(holder["stop"].set)
    thread.join(5)


def _png(width=384, height=576):
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (width, height)).save(out, format="PNG")
    return out.getvalue()


def test_library_prompts_use_the_structured_format():
    lib = library.load()
    assert lib.global_prompt.startswith("subject_definitions:") and "retention_analysis:" in lib.global_prompt
    for motion in lib.motions.values():
        assert motion.text.startswith("[Shot 1]") and motion.text.endswith("following the reused source speech.")
    with pytest.raises(ValueError, match="chunks"):
        library.parse({"version": 1, "global": ["x"], "base": "b", "speech_clause": "c",
                       "motions": [{"id": "wave", "label": "挥手", "chunks": 99, "action": "waves"}]})


def test_session_streams_frames_and_holds_a_cue_for_its_duration(service):
    engine, lib, port = service
    assert [m["id"] for m in describe_motions("127.0.0.1", port)] == list(lib.motions)
    client = RealitaClient("127.0.0.1", port, token=TOKEN)
    try:
        ready = client.start(_png(), width=384, height=576, seed=1, max_seconds=60)
        assert ready["next_audio_samples"] == SAMPLES
        with pytest.raises(RealitaServiceError, match="INVALID"):
            client.chunk(0, np.zeros(10, np.float32), None)
        with pytest.raises(RealitaServiceError, match="UNKNOWN_MOTION"):
            client.chunk(0, np.zeros(SAMPLES, np.float32), "moonwalk")
        reply, frames = client.chunk(0, np.zeros(SAMPLES, np.float32), None)
        assert frames is None and reply["count"] == 0
        blink = lib.motions["blink"]
        reply, frames = client.chunk(1, np.zeros(SAMPLES, np.float32), "blink")
        assert frames.shape == (17, 576, 384, 3) and reply["first_frame"] == 0 and reply["motion"] == "blink"
        for index in range(2, 2 + blink.chunks):
            client.chunk(index, np.zeros(SAMPLES, np.float32), None)
    finally:
        client.close()
    texts = dict(engine.motions)
    assert texts[0] is None and texts[1] == blink.text
    # The cue holds for its chunks, then the base motion returns once.
    assert [i for i, text in engine.motions if text is not None] == [1, 1 + blink.chunks]
    assert texts[1 + blink.chunks] == lib.base


def test_service_rejects_bad_tokens_and_second_sessions(service):
    engine, _, port = service
    intruder = RealitaClient("127.0.0.1", port, token="wrong")
    with pytest.raises(RealitaServiceError, match="UNAUTHORIZED"):
        intruder.start(_png(), width=384, height=576, seed=1, max_seconds=60)
    intruder.close()
    first, second = (RealitaClient("127.0.0.1", port, token=TOKEN) for _ in range(2))
    try:
        first.start(_png(), width=384, height=576, seed=1, max_seconds=60)
        with pytest.raises(RealitaServiceError, match="BUSY"):
            second.start(_png(), width=384, height=576, seed=1, max_seconds=60)
        with pytest.raises(RealitaServiceError, match="INVALID"):
            second.request({"type": "start", "token": TOKEN, "width": 1000, "height": 1000})
    finally:
        first.close()
        second.close()
    deadline = threading.Event()
    for _ in range(50):
        if engine.sessions[0].closed:
            break
        deadline.wait(0.02)
    assert engine.sessions[0].closed  # disconnecting releases the GPU session
