"""Exercise managed ULogs through the GCS router and real HTTP responses."""

import asyncio
import hashlib
import time

import httpx
import pytest
from fastapi import FastAPI

import log_proxy
import log_routes
import ulog_copies
from mds_logging import ulog_analysis
from src.ulog_request_receipts import native_download_job_id
from ulog_download_requests import UlogDownloadRequests


class AircraftBody(httpx.AsyncByteStream):
    def __init__(self, data, link_loss=False):
        self.data = data
        self.link_loss = link_loss

    async def __aiter__(self):
        yield self.data[:23]
        await asyncio.sleep(0)
        if self.link_loss:
            raise httpx.ReadError("radio disconnected")
        yield self.data[23:]


@pytest.fixture
def gcs(tmp_path, monkeypatch):
    monkeypatch.setenv("MDS_AUTH_SESSION_SECRET_FILE", str(tmp_path / "session-secret"))
    requests = UlogDownloadRequests(str(tmp_path), "test")
    monkeypatch.setattr(log_routes, "get_ulog_download_requests", lambda: requests)
    monkeypatch.setattr(log_proxy, "resolve_drone_ip", lambda _: "192.0.2.5")
    copies = ulog_copies.GcsUlogCopies(tmp_path / "cache")
    monkeypatch.setattr(ulog_copies, "get_ulog_copies", lambda: copies)
    app = FastAPI()

    @app.middleware("http")
    async def actor(request, call_next):
        request.state.mds_auth_context = {
            "kind": "session", "role": request.headers.get("test-role", "operator"),
            "username": request.headers.get("test-actor", "alice"),
            "sid": request.headers.get("test-session", "fixture-session"),
            "user": {"created_at": request.headers.get("test-account-created", "original")},
        }
        return await call_next(request)

    app.include_router(log_routes.create_log_router(log_dir=str(tmp_path / "logs")))
    return app, copies


def install_node(monkeypatch, data, *, staged_size=None, lose_first_copy=False):
    now = int(time.time() * 1000)
    job = {
        "hw_id": "5", "log_id": 9, "size_bytes": staged_size or len(data),
        "status": "ready", "progress": 1, "download_filename": "H5.ulg",
        "created_at": now, "updated_at": now, "expires_at": now + 60000,
    }
    calls = []

    async def create(ip, log_id, *, access_token, request_id, pos_id):
        calls.append("create")
        job["job_id"] = native_download_job_id("5", request_id, access_token)
        return {"job": job, "timestamp": now}

    async def content(ip, job_id, *, access_token):
        assert job_id == job["job_id"]
        calls.append("content")
        response = httpx.Response(200, headers={"content-length": str(job["size_bytes"])},
                                  stream=AircraftBody(data, lose_first_copy and calls.count("content") == 1))
        return httpx.AsyncClient(), response

    monkeypatch.setattr(log_proxy, "create_drone_ulog_download_job", create)
    monkeypatch.setattr(log_proxy, "open_drone_ulog_download_stream", content)
    return calls


BASE = "/api/logs/drone/5/ulog"
RECEIPT = BASE + "/download-requests/test-copy"
VALID = b"ULog\x01\x12\x35\x01" + b"\0" * 8 + bytes(range(64))


async def prepare(client, copies, expected_size):
    accepted = await client.post(BASE + "/files/9/download",
                                 params={"gcs_copy": "true", "expected_size": expected_size},
                                 json={"request_id": "test-copy"})
    assert accepted.status_code == 200
    await asyncio.wait_for(asyncio.gather(*copies.tasks.values()), 5)
    status = (await client.get(RECEIPT)).json()["job"]
    return status, BASE + "/downloads/" + status["job_id"]


