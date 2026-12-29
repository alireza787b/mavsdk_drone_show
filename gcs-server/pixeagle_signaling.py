"""Receive-only signaling for a single camera and its approved ICE addresses."""

from __future__ import annotations

from collections import deque
from ipaddress import ip_address
import re

from pixeagle_preview_frames import PreviewProtocolError
from src.project_data.active_station import decode_json


_SDP_BYTES = 16_384
_MESSAGE_BYTES = 20_480
_TOKEN = re.compile(r"[a-f0-9]{32}")
_VIDEO = re.compile(r"m=video 9 UDP/TLS/RTP/SAVPF (9[6-9]|1[01][0-9]|12[0-7])")
_DIRECTIONS = {"a=recvonly", "a=sendonly", "a=sendrecv", "a=inactive"}
_CONNECTION_LINES = {"c=IN IP4 0.0.0.0", "c=IN IP6 ::"}
_RTCP_LINES = {"a=rtcp:9 IN IP4 0.0.0.0", "a=rtcp:9 IN IP6 ::"}
_FEEDBACK_FIELDS = frozenset({
    "version", "epoch", "elapsed_ms", "verified_frames", "presented_frames",
    "last_presented_age_bound_ms", "since_last_presentation_ms",
})


def _read(message):
    if not isinstance(message, str) or len(message.encode("utf-8")) > _MESSAGE_BYTES:
        raise PreviewProtocolError("Signaling message exceeds its limit")
    try:
        data = decode_json(message)
    except (ValueError, RecursionError):
        raise PreviewProtocolError("Invalid camera signaling") from None
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise PreviewProtocolError("Invalid camera signaling envelope")
    if data["type"] in {"error", "connection-state"}:
        return data["type"], data
    if not isinstance(data.get("payload"), dict):
        raise PreviewProtocolError("Missing camera signaling payload")
    return data["type"], data["payload"]


def _sdp(payload, expected_type):
    source = payload.get("sdp")
    if (payload.get("type") != expected_type or not isinstance(source, str) or not source.isascii()
            or len(source) > _SDP_BYTES or any(ord(char) < 32 and char not in "\r\n" for char in source)):
        raise PreviewProtocolError("Invalid camera SDP")
    lines = source.splitlines()
    media = [row for row in lines if row.startswith("m=")]
    if len(media) != 1 or not (video := _VIDEO.fullmatch(media[0])):
        raise PreviewProtocolError("A single secure video stream is required")
    direction = "a=recvonly" if expected_type == "offer" else "a=sendonly"
    codec_maps = [row for row in lines if row.startswith("a=rtpmap:")]
    if (lines[0] != "v=0" or "a=rtcp-mux" not in lines
            or [row for row in lines if row in _DIRECTIONS] != [direction]
            or len(codec_maps) != 1
            or not (codec := re.fullmatch(rf"a=rtpmap:{video[1]} (VP8|H264)/90000", codec_maps[0]))):
        raise PreviewProtocolError("Unsupported camera SDP")
    return lines, (video[1], codec[1].lower())


def _candidate(value, addresses):
    if not isinstance(value, str) or len(value) > 1024 or not value.isascii() or any(ord(char) < 32 for char in value):
        return None
    parts = value.split()
    if (len(parts) < 8 or not re.fullmatch(r"candidate:[A-Za-z0-9+/]{1,32}", parts[0]) or parts[1] != "1"
            or parts[2].lower() != "udp" or parts[6:8] != ["typ", "host"]
            or not re.fullmatch(r"[0-9]{1,10}", parts[3]) or not re.fullmatch(r"[0-9]{1,5}", parts[5])):
        return None
    try:
        address = str(ip_address(parts[4]))
        priority, port = int(parts[3]), int(parts[5])
    except ValueError:
        return None
    if address in addresses and 0 < port <= 65535 and 0 < priority <= 0xFFFFFFFF:
        return f"{parts[0]} 1 UDP {priority} {address} {port} typ host"
    return None


