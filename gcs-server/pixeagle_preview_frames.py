"""Verify the JPEG frame and browser acknowledgement contract at the station."""

from __future__ import annotations

from io import BytesIO
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, UUID4
from PIL import Image

from src.project_data.active_station import decode_json


MAX_JPEG_BYTES = 4 * 1024 * 1024
MAX_METADATA_BYTES = 8192
_CHALLENGE = re.compile(r"[a-f0-9]{32}")
_MAX_PIXELS = 16_777_216


class PreviewProtocolError(ValueError):
    """A frame, acknowledgement or source differed from the reviewed stream."""


class CameraVideoIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stream_id: UUID4
    stream_epoch: UUID4
    source_epoch: UUID4


class CameraJPEGConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability: Literal["camera.jpeg.v1"]
    instance_id: UUID4
    runtime_id: UUID4
    video: CameraVideoIdentity
    rtc_codecs: tuple[Literal["vp8", "h264"], ...] = Field(default=(), max_length=2)
    source_kind: Literal["recording"] | None = None

    def frame_identity(self):
        return {
            "instance_id": str(self.instance_id), "runtime_id": str(self.runtime_id),
            **self.video.model_dump(mode="json"),
        }

    def browser_binding(self):
        binding = {"type": "camera-bound", **self.frame_identity()}
        if self.source_kind is not None:
            binding["source_kind"] = self.source_kind
        return binding


def _object(message):
    if not isinstance(message, str) or len(message.encode("utf-8")) > MAX_METADATA_BYTES:
        raise PreviewProtocolError("Camera metadata exceeded its limit")
    try:
        value = decode_json(message)
    except (ValueError, RecursionError):
        raise PreviewProtocolError("Camera metadata was invalid") from None
    if not isinstance(value, dict):
        raise PreviewProtocolError("Camera metadata must be an object")
    return value


class JPEGFrames:
    """Track one authenticated source and one outstanding browser frame."""

    def __init__(self, config: CameraJPEGConfig):
        self.identity = config.frame_identity()
        self.challenge = None
        self.outstanding = None
        self.latest_frame = 0
        self.capture_id = None

    def browser_message(self, message):
        data = _object(message)
        challenge = data.get("delivery_token")
        if not isinstance(challenge, str) or not _CHALLENGE.fullmatch(challenge) or challenge == self.challenge:
            raise PreviewProtocolError("Invalid browser frame challenge")
        if self.challenge is None and data.get("type") == "stream_capabilities":
            self.challenge = challenge
            return {"type": "stream_capabilities", "delivery_token": challenge,
                    "latest_frame_ack": True, "adaptive_dimensions": True}
        frame_id = data.get("frame_id")
        delay = data.get("presentation_delay_ms")
        dropped = data.get("dropped_frames")
        status = data.get("presentation_status")
        if (data.get("type") != "frame_ack" or type(frame_id) is not int or frame_id != self.outstanding
                or type(delay) not in (int, float) or not 0 <= delay <= 10_000
                or type(dropped) is not int or dropped not in (0, 1)
                or status not in {"drawn", "superseded", "decode_failed"}):
            raise PreviewProtocolError("Invalid browser video acknowledgement")
        self.challenge, self.outstanding = challenge, None
        return {"type": "frame_ack", "frame_id": frame_id, "delivery_token": challenge,
                "presentation_delay_ms": delay, "dropped_frames": dropped, "presentation_status": status}

    def camera_frame(self, message, picture):
        data = _object(message)
        if (data.get("type") != "frame" or not isinstance(picture, bytes)
                or type(data.get("size")) is not int or data["size"] != len(picture)
                or not 4 <= len(picture) <= MAX_JPEG_BYTES or not picture.startswith(b"\xff\xd8")
                or not picture.endswith(b"\xff\xd9")):
            raise PreviewProtocolError("Invalid camera frame pair")
        if self.latest_frame == 0 and data.get("delivery_token") is None:
            return None
        if (self.outstanding is not None or self.challenge is None
                or data.get("delivery_token") != self.challenge):
            raise PreviewProtocolError("Camera frame did not match the outstanding challenge")
        evidence = data.get("provenance")
        if not isinstance(evidence, dict) or any(evidence.get(key) != value for key, value in self.identity.items()):
            raise PreviewProtocolError("Camera stream identity changed")
        frame_id = data.get("frame_id")
        capture_id = evidence.get("capture_id")
        age = evidence.get("capture_age_ms")
        width, height = evidence.get("encoded_width"), evidence.get("encoded_height")
        if (evidence.get("version") != "1" or type(frame_id) is not int or frame_id <= self.latest_frame
                or evidence.get("frame_id") != str(frame_id) or not isinstance(capture_id, str)
                or not 1 <= len(capture_id) <= 80 or capture_id == self.capture_id
                or evidence.get("capture_state") != "fresh" or type(age) not in (int, float) or not 0 <= age < 60_000
                or type(width) is not int or type(height) is not int or min(width, height) <= 0
                or width * height > _MAX_PIXELS):
            raise PreviewProtocolError("Camera frame provenance was invalid")
        try:
            with Image.open(BytesIO(picture), formats=("JPEG",)) as image:
                if image.size != (width, height):
                    raise PreviewProtocolError("JPEG dimensions differed from camera provenance")
        except (OSError, Image.DecompressionBombError):
            raise PreviewProtocolError("Camera JPEG header was invalid") from None
        self.latest_frame, self.outstanding, self.capture_id = frame_id, frame_id, capture_id
        return {
            "type": "frame", "frame_id": frame_id, "delivery_token": self.challenge, "size": len(picture),
            "provenance": {**self.identity, "capture_id": capture_id, "capture_age_ms": age,
                           "encoded_width": width, "encoded_height": height},
        }
