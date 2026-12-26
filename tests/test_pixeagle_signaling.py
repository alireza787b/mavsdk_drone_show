"""Keep direct camera signaling tied to one reviewed video and address."""

import json
from uuid import uuid4

import pytest

from pixeagle_preview_frames import CameraJPEGConfig, PreviewProtocolError
from pixeagle_signaling import CameraRTCUnavailable, CameraSignaling


OFFER = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\nc=IN IP4 0.0.0.0\r\na=rtpmap:96 VP8/90000\r\na=rtcp-mux\r\na=recvonly\r\n"
ANSWER = OFFER.replace("a=recvonly", "a=sendonly")
APPROVED = "candidate:1 1 UDP 2122252543 192.0.2.11 46775 typ host"


@pytest.fixture
def signaling():
    config = CameraJPEGConfig(
        capability="camera.jpeg.v1", instance_id=uuid4(), runtime_id=uuid4(), rtc_codecs=["vp8"],
        video={key: uuid4() for key in ("stream_id", "stream_epoch", "source_epoch")},
    )
    return CameraSignaling(config, ("192.0.2.11",))


def message(kind, **payload):
    return json.dumps({"type": kind, "payload": payload})


def description(kind, sdp):
    return json.dumps({"type": kind, "payload": {"type": kind, "sdp": sdp}})


@pytest.mark.parametrize("offer", [
    OFFER + "m=audio 9 UDP/TLS/RTP/SAVPF 111\r\n",
    OFFER.replace("a=recvonly", "a=sendrecv"),
    OFFER + "a=" + APPROVED + "\r\n",
    OFFER.replace("c=IN IP4 0.0.0.0", "c=IN IP4 192.0.2.12"),
    OFFER.replace("VP8/90000", "H264/90000"),
    OFFER.replace("SAVPF 96", "SAVPF 96 97"),
    OFFER + "a=rtcp:46776 IN IP4 192.0.2.12\r\n",
])
def test_browser_offer_is_receive_only_without_candidate_addresses(signaling, offer):
    with pytest.raises(PreviewProtocolError):
        signaling.browser(description("offer", offer))


def test_signaling_exposes_only_approved_numeric_udp_host_candidates(signaling):
    assert signaling.browser(description("offer", OFFER))["provider"] == "gstreamer"
    for candidate in (APPROVED.replace("192.0.2.11", "192.0.2.12"), APPROVED.replace("UDP", "TCP"),
                      APPROVED.replace("typ host", "typ srflx"), APPROVED + "\r\na=recvonly"):
        assert signaling.camera(message("ice-candidate", candidate=candidate, sdpMLineIndex=0)) is None
    assert signaling.camera(message("ice-candidate", candidate=APPROVED + " generation 0", sdpMLineIndex=0)) == {
        "type": "ice-candidate", "payload": {"candidate": APPROVED, "sdpMLineIndex": 0},
    }
    assert signaling.camera(message("ice-candidate", candidate=APPROVED, sdpMLineIndex=1)) is None
    answer = (ANSWER.replace("c=IN IP4 0.0.0.0", "c=IN IP4 192.0.2.12")
              + "a=" + APPROVED + " generation 0\r\na=" + APPROVED.replace("192.0.2.11", "192.0.2.12")
              + "\r\na=remote-candidates:1 192.0.2.12 46775\r\n")
    assert signaling.camera(description("answer", answer))["payload"]["sdp"] == ANSWER + "a=" + APPROVED + "\r\n"


@pytest.mark.parametrize("answer", [OFFER, ANSWER.replace("96", "97"), ANSWER.replace("VP8", "H264")])
def test_answer_must_send_the_same_codec_and_payload_type(signaling, answer):
    signaling.browser(description("offer", OFFER))
    with pytest.raises(PreviewProtocolError):
        signaling.camera(description("answer", answer))


def test_frame_identity_is_current_and_rtp_association_stays_pinned(signaling):
    signaling.browser(description("offer", OFFER))
    signaling.camera(description("answer", ANSWER))
    token = "0" * 32
    for attempt in range(34):
        token = f"{attempt:032x}"
        signaling.browser(message("frame-challenge", token=token))
    context = {**signaling.identity, "age_bound_token": "0" * 32, "capture_id": "latest"}
    rtp = {"ssrc": 1, "rtp_timestamp": 2, "provider_epoch": uuid4().hex}
    assert signaling.camera(message("frame-context", context=context, **rtp)) is None
    context["age_bound_token"] = token
    assert signaling.camera(message("frame-context", context=context, **rtp))["payload"]["ssrc"] == 1
    with pytest.raises(PreviewProtocolError):
        signaling.camera(message("frame-context", context={**context, "source_epoch": str(uuid4())}, **rtp))
    with pytest.raises(PreviewProtocolError):
        signaling.camera(message("frame-context", context=context, **{**rtp, "ssrc": 2}))


def test_native_control_events_distinguish_source_loss_from_unavailable_transport(signaling):
    assert signaling.camera('{"type":"connection-state","state":"connected"}') is None
    with pytest.raises(PreviewProtocolError):
        signaling.camera('{"type":"error","stage":"source_changed"}')
    with pytest.raises(CameraRTCUnavailable):
        signaling.camera('{"type":"connection-state","state":"failed"}')
    with pytest.raises(CameraRTCUnavailable):
        signaling.browser(message("rtc-fallback"))
