import io
import threading

import httpx
import pytest
from da_bridge import flashhead_portrait_framing as framing
from da_bridge import session_portraits as portraits
from da_bridge.session_portraits import PendingPortraits, mount_portrait_routes
from fastapi import FastAPI
from PIL import Image

_ROUTE = "/internal/v1/portraits/rtc-a"
_AUTH = {"Authorization": "Bearer test-key", "Content-Type": "image/png"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _client(app: FastAPI, host: str = "127.0.0.1") -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(host, 10001)), base_url="http://local")


def _png(size: tuple[int, int] = (1200, 800)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, "orange").save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.anyio
async def test_routes_are_loopback_only_and_require_internal_bearer():
    app = FastAPI()
    store = PendingPortraits()
    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: content)
    async with _client(app, "192.0.2.10") as remote:
        assert (await remote.put(_ROUTE, headers=_AUTH, content=_png())).status_code == 404
    async with _client(app) as local:
        assert (await local.put(_ROUTE, content=_png())).status_code == 401
        assert (await local.delete(_ROUTE)).status_code == 401
        assert (await local.put("/internal/v1/portraits/!invalid", headers=_AUTH, content=_png())).status_code == 422
    assert store.take("rtc-a") is None


@pytest.mark.anyio
async def test_put_normalizes_and_is_one_use_for_the_exact_rtc_id():
    app = FastAPI()
    store = PendingPortraits(capacity=1)
    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: content)
    async with _client(app) as client:
        assert (await client.put(_ROUTE, headers=_AUTH, content=_png())).status_code == 204
        assert (await client.put(_ROUTE, headers=_AUTH, content=_png())).status_code == 409
        assert (await client.put("/internal/v1/portraits/rtc-b", headers=_AUTH, content=_png())).status_code == 409
        assert store.take("rtc-a-reconnect") is None
        result = store.take("rtc-a")
        assert result is not None
        with Image.open(io.BytesIO(result)) as normalized:
            assert normalized.format == "JPEG" and normalized.mode == "RGB"
            assert normalized.size == (1024, 683)
        assert store.take("rtc-a") is None
        assert (await client.put(_ROUTE, headers=_AUTH, content=_png())).status_code == 204
        assert (await client.delete(_ROUTE, headers=_AUTH)).status_code == 204
        assert (await client.delete(_ROUTE, headers=_AUTH)).status_code == 204
        assert store.take("rtc-a") is None


@pytest.mark.anyio
async def test_uploaded_photo_is_oriented_before_framing_and_encoding():
    app = FastAPI()
    store = PendingPortraits()

    def frame_image(image: Image.Image) -> Image.Image:
        assert image.mode == "RGB" and image.size == (1000, 1400)
        return image.crop((90, 30, 690, 630))

    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: content, frame_image=frame_image)
    jpeg = io.BytesIO()
    exif = Image.Exif()
    exif[274] = 6  # Rotate 90° clockwise for display.
    Image.new("RGB", (1400, 1000), "orange").save(jpeg, format="JPEG", exif=exif)
    headers = {**_AUTH, "Content-Type": "image/jpeg"}

    async with _client(app) as client:
        assert (await client.put(_ROUTE, headers=headers, content=jpeg.getvalue())).status_code == 204

    result = store.take("rtc-a")
    assert result is not None
    with Image.open(io.BytesIO(result)) as normalized:
        assert normalized.size == (600, 600)
        assert not normalized.getexif()


@pytest.mark.anyio
async def test_manual_framing_preserves_the_square_without_detection():
    app = FastAPI()
    store = PendingPortraits()

    def unexpected_detection(_image: Image.Image) -> Image.Image:
        pytest.fail("manual framing must bypass automatic detection")

    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: content,
                         frame_image=unexpected_detection)
    manual_route = f"{_ROUTE}?framing=manual"
    async with _client(app) as client:
        assert (await client.put(f"{_ROUTE}?framing=other", headers=_AUTH, content=_png())).status_code == 422
        assert (await client.put(manual_route, headers=_AUTH, content=_png())).status_code == 422
        assert (await client.put(manual_route, headers=_AUTH, content=_png((700, 700)))).status_code == 204

    result = store.take("rtc-a")
    assert result is not None
    with Image.open(io.BytesIO(result)) as normalized:
        assert normalized.size == (700, 700)


