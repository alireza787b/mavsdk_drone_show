"""Approved sync downloads and live SSE use the async transport through real log entry points."""
import asyncio
import json
import time

import httpx
import pytest

import log_proxy
from src.endpoint_paths import identity_headers
from src.security.auth import ULOG_OP_DOWNLOAD_CONTENT, ULOG_OP_DOWNLOAD_STATUS
from tests.test_mds_logging.test_log_proxy import _ulog_job
from tests.test_mds_logging.test_log_proxy_approved_paths import ObservedBody, assert_ulog_request, proxy  # noqa: F401


def test_sync_json_approved_backup_keeps_frozen_auth_and_status(proxy):
    path = "/api/v1/ulog/downloads/job-12"
    primary = proxy.approval.primary_ip
    headers = {"X-MDS-ULog-Job-Token": "job-capability"}
    proxy.serve = lambda request: httpx.Response(200, json=_ulog_job(status="ready"),
                                                 headers=identity_headers(proxy.native))
    assert log_proxy._request_json_sync("GET", primary, path, headers=headers) == _ulog_job(status="ready")
    request, = proxy.calls
    assert_ulog_request(proxy, request, "GET", path, ULOG_OP_DOWNLOAD_STATUS)
    assert proxy.credentials == [{"audience": "mds-drone:1", "operation": ULOG_OP_DOWNLOAD_STATUS,
                                  "target_ip": primary}]

    proxy.serve = lambda request: httpx.Response(200, json=["not a job"], headers=identity_headers(proxy.native))
    with pytest.raises(log_proxy.DroneProxyResponseError) as error:
        log_proxy._request_json_sync("GET", primary, path, headers=headers)
    assert error.value.status_code == 502

    def drop_reply(request):
        raise httpx.ReadTimeout("status reply lost", request=request)

    proxy.serve = drop_reply
    with pytest.raises(log_proxy.DroneProxyUnavailableError, match="status reply lost"):
        log_proxy._request_json_sync("GET", primary, path, headers=headers)
    assert len(proxy.calls) == 3 and all(client.is_closed for client in proxy.clients)


def test_sync_review_binds_approval_before_issuing_job_credential(proxy, monkeypatch):
    issuer = log_proxy.build_auth_service()
    issue = issuer.issue_machine_credential

    def changed(**arguments):
        issued = issue(**arguments)
        proxy.current = proxy.approval.model_copy(update={"revision": "3" * 64})
        return issued

    monkeypatch.setattr(issuer, "issue_machine_credential", changed)
    with pytest.raises(log_proxy.DroneProxyUnavailableError):
        log_proxy._request_json_sync("GET", proxy.approval.primary_ip, "/api/v1/ulog/downloads/job-12",
                                    headers={"X-MDS-ULog-Job-Token": "job-capability"})
    assert proxy.credentials[0]["audience"] == "mds-drone:1"
    assert not proxy.calls and not proxy.probes and proxy.clients[0].is_closed


