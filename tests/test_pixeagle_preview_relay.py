"""Verify the relay without replacing the browser's real ACK with station feedback."""

import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient
import pytest

from pixeagle_preview import PreviewEnded, _relay, create_pixeagle_preview_router
from pixeagle_preview_frames import CameraJPEGConfig


class BrowserSocket:
    def __init__(self):
        self.sent = asyncio.Queue()
        self.received = asyncio.Queue()

    async def send_json(self, data):
        await self.sent.put(data)

    async def send_bytes(self, data):
        await self.sent.put(data)

    async def receive(self):
        return await self.received.get()


class CameraSocket:
    def __init__(self):
        self.messages = asyncio.Queue()
        self.controls = asyncio.Queue()

    async def recv(self):
        return await self.messages.get()

    async def send(self, data):
        await self.controls.put(json.loads(data))


@pytest.mark.parametrize("authorized,same_source,code", [(True, True, 1013), (False, True, 1008), (True, False, 1008)])
def test_fallback_closes_rtc_then_rechecks_session_and_source(monkeypatch, authorized, same_source, code):
    config = CameraJPEGConfig(
        capability="camera.jpeg.v1", instance_id=uuid4(), runtime_id=uuid4(), rtc_codecs=["vp8"],
        source_kind="recording",
        video={key: uuid4() for key in ("stream_id", "stream_epoch", "source_epoch")},
    )
    events = []
    auth = SimpleNamespace(session_id="viewer-session", user="viewer",
                           endpoint=SimpleNamespace(addresses=("192.0.2.11",)),
                           grant=SimpleNamespace(instance_id=config.instance_id, origin="https://camera.test", secret="test"))

    def authorize(*args):
        if not authorized and events == ["rtc", "rtc-closed"]:
            raise PreviewEnded("Station viewer signed out")
        return auth

    async def read_config(*args, **kwargs):
        if not same_source and events == ["rtc", "rtc-closed"]:
            return config.model_copy(update={"runtime_id": uuid4()})
        return config

    @asynccontextmanager
    async def transport(*args, rtc, **kwargs):
        protocol = "rtc" if rtc else "jpeg"
        events.append(protocol)
        try:
            yield CameraSocket()
        finally:
            events.append(protocol + "-closed")

    monkeypatch.setattr("pixeagle_preview._authorize", authorize)
    monkeypatch.setattr("pixeagle_preview.read_camera_jpeg_config", read_config)
    monkeypatch.setattr("pixeagle_preview.camera_preview_socket", transport)
    app = FastAPI()
    app.include_router(create_pixeagle_preview_router(None))
    client = TestClient(app)
    with client.websocket_connect("/ws/camera/1/rtc") as stream:
        assert stream.receive_json() == {"type": "camera-bound", **config.frame_identity(),
                                         "rtc_codecs": ["vp8"], "source_kind": "recording"}
        stream.send_json({"type": "rtc-fallback", "payload": {}})
        with pytest.raises(WebSocketDisconnect) as closed:
            stream.receive_json()
        assert closed.value.code == code
        if code == 1013:
            assert closed.value.reason == "Switch to adaptive JPEG"
        assert events == ["rtc", "rtc-closed"]
    if code == 1013:
        with client.websocket_connect("/ws/camera/1") as stream:
            assert stream.receive_json() == {"type": "camera-bound", **config.frame_identity(), "source_kind": "recording"}
            assert events == ["rtc", "rtc-closed", "jpeg"]
            stream.send_json({"type": "stream_capabilities", "delivery_token": "invalid"})
            with pytest.raises(WebSocketDisconnect) as closed:
                stream.receive_json()
            assert closed.value.code == 1008
            assert events[-1] == "jpeg-closed"


@pytest.mark.asyncio
async def test_idle_camera_relay_stops_when_station_authority_ends():
    browser = BrowserSocket()
    camera = CameraSocket()
    lost_access = asyncio.Event()
    config = CameraJPEGConfig(
        capability="camera.jpeg.v1", instance_id=uuid4(), runtime_id=uuid4(),
        video={key: uuid4() for key in ("stream_id", "stream_epoch", "source_epoch")},
    )

    async def check_access():
        await lost_access.wait()
        raise PreviewEnded("Signed out")

    task = asyncio.create_task(_relay(browser, camera, config, check_access()))
    async with asyncio.timeout(2):
        bound = await browser.sent.get()
        assert bound == {"type": "camera-bound", **config.frame_identity()}
        challenge = "a" * 32
        await browser.received.put({"type": "websocket.receive", "text": json.dumps({
            "type": "stream_capabilities", "delivery_token": challenge,
        })})
        assert await camera.controls.get() == {"type": "stream_capabilities", "delivery_token": challenge,
                                                "latest_frame_ack": True, "adaptive_dimensions": True}
        assert camera.controls.empty()
        lost_access.set()
        with pytest.raises(PreviewEnded):
            await task
