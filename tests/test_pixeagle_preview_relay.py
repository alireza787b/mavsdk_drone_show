"""Verify the relay without replacing the browser's real ACK with station feedback."""

import asyncio
import json
from uuid import uuid4

import pytest

from pixeagle_preview import PreviewEnded, _relay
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
