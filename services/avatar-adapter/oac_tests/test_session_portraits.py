import io
import threading

import httpx
import pytest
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