@pytest.mark.anyio
async def test_put_bounds_and_checks_image_before_model_preparation(monkeypatch):
    app = FastAPI()
    store = PendingPortraits()
    prepared = []

    def prepare(payload: bytes) -> bytes:
        prepared.append(payload)
        return payload

    mount_portrait_routes(app, "test-key", store=store, prepare=prepare)
    monkeypatch.setattr(portraits, "MAX_PORTRAIT_BYTES", 65536)
    async with _client(app) as client:
        assert (await client.put(_ROUTE, headers=_AUTH, content=b"x" * 65537)).status_code == 413
        assert (await client.put(_ROUTE, headers=_AUTH, content=b"invalid")).status_code == 422
        assert (await client.put(_ROUTE, headers=_AUTH, content=_png((4097, 25)))).status_code == 422
        response = await client.put(_ROUTE, headers={**_AUTH, "Content-Type": "image/jpeg"}, content=_png())
        assert response.status_code == 422
    assert prepared == []
    assert store.take("rtc-a") is None


@pytest.mark.anyio
async def test_model_failure_leaves_no_pending_portrait():
    app = FastAPI()
    store = PendingPortraits()

    def prepare(_payload: bytes) -> bytes:
        raise RuntimeError("details stay on the server")

    mount_portrait_routes(app, "test-key", store=store, prepare=prepare)
    async with _client(app) as client:
        response = await client.put(_ROUTE, headers=_AUTH, content=_png())
        assert response.status_code == 502
        assert response.json() == {"detail": "could not prepare portrait"}
    assert store.take("rtc-a") is None


@pytest.mark.anyio
@pytest.mark.parametrize("has_face", (False, True))
async def test_painting_stages_cpu_context_with_explicit_renderer_echo(has_face):
    app = FastAPI()
    store = PendingPortraits()
    portrait = object()
    mapping = ({"crop": {"x": 0, "y": 0, "width": 1, "height": 1},
                "face": {"x": .25, "y": .15, "width": .5, "height": .33},
                "source": {"x": 0, "y": 0, "width": 1, "height": 1},
                "regions": [{"x": .4, "y": .35, "width": .19, "height": .1}]} if has_face else None)

    def paint(image, region):
        assert image.mode == "RGB" and image.size == (331, 501)
        assert region == (.25, .1, .5, .5)
        return portrait, mapping

    def gpu_prepare(_bytes):
        pytest.fail("painting must bypass GPU portrait preparation")

    mount_portrait_routes(app, "test-key", store=store, prepare=gpu_prepare, prepare_painting=paint)
    route = f"{_ROUTE}?layout=scene&renderer=painting&face_region=.25,.1,.5,.5"
    async with _client(app) as client:
        params = {"headers": _AUTH, "content": _png((331, 501))}
        assert (await client.put(f"{_ROUTE}?renderer=painting", **params)).status_code == 422
        assert (await client.put(f"{_ROUTE}?layout=scene&renderer=other", **params)).status_code == 422
        response = await client.put(route, **params)
        assert response.status_code == 200
        assert response.json() == {"portrait_overlay": mapping, "portrait_renderer": "painting"}
        assert store.take("other-rtc") is None
        assert store.take("rtc-a") is portrait
        assert store.take("rtc-a") is None


def test_pending_photo_expires_and_frees_its_slot(monkeypatch):
    expired = threading.Event()
    timer = threading.Timer

    def track_timer(interval, callback):
        def wrapped():
            callback()
            expired.set()

        return timer(interval, wrapped)

    monkeypatch.setattr(portraits.threading, "Timer", track_timer)
    store = PendingPortraits(ttl_s=0.01, capacity=1)
    assert store.put("expired", b"old")
    assert expired.wait(timeout=1)
    assert store.take("expired") is None
    assert store.put("current", b"new")
    assert store.take("current") == b"new"


@pytest.mark.anyio
async def test_overlay_response_maps_exif_corrected_image_to_encoded_square(monkeypatch):
    app = FastAPI()
    store = PendingPortraits()

    def detect(image: Image.Image):
        assert image.size == (300, 500)
        return [(180, 115, 220, 155)]

    monkeypatch.setattr(framing, "_detect_faces", detect)
    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: content,
                         frame_overlay=framing.frame_session_portrait_overlay)
    jpeg = io.BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (500, 300), "orange").save(jpeg, format="JPEG", exif=exif)

    async with _client(app) as client:
        response = await client.put(f"{_ROUTE}?layout=overlay", content=jpeg.getvalue(),
                                    headers={**_AUTH, "Content-Type": "image/jpeg"})

    assert response.status_code == 200
    overlay = response.json()["portrait_overlay"]
    assert overlay["crop"] == pytest.approx({"x": 148 / 300, "y": 90 / 500,
                                             "width": 104 / 300, "height": 104 / 500})
    assert overlay["face"] == pytest.approx({"x": 32 / 104, "y": 25 / 104,
                                             "width": 40 / 104, "height": 40 / 104})
    result = store.take("rtc-a")
    assert result is not None
    with Image.open(io.BytesIO(result)) as normalized:
        assert normalized.size == (104, 104)
        assert not normalized.getexif()