@pytest.mark.asyncio
async def test_copy_resumes_browser_at_exact_offset_after_aircraft_and_gcs_restart(gcs, monkeypatch):
    app, copies = gcs
    calls = install_node(monkeypatch, VALID, lose_first_copy=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        job, path = await prepare(client, copies, len(VALID))
        assert job["phase"] == "verified"
        assert calls == ["create", "content", "content"]
        monkeypatch.setattr(log_proxy, "resolve_drone_ip", lambda _: None)
        reopened = ulog_copies.GcsUlogCopies(copies.root)
        monkeypatch.setattr(ulog_copies, "get_ulog_copies", lambda: reopened)
        assert (await client.get(RECEIPT)).json()["job"]["status"] == "ready"
        content = path + "/content?gcs_copy=true"
        first = await client.get(content, headers={"Range": "bytes=0-19"})
        assert first.status_code == 206
        etag = first.headers["etag"]
        last = await client.get(content, headers={"Range": "bytes=20-", "If-Range": etag})
        assert last.status_code == 206
        assert hashlib.sha256(first.content + last.content).hexdigest() == etag.strip('"')
        assert first.content + last.content == VALID
        assert (await client.get(content, headers={"Range": "bytes=800-"})).status_code == 416
        assert (await client.get(content, headers={"Range": "bytes=20-", "If-Range": '"old"'})).content == VALID
        assert (await client.head(content)).headers["content-length"] == str(len(VALID))
        assert (await client.get(content, headers={"test-role": "viewer"})).status_code == 403
        assert (await client.get(content, headers={"test-actor": "bob"})).status_code == 404

        async def summarize(path, **kwargs):
            assert path.read_bytes() == VALID
            return {"parsed": True, "parser": {"status": "ok"}, "duration_sec": 42}

        monkeypatch.setattr(ulog_analysis, "summarize_ulog_file_async", summarize)
        result = await client.get(path + "/summary")
        assert result.status_code == 200 and result.json()["duration_sec"] == 42
        assert (await client.get(path + "/summary", headers={"test-role": "viewer"})).status_code == 403
        assert (await client.delete(path + "?gcs_copy=true")).status_code == 200
        assert (await client.get(RECEIPT)).json()["job"]["status"] == "expired"
        assert (await client.get(content)).status_code == 404
        assert calls == ["create", "content", "content"]


@pytest.mark.parametrize(("data", "advertised", "staged_size", "error"), [
    (b"finished-ulog", 512, 13, "size"),
    (VALID[:20], len(VALID), len(VALID), "incomplete"),
    (b"bad" + VALID, len(VALID) + 3, None, "invalid PX4 ULog header"),
])
@pytest.mark.asyncio
async def test_invalid_logs_are_never_served(gcs, monkeypatch, data, advertised, staged_size, error):
    app, copies = gcs
    install_node(monkeypatch, data, staged_size=staged_size)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        job, path = await prepare(client, copies, advertised)
        assert job["status"] == "failed"
        assert error in job["error"]
        copy_status = await client.get(path + "?gcs_copy=true")
        assert copy_status.status_code == 200 and copy_status.json()["job"]["status"] == "failed"
        assert (await client.get(path + "/content?gcs_copy=true")).status_code == 409
        assert not list(copies.root.glob("*.ulg"))
        assert not list(copies.root.glob("*.part"))


@pytest.mark.asyncio
async def test_low_disk_space_refuses_copy_before_opening_aircraft_stream(gcs, monkeypatch):
    app, copies = gcs
    calls = install_node(monkeypatch, VALID)
    monkeypatch.setattr(ulog_copies, "ulog_download_min_free_bytes", lambda: 1 << 60)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        job, _ = await prepare(client, copies, len(VALID))
        assert job["status"] == "failed"
        assert "insufficient free space" in job["error"]
        assert calls == ["create"]


@pytest.mark.asyncio
async def test_queued_copy_finishes_with_no_browser_polling(gcs, monkeypatch):
    app, copies = gcs
    install_node(monkeypatch, VALID)
    copies.slots = asyncio.Semaphore(0)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        accepted = await client.post(BASE + "/files/9/download",
                                     params={"gcs_copy": "true"},
                                     json={"request_id": "test-copy"})
        assert accepted.status_code == 200
        handle = accepted.json()["job"]["job_id"]
    # The page can close before the GCS slot becomes available.
    copies.slots.release()
    await asyncio.wait_for(asyncio.gather(*copies.tasks.values()), 5)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as reopened:
        result = await reopened.get(BASE + "/downloads/" + handle + "/content?gcs_copy=true")
    assert result.content == VALID


@pytest.mark.asyncio
async def test_verified_copy_is_recoverable_after_sign_in_and_30_minute_node_expiry(gcs, monkeypatch):
    app, copies = gcs
    install_node(monkeypatch, VALID)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        job, path = await prepare(client, copies, len(VALID))
        assert job["expires_at"] - job["updated_at"] == 7 * 24 * 60 * 60 * 1000
        assert job["job_id"].startswith("copy-")
        now = job["updated_at"] + 24 * 60 * 60 * 1000
        monkeypatch.setattr(ulog_copies, "_now", lambda: now)
        monkeypatch.setattr(log_proxy, "resolve_drone_ip", lambda _: None)
        list_path = "/api/logs/ulog/copies"
        session = {"test-session": "new-session"}
        result = await client.get(list_path, headers=session)
        assert result.json()[0]["job"] == job
        assert (await client.get(path + "/content?gcs_copy=true", headers=session)).content == VALID
        assert (await client.get(list_path, headers={"test-actor": "other"})).json() == []
        assert (await client.get(list_path, headers={"test-account-created": "replacement"})).json() == []
        assert (await client.get(list_path, headers={"test-role": "viewer"})).status_code == 403
        assert (await client.get(path + "/content?gcs_copy=true", headers={"test-actor": "other"})).status_code == 404
        now = job["expires_at"] + 1
        assert (await client.get(list_path, headers=session)).json() == []
        assert (await client.get(path + "/content?gcs_copy=true", headers=session)).status_code == 404


@pytest.mark.asyncio
async def test_retained_companion_records_after_disconnect_and_restart(gcs, monkeypatch):
    from datetime import datetime, timezone

    app, copies = gcs
    install_node(monkeypatch, VALID)
    start = int(datetime(2026, 3, 19, 10, 0, 3, tzinfo=timezone.utc).timestamp() * 1000)
    session = "s_20260319_100000"
    offline = False

    async def summary(path, **kwargs):
        # The fleet operator reassigns this hardware a new address after the raw copy.
        monkeypatch.setattr(log_proxy, "resolve_drone_ip", lambda _: "192.0.2.55")
        assert kwargs["include_timeline"]
        return {"parsed": True, "timeline": {"start_utc_ms": start, "end_utc_ms": start + 3000}}

    async def sessions(_ip):
        assert _ip == "192.0.2.55"
        assert not offline
        return {"sessions": [{"session_id": session, "modified": (start + 3000) / 1000}]}

    async def page(_ip, file_session, **query):
        assert _ip == "192.0.2.55"
        assert not offline and query["component"] == "smart_swarm.link"
        assert file_session == session and query["since"] and query["until"]
        def row(event, offset=100, hw_id="5"):
            return {"component": "smart_swarm.link", "session_id": session, "drone_id": hw_id,
                    "msg": "ignored", "extra": {"event": event, "observed_at_ms": start + offset,
                    "session_id": "command-uuid", "hw_id": hw_id, "schema_version": 1,
                    "position_age_ms": 17, "unrelated_private_data": "secret"}}
        return {"schema_version": "1.1", "has_more": False, "session_id": session,
                "lines": [row("session_start", 0), row("link_summary", 500), row("link_summary", 4500),
                          row("mode_requested", 600, "7"), row("session_end", 800)]}

    monkeypatch.setattr(ulog_analysis, "summarize_ulog_file_async", summary)
    monkeypatch.setattr(log_proxy, "fetch_drone_sessions", sessions)
    monkeypatch.setattr(log_proxy, "fetch_drone_session_content", page)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        job, path = await prepare(client, copies, len(VALID))
        offline = True
        assert job["status"] == "ready"
        reopened = ulog_copies.GcsUlogCopies(copies.root)
        monkeypatch.setattr(ulog_copies, "get_ulog_copies", lambda: reopened)
        assert (await client.get(path + "/summary", headers={"test-actor": "bob"})).status_code == 404
        result = await client.get(path + "/summary")
        assert result.status_code == 200
        assert result.headers["cache-control"] == "private, no-store"
        evidence = result.json()["companion_evidence"]
        assert evidence["status"] == "available"
        assert [r["label"] for r in evidence["events"]] == ["Session started", "Link sample", "Session ended"]
        assert all(r["session_id"] == session and r["command_id"] == "command-uuid" for r in evidence["events"])
        assert all(r["metrics"] == {"position_age_ms": 17} for r in evidence["events"])
        assert "secret" not in result.text
        assert (await client.delete(path + "?gcs_copy=true")).status_code == 200
        assert not list(copies.root.glob("*.evidence"))


@pytest.mark.asyncio
async def test_interrupted_capture_retains_raw_and_can_expire_after_restart(gcs, monkeypatch):
    import ulog_companion_evidence

    app, copies = gcs
    install_node(monkeypatch, VALID)
    started = asyncio.Event()

    async def summary(*args, **kwargs):
        return {"parsed": True, "timeline": {}}

    async def capture(*args):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(ulog_analysis, "summarize_ulog_file_async", summary)
    monkeypatch.setattr(ulog_companion_evidence, "collect_companion_evidence", capture)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        result = await client.post(BASE + "/files/9/download", params={"gcs_copy": "true"},
                                   json={"request_id": "test-copy"})
        assert result.status_code == 200
        await asyncio.wait_for(started.wait(), 2)
        handle = result.json()["job"]["job_id"]
        assert (await client.get(RECEIPT)).json()["job"]["phase"] == "verify"
        assert (await client.delete(BASE + "/downloads/" + handle + "?gcs_copy=true")).status_code == 409
        task, = copies.tasks.values()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        reopened = ulog_copies.GcsUlogCopies(copies.root)
        monkeypatch.setattr(ulog_copies, "get_ulog_copies", lambda: reopened)
        monkeypatch.setattr(log_proxy, "resolve_drone_ip", lambda _: None)
        items = (await client.get("/api/logs/ulog/copies")).json()
        assert len(items) == 1
        job = items[0]["job"]
        path = BASE + "/downloads/" + job["job_id"]
        assert (await client.get(path + "/content?gcs_copy=true")).content == VALID
        assert (await client.get(path + "/summary")).json()["companion_evidence"]["status"] == "unavailable"
        monkeypatch.setattr(ulog_copies, "_now", lambda: job["expires_at"] + 1)
        reopened.next_sweep = 0
        assert (await client.get("/api/logs/ulog/copies")).json() == []
        assert not list(copies.root.iterdir())


@pytest.mark.asyncio
async def test_interrupted_queue_reuses_native_job_without_duplicate_create(gcs, monkeypatch):
    app, copies = gcs
    calls = install_node(monkeypatch, VALID)
    copies.slots = asyncio.Semaphore(0)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        accepted = await client.post(BASE + "/files/9/download", params={"gcs_copy": "true"},
                                     json={"request_id": "test-copy"})
        assert accepted.status_code == 200
        await asyncio.sleep(0)
        task, = copies.tasks.values()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert (await client.get(RECEIPT)).json()["job"]["status"] == "queued"
        copies.slots.release()
        await asyncio.wait_for(asyncio.gather(*copies.tasks.values()), 5)
        assert (await client.get(RECEIPT)).json()["job"]["status"] == "ready"
        assert calls == ["create", "content"]


@pytest.mark.asyncio
async def test_verified_status_observes_gcs_copy_not_native_ready(gcs, monkeypatch):
    app, copies = gcs
    calls = install_node(monkeypatch, VALID)
    copying = asyncio.Event()
    release = asyncio.Event()
    original = log_proxy.open_drone_ulog_download_stream

    async def blocked_content(*args, **kwargs):
        copying.set()
        await release.wait()
        return await original(*args, **kwargs)

    async def unexpected_native_status(*args, **kwargs):
        pytest.fail('Verified status must not poll native-ready or depend on a live aircraft')

    monkeypatch.setattr(log_proxy, 'open_drone_ulog_download_stream', blocked_content)
    monkeypatch.setattr(log_proxy, 'fetch_drone_ulog_download_job', unexpected_native_status)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        accepted = await client.post(BASE + '/files/9/download',
                                     params={'gcs_copy': 'true', 'expected_size': len(VALID)},
                                     json={'request_id': 'test-copy'})
        assert accepted.status_code == 200
        path = BASE + '/downloads/' + accepted.json()['job']['job_id']
        try:
            await asyncio.wait_for(copying.wait(), 2)
            status = await client.get(path + '?gcs_copy=true')
            assert status.status_code == 200
            assert status.json()['job']['status'] != 'ready'
            assert (await client.get(path + '/content?gcs_copy=true')).status_code == 409
            assert (await client.get(path + '?gcs_copy=true', headers={'test-actor': 'bob'})).status_code == 404
            assert (await client.get(path + '?gcs_copy=true', headers={'test-role': 'viewer'})).status_code == 403
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(*copies.tasks.values()), 5)
        verified = await client.get(path + '?gcs_copy=true')
        assert verified.status_code == 200
        assert verified.json()['job']['phase'] == 'verified'
        assert (await client.get(path + '/content?gcs_copy=true')).content == VALID
        # Retained copy status survives cache-owner restart and an offline aircraft.
        copy_path = BASE + '/downloads/' + verified.json()['job']['job_id']
        monkeypatch.setattr(ulog_copies, 'get_ulog_copies', lambda: ulog_copies.GcsUlogCopies(copies.root))
        monkeypatch.setattr(log_proxy, 'resolve_drone_ip', lambda _: None)
        assert (await client.get(copy_path + '?gcs_copy=true')).json()['job']['phase'] == 'verified'
        assert (await client.get(copy_path + '?gcs_copy=true', headers={'test-actor': 'bob'})).status_code == 404
        assert calls == ['create', 'content']
