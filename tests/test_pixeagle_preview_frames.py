import json
from io import BytesIO
from uuid import uuid4

from PIL import Image
import pytest

from pixeagle_preview_frames import CameraJPEGConfig, JPEGFrames, PreviewProtocolError


_FIRST = "a" * 32
_SECOND = "b" * 32


@pytest.fixture
def stream():
    config = CameraJPEGConfig(
        capability="camera.jpeg.v1", instance_id=uuid4(), runtime_id=uuid4(),
        video={key: uuid4() for key in ("stream_id", "stream_epoch", "source_epoch")},
    )
    buffer = BytesIO()
    Image.new("RGB", (8, 8), (20, 140, 80)).save(buffer, format="JPEG")
    photo = buffer.getvalue()
    metadata = {
        "type": "frame", "frame_id": 1, "size": len(photo), "delivery_token": _FIRST,
        "provenance": {**config.frame_identity(), "version": "1", "frame_id": "1", "capture_state": "fresh",
                       "capture_age_ms": 40.2, "capture_id": "source-1", "encoded_width": 8, "encoded_height": 8},
        "selection_geometry": {"token": "synthetic-selection-token"},
    }
    return JPEGFrames(config), metadata, photo


def _capabilities(frames):
    return frames.browser_message(json.dumps({"type": "stream_capabilities", "delivery_token": _FIRST}))


def test_one_browser_acknowledgement_per_verified_frame(stream):
    frames, metadata, photo = stream
    unchallenged = {**metadata, "delivery_token": None}
    assert frames.camera_frame(json.dumps(unchallenged), photo) is None
    assert _capabilities(frames)["latest_frame_ack"] is True
    forwarded = frames.camera_frame(json.dumps(metadata), photo)
    assert forwarded["provenance"]["capture_age_ms"] == 40.2
    assert "selection_geometry" not in forwarded
    with pytest.raises(PreviewProtocolError):
        frames.camera_frame(json.dumps(metadata), photo)
    ack = {"type": "frame_ack", "frame_id": 1, "delivery_token": _SECOND,
           "presentation_delay_ms": 20, "dropped_frames": 0, "presentation_status": "drawn"}
    with pytest.raises(PreviewProtocolError):
        frames.browser_message(json.dumps({**ack, "frame_id": 2}))
    assert frames.browser_message(json.dumps(ack)) == ack
    with pytest.raises(PreviewProtocolError):
        frames.browser_message(json.dumps(ack))


@pytest.mark.parametrize("field,value", [
    ("source_epoch", str(uuid4())), ("runtime_id", str(uuid4())), ("capture_age_ms", -1),
    ("capture_state", "unknown"), ("encoded_width", 50_000), ("frame_id", "3"),
    ("encoded_height", 7),
])
def test_rejects_mismatched_or_unproven_frame(stream, field, value):
    frames, metadata, photo = stream
    _capabilities(frames)
    metadata["provenance"][field] = value
    with pytest.raises(PreviewProtocolError):
        frames.camera_frame(json.dumps(metadata), photo)