@pytest.mark.anyio
@pytest.mark.parametrize("faces", [[], [(10, 10, 80, 90), (300, 300, 400, 400)], [(10, 10, 30, 30)]])
async def test_overlay_without_usable_single_face_stages_audio_only(monkeypatch, faces):
    app = FastAPI()
    store = PendingPortraits(capacity=1)

    def unexpected_gpu_prep(_payload: bytes):
        pytest.fail("an unlocated face must never be sent to FlashHead photo preparation")

    monkeypatch.setattr(framing, "_detect_faces", lambda _image: faces)
    mount_portrait_routes(app, "test-key", store=store, prepare=unexpected_gpu_prep,
                         frame_overlay=framing.frame_session_portrait_overlay)
    route = f"{_ROUTE}?layout=overlay"
    photo = _png((512, 512))

    async with _client(app) as client:
        response = await client.put(route, headers=_AUTH, content=photo)
        assert response.status_code == 200
        assert response.json() == {"portrait_overlay": None}
        assert (await client.put(route, headers=_AUTH, content=photo)).status_code == 409
        assert store.take("rtc-a") is None  # default rendering/audio path; releases the reservation
        assert (await client.put(route, headers=_AUTH, content=photo)).status_code == 200
        assert (await client.delete(_ROUTE, headers=_AUTH)).status_code == 204


@pytest.mark.anyio
async def test_overlay_manual_uses_entire_upload_while_full_remains_204(monkeypatch):
    app = FastAPI()
    store = PendingPortraits()
    monkeypatch.setattr(framing, "_detect_faces", lambda _image: [(350, 70, 390, 110)])
    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: content,
                         frame_image=framing.frame_session_portrait,
                         frame_overlay=framing.frame_session_portrait_overlay)
    photo = _png((512, 512))

    async with _client(app) as client:
        manual_route = f"{_ROUTE}?framing=manual&layout=overlay"
        assert (await client.put(manual_route, headers=_AUTH, content=_png())).status_code == 422
        automatic = await client.put(_ROUTE, headers=_AUTH, content=photo)
        assert automatic.status_code == 204 and not automatic.content
        assert (await client.delete(_ROUTE, headers=_AUTH)).status_code == 204
        manual = await client.put(manual_route, headers=_AUTH, content=photo)
        assert manual.status_code == 200

    assert manual.json()["portrait_overlay"]["crop"] == {"x": 0, "y": 0, "width": 1, "height": 1}
    result = store.take("rtc-a")
    assert result is not None
    with Image.open(io.BytesIO(result)) as normalized:
        assert normalized.size == (512, 512)


@pytest.mark.anyio
@pytest.mark.parametrize("region", ["1,2", "0,0,1,nan", "0,0,inf,0.5", "-0.1,0,1,1", "0,0,0,1", "0.5,0,0.6,1"])
async def test_scene_rejects_invalid_face_region(region):
    app = FastAPI()
    store = PendingPortraits()

    def unexpected_scene(_image, _region):
        pytest.fail("scene processing must not run with an invalid face region")

    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: content, frame_scene=unexpected_scene)
    async with _client(app) as client:
        response = await client.put(_ROUTE, params={"layout": "scene", "face_region": region},
                                    headers=_AUTH, content=_png())
        assert response.status_code == 422


@pytest.mark.anyio
async def test_scene_hint_applies_to_entire_upright_image_and_returns_source_rect():
    app = FastAPI()
    store = PendingPortraits()
    mapping = {
        "crop": {"x": 0, "y": 0, "width": 1, "height": 1},
        "face": {"x": 0.45, "y": 0.20, "width": 0.30, "height": 0.35},
        "source": {"x": 0.25, "y": 0, "width": 0.5, "height": 1},
    }

    def frame_scene(image, region):
        assert image.size == (600, 1200) and image.mode == "RGB"
        assert region == (0.4, 0.1, 0.5, 0.5)
        return Image.new("RGB", (512, 512), "orange"), mapping

    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: content, frame_scene=frame_scene)
    jpeg = io.BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (1200, 600), "orange").save(jpeg, format="JPEG", exif=exif)
    headers = {**_AUTH, "Content-Type": "image/jpeg"}
    async with _client(app) as client:
        response = await client.put(_ROUTE, params={"layout": "scene", "face_region": "0.4,0.1,0.5,0.5"},
                                    headers=headers, content=jpeg.getvalue())
        assert response.status_code == 200
        assert response.json() == {"portrait_overlay": mapping}
        assert (await client.put(_ROUTE, params={"layout": "scene", "framing": "manual"},
                                 headers=headers, content=jpeg.getvalue())).status_code == 422

    result = store.take("rtc-a")
    assert result is not None
    with Image.open(io.BytesIO(result)) as normalized:
        assert normalized.size == (512, 512)
        assert not normalized.getexif()