class CameraSignaling:
    def __init__(self, config, addresses: tuple[str, ...]):
        self.identity = config.frame_identity()
        self.addresses = frozenset(addresses)
        self.codecs = config.rtc_codecs
        self.offer = None
        self.answer = False
        self.challenges = deque(maxlen=32)
        self.sender = None

    def browser(self, message):
        kind, payload = _read(message)
        if kind == "rtc-fallback" and not payload:
            raise CameraRTCFallback("The browser requested adaptive JPEG delivery")
        if not self.offer and kind == "offer":
            lines, codec = _sdp(payload, "offer")
            if codec[1] not in self.codecs or any(
                    line.lower().startswith(("a=candidate:", "a=remote-candidates:", "a=end-of-candidates"))
                    or (line.startswith("c=") and line not in _CONNECTION_LINES)
                    or (line.lower().startswith("a=rtcp:") and line not in _RTCP_LINES)
                    for line in lines):
                raise PreviewProtocolError("Camera offers may receive video only, without browser ICE addresses")
            self.offer = codec
            return {"type": "offer", "provider": "gstreamer",
                    "payload": {"type": "offer", "sdp": "\r\n".join(lines) + "\r\n"}}
        if self.offer and kind == "frame-challenge":
            token = payload.get("token")
            if not isinstance(token, str) or not _TOKEN.fullmatch(token) or token in self.challenges:
                raise PreviewProtocolError("Invalid RTC frame challenge")
            self.challenges.append(token)
            result = {"token": token}
            presentation = payload.get("presentation")
            if isinstance(presentation, dict) and set(presentation) <= _FEEDBACK_FIELDS and all(
                    type(value) in {str, int, float} for value in presentation.values()):
                result["presentation"] = presentation
            return {"type": "frame-challenge", "provider": "gstreamer", "payload": result}
        raise PreviewProtocolError("Unsupported browser camera signaling")

    def camera(self, message):
        kind, payload = _read(message)
        if kind == "answer" and not self.answer:
            lines, codec = _sdp(payload, "answer")
            if codec != self.offer:
                raise PreviewProtocolError("Camera answer changed the reviewed video codec")
            self.answer = True
            # Only the approved ICE candidates may guide the browser to the media destination.
            safe = []
            for line in lines:
                if line.lower().startswith("a=candidate:"):
                    if candidate := _candidate(line[2:], self.addresses):
                        safe.append("a=" + candidate)
                elif not line.lower().startswith(("a=end-of-candidates", "a=remote-candidates:", "a=rtcp:")):
                    safe.append("c=IN IP4 0.0.0.0" if line.startswith("c=") else line)
            return {"type": "answer", "payload": {"type": "answer", "sdp": "\r\n".join(safe) + "\r\n"}}
        if kind == "ice-candidate":
            candidate = _candidate(payload.get("candidate"), self.addresses)
            if candidate and type(payload.get("sdpMLineIndex")) is int and payload["sdpMLineIndex"] == 0:
                return {"type": kind, "payload": {"candidate": candidate, "sdpMLineIndex": 0}}
            return None
        if kind == "frame-context" and self.answer:
            return self._frame(payload)
        if kind == "connection-state" and payload.get("state") in ("new", "connecting", "connected", "disconnected"):
            return None
        if kind == "connection-state" and payload.get("state") in ("failed", "closed"):
            raise CameraRTCUnavailable("Direct camera transport ended")
        if kind == "error":
            if payload.get("stage") in ("source_changed", "source_ended"):
                raise PreviewProtocolError("RTC camera source ended")
            raise CameraRTCUnavailable("Direct camera negotiation did not complete")
        raise PreviewProtocolError("Unsupported camera signaling from the peer")

    def _frame(self, payload):
        context = payload.get("context")
        if not isinstance(context, dict) or any(context.get(field) != value for field, value in self.identity.items()):
            raise PreviewProtocolError("RTC camera identity changed")
        token = context.get("age_bound_token")
        if not isinstance(token, str) or token not in self.challenges:
            return None
        timestamp = payload.get("rtp_timestamp")
        ssrc = payload.get("ssrc")
        epoch = payload.get("provider_epoch")
        if (any(type(value) is not int or not 0 <= value <= 0xFFFFFFFF for value in (timestamp, ssrc))
                or not isinstance(epoch, str) or not _TOKEN.fullmatch(epoch)
                or (self.sender is not None and self.sender != (epoch, ssrc))):
            raise PreviewProtocolError("Invalid RTC frame association")
        self.sender = epoch, ssrc
        fields = (*self.identity, "age_bound_token", "frame_id", "capture_id", "capture_state", "capture_age_ms",
                  "encoded_width", "encoded_height")
        return {"type": "frame-context", "payload": {
            "rtp_timestamp": timestamp, "ssrc": ssrc, "provider_epoch": epoch,
            "context": {field: context.get(field) for field in fields},
        }}


class CameraRTCUnavailable(ValueError):
    """Direct negotiation was unavailable for this source."""


class CameraRTCFallback(CameraRTCUnavailable):
    """The browser requested a switch while its signaling channel was current."""