@pytest.mark.parametrize("outcome", ["success", "declared-cap", "body-cap", "lost", "deadline", "cancel"])
def test_reviewed_staged_download_bounds_and_removes_partial_storage(proxy, tmp_path, monkeypatch, outcome):
    monkeypatch.setattr(log_proxy.tempfile, "tempdir", str(tmp_path))
    interrupted = asyncio.Event()
    release = asyncio.Event()

    class Body(ObservedBody):
        async def __aiter__(self):
            yield b"abc"
            if outcome == "deadline":
                try:
                    await asyncio.wait_for(release.wait(), timeout=0.25)
                except asyncio.CancelledError:
                    interrupted.set()
                    raise
                except TimeoutError:
                    yield b"late"
            elif outcome == "cancel":
                raise asyncio.CancelledError()
            elif outcome == "lost":
                raise httpx.ReadError("download interrupted")
            else:
                yield b"def"

    body = Body([])
    def serve(_):
        headers = identity_headers(proxy.native)
        if outcome == "declared-cap":
            headers["Content-Length"] = "7"
        return httpx.Response(200, stream=body, headers=headers)
    proxy.serve = serve
    primary = proxy.approval.primary_ip

    def download():
        return log_proxy._stream_download_to_temp(primary, "job-12", access_token="job-capability",
            deadline=time.monotonic() + (0.075 if outcome == "deadline" else 1.0),
            max_bytes=4 if outcome in {"declared-cap", "body-cap"} else 6)

    if outcome == "success":
        path, count = download()
        assert count == 6 and path.read_bytes() == b"abcdef"
        path.unlink()
    elif outcome == "cancel":
        with pytest.raises(asyncio.CancelledError):
            download()
    elif outcome == "lost":
        with pytest.raises(log_proxy.DroneProxyUnavailableError, match="download interrupted"):
            download()
    else:
        with pytest.raises(log_proxy.DroneProxyResponseError) as exc_info:
            download()
        assert exc_info.value.status_code == (504 if outcome == "deadline" else 413)
        if outcome == "deadline":
            assert interrupted.is_set(), "the body read should be cancelled before it reaches its own timeout"
    assert not list(tmp_path.glob("mds-proxied-ulog-summary-*.ulg"))
    request, = proxy.calls
    assert_ulog_request(proxy, request, "GET", "/api/v1/ulog/downloads/job-12/content", ULOG_OP_DOWNLOAD_CONTENT)
    assert body.closed and proxy.clients[0].is_closed


def _status(frame):
    assert frame.startswith("event: status\ndata: ")
    return json.loads(frame.split("data: ", 1)[1])


async def test_approved_sse_keeps_cursor_filters_frames_and_reports_truncated_end(proxy):
    body = ObservedBody([b"id: 7\r", b"\nevent: source\r\ndata: first\r\n",
                         b"data: second\r\n\r", b"\n: heartbeat\n\ndata: incomplete"])
    proxy.serve = lambda _: httpx.Response(200, stream=body,
        headers={**identity_headers(proxy.native), "Content-Type": "text/event-stream"})
    stream = log_proxy.stream_drone_logs(proxy.approval.primary_ip, 1, level="WARN",
                                        component="node", source="aircraft", last_event_id="cursor-6")
    frames = [frame async for frame in stream]
    assert frames[:2] == ["id: 7\nevent: source\ndata: first\ndata: second\n\n", ": heartbeat\n\n"]
    status = _status(frames[2])
    assert (status["reason"], status["drone_id"], status["history_complete"]) == ("upstream_truncated", 1, False)
    request, = proxy.calls
    assert request.url.host == proxy.approval.backup_ip
    assert request.headers["Last-Event-ID"] == "cursor-6"
    assert dict(request.url.params) == {"level": "WARN", "component": "node", "source": "aircraft"}
    assert body.closed and proxy.clients[0].is_closed


async def test_approved_sse_rejects_unterminated_overlarge_frame_before_next_read(proxy):
    body = ObservedBody([b"data: " + b"a" * (512 * 1024), b"a" * (512 * 1024), b"must not read"])
    proxy.serve = lambda _: httpx.Response(200, stream=body, headers=identity_headers(proxy.native))
    stream = log_proxy.stream_drone_logs(proxy.approval.primary_ip, 1)
    frame, = [frame async for frame in stream]
    status = _status(frame)
    assert "1 MiB frame limit" in status["message"]
    assert status["coverage"] == "unknown" and not status["history_complete"]
    assert body.read_count == 2 and body.closed and proxy.clients[0].is_closed


async def test_approved_sse_consumer_cancel_closes_without_artificial_status(proxy):
    body = ObservedBody([b"data: first\n\n", b"data: not sent\n\n"])
    proxy.serve = lambda _: httpx.Response(200, stream=body, headers=identity_headers(proxy.native))
    stream = log_proxy.stream_drone_logs(proxy.approval.primary_ip, 1)
    assert await anext(stream) == "data: first\n\n"
    await stream.aclose()
    assert body.read_count == 1 and body.closed and proxy.clients[0].is_closed