@pytest.mark.anyio
async def test_whole_scene_stages_upright_photo_in_native_canvas_without_face_metadata(monkeypatch):
    app = FastAPI()
    store = PendingPortraits()

    def unexpected_face(*_args, **_kwargs):
        pytest.fail("whole scene bypasses all face checks")

    monkeypatch.setattr(framing, "_detect_faces", unexpected_face)
    monkeypatch.setattr(framing, "verify_scene_face", unexpected_face)
    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: content,
                         frame_whole_scene=lambda image: framing.frame_session_whole_scene(
                             image, canvas_size=(640, 384),
                         ))
    exif = Image.Exif()
    exif[274] = 6
    jpeg = io.BytesIO()
    Image.new("RGB", (1200, 600), "orange").save(jpeg, format="JPEG", exif=exif)
    headers = {**_AUTH, "Content-Type": "image/jpeg"}
    url = f"{_ROUTE}?layout=whole_scene"
    async with _client(app) as client:
        for query in ("&framing=manual", "&face_region=0,0,1,1", "&renderer=painting"):
            assert (await client.put(url + query, headers=headers, content=jpeg.getvalue())).status_code == 422

        response = await client.put(url, headers=headers, content=jpeg.getvalue())
        assert response.status_code == 200
        assert response.json() == {
            "portrait_renderer": "whole_scene",
            "portrait_overlay": {
                "crop": {"x": 0, "y": 0, "width": 1, "height": 1},
                "source": {"x": .35, "y": 0, "width": .3, "height": 1},
            },
        }

    result = store.take("rtc-a")
    assert result is not None
    with Image.open(io.BytesIO(result)) as canvas:
        assert canvas.size == (640, 384)
        assert canvas.format == "PNG" and not canvas.getexif()


@pytest.mark.anyio
async def test_whole_scene_prefers_the_photo_renderer_and_falls_back_to_the_canvas():
    app = FastAPI()
    store = PendingPortraits()
    seen: list[tuple[int, int]] = []
    outcomes = iter(["ditto", None, RuntimeError("cuda")])

    def render(image: Image.Image):
        seen.append(image.size)
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        full = {"x": 0.0, "y": 0.0, "width": 1.0, "height": 1.0}
        return None if outcome is None else (outcome, {"crop": full, "source": full})

    mount_portrait_routes(app, "test-key", store=store, prepare=lambda content: b"canvas:" + content[:4],
                          frame_whole_scene=lambda image: framing.frame_session_whole_scene(
                              image, canvas_size=(512, 512)),
                          prepare_whole_scene=render)
    exif = Image.Exif()
    exif[274] = 6
    jpeg = io.BytesIO()
    Image.new("RGB", (900, 500), "orange").save(jpeg, format="JPEG", exif=exif)
    headers = {**_AUTH, "Content-Type": "image/jpeg"}
    async with _client(app) as client:
        response = await client.put(f"{_ROUTE}?layout=whole_scene", headers=headers, content=jpeg.getvalue())
        assert response.status_code == 200
        full = {"x": 0, "y": 0, "width": 1, "height": 1}
        assert response.json() == {"portrait_renderer": "whole_scene",
                                   "portrait_overlay": {"crop": full, "source": full}}
        assert store.take("rtc-a") == "ditto"
        for rtc_id in ("rtc-b", "rtc-c"):
            response = await client.put(f"/internal/v1/portraits/{rtc_id}?layout=whole_scene", headers=headers,
                                        content=jpeg.getvalue())
            assert response.status_code == 200
            assert response.json()["portrait_overlay"]["source"]["width"] < 1
            assert store.take(rtc_id).startswith(b"canvas:")
    assert seen == [(500, 900)] * 3


@pytest.mark.anyio
async def test_scene_without_confirmed_face_keeps_audio_path_and_skips_gpu():
    app = FastAPI()
    store = PendingPortraits()

    def unexpected_gpu(_content):
        pytest.fail("do not send an unconfirmed face to FlashHead")

    mount_portrait_routes(app, "test-key", store=store, prepare=unexpected_gpu,
                         frame_scene=lambda _image, _region: None)
    async with _client(app) as client:
        url = f"{_ROUTE}?layout=scene"
        response = await client.put(url, headers=_AUTH, content=_png())
        assert response.status_code == 200
        assert response.json() == {"portrait_overlay": None}
        assert (await client.put(url, headers=_AUTH, content=_png())).status_code == 409
        assert (await client.delete(_ROUTE, headers=_AUTH)).status_code == 204
    assert store.take("rtc-a") is None
