"""Actual async log proxy entry points over a synthetic companion HTTP service."""
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

import log_proxy
import node_http
from src.drone_api_routes import DRONE_ULOG_JOB_TOKEN_HEADER
from src.endpoint_paths import identity_headers
from src.enrollment_endpoints import ControlPolicy, ServiceIdentity
from src.security.auth import (
    AuthService, AuthSettings, MACHINE_CREDENTIAL_HEADER, ULOG_OP_DOWNLOAD_CONTENT,
    ULOG_OP_DOWNLOAD_CREATE, ULOG_OP_DOWNLOAD_STATUS, verify_machine_credential,
)
from tests.test_mds_logging.test_log_proxy import _ulog_job


@pytest.fixture
def proxy(tmp_path, monkeypatch):
    approval = ControlPolicy(hw_id="1", node_uuid="test-board", runtime_mode="sitl",
                             incarnation="1" * 64, revision="2" * 64,
                             primary_ip="192.0.2.11", backup_ip="10.1.1.11")
    native = ServiceIdentity(hw_id=approval.hw_id, node_uuid=approval.node_uuid, runtime_mode="sitl",
                             process_boot_id="test-process", target_guard=True)
    state = SimpleNamespace(approval=approval, native=native, current=approval, probes=[],
                            calls=[], clients=[], credentials=[], real_client=httpx.AsyncClient)
    fleet = [{"hw_id": approval.hw_id, "ip": approval.primary_ip}]
    monkeypatch.setattr(log_proxy, "load_config", lambda: fleet)
    monkeypatch.setenv("MDS_DRONE_API_PORT", "7070")
    monkeypatch.setenv("MDS_API_TOKENS_FILE", str(tmp_path / "tokens.json"))
    monkeypatch.setenv("MDS_AUTH_USERS_FILE", str(tmp_path / "users.json"))
    monkeypatch.setenv("MDS_API_AUTH_ENABLED", "true")
    auth = AuthService(AuthSettings.from_env())
    state.token = auth.store.create_token("synthetic-companion", scopes=["drone"])["token"]
    issue = auth.issue_machine_credential

    def issue_for_target(**arguments):
        state.credentials.append(arguments)
        return issue(**arguments)

    monkeypatch.setattr(auth, "issue_machine_credential", issue_for_target)
    monkeypatch.setattr(log_proxy, "build_auth_service", lambda: auth)

    def approved_for(hw_id, primary):
        if (hw_id, primary) == (approval.hw_id, approval.primary_ip):
            return state.current
        return None

    async def identify(address, port, *, timeout):
        assert port == 7070 and timeout > 0
        state.probes.append(address)
        return native if address == approval.backup_ip else None

    def serve(request):
        state.calls.append(request)
        return state.serve(request)

    def create_client(**kwargs):
        client = state.real_client(transport=httpx.MockTransport(serve), **kwargs)
        state.clients.append(client)
        return client

    monkeypatch.setattr(node_http, "_source", SimpleNamespace(get=approved_for))
    monkeypatch.setattr(node_http, "_port", 7070)
    monkeypatch.setattr(node_http, "probe_service_identity", identify)
    monkeypatch.setattr(log_proxy.httpx, "AsyncClient", create_client)
    state.fleet = fleet
    return state


def assert_ulog_request(proxy, request, method, path, operation, *, routed=True):
    path_ip = proxy.approval.backup_ip if routed else proxy.approval.primary_ip
    assert (request.method, request.url.host, request.url.path) == (method, path_ip, path)
    assert request.headers["Host"] == f"{path_ip}:7070"
    assert request.headers[DRONE_ULOG_JOB_TOKEN_HEADER] == "job-capability"
    claims = verify_machine_credential(request.headers[MACHINE_CREDENTIAL_HEADER],
        bearer_token=proxy.token, audience="mds-drone:1", operation=operation, consume_nonce=False)
    assert claims is not None
    if routed:
        assert request.headers["X-MDS-Target-Process"] == proxy.native.process_boot_id
    else:
        assert "X-MDS-Target-Process" not in request.headers


async def test_actual_proxy_backup_precedes_create_status_and_stream(proxy):
    path = "/api/v1/ulog/downloads/job-12"
    create_path = "/api/v1/ulog/files/12/download"

    def serve(request):
        headers = identity_headers(proxy.native)
        if request.method == "POST":
            return httpx.Response(200, json=_ulog_job(), headers=headers)
        if request.url.path.endswith("/content"):
            return httpx.Response(200, content=b"one ULog", headers={
                **headers, "Content-Type": "application/octet-stream", "Content-Length": "8",
                "Content-Disposition": "attachment; filename=fixture.ulg"})
        return httpx.Response(200, json=_ulog_job(status="ready"), headers=headers)

    proxy.serve = serve
    primary = proxy.approval.primary_ip
    request_id = str(uuid4())
    created = await log_proxy.create_drone_ulog_download_job(primary, 12, pos_id=3,
        access_token="job-capability", request_id=request_id)
    assert created == _ulog_job()
    result = await log_proxy.fetch_drone_ulog_download_job(primary, "job-12", access_token="job-capability")
    assert result == _ulog_job(status="ready")
    client, response = await log_proxy.open_drone_ulog_download_stream(primary, "job-12", access_token="job-capability")
    try:
        assert await response.aread() == b"one ULog"
        assert response.headers["Content-Disposition"] == "attachment; filename=fixture.ulg"
        assert response.headers["Content-Length"] == "8"
    finally:
        await response.aclose()
        await client.aclose()

    create, status, content = proxy.calls
    assert_ulog_request(proxy, create, "POST", create_path, ULOG_OP_DOWNLOAD_CREATE)
    assert json.loads(create.content) == {"pos_id": 3, "request_id": request_id}
    assert_ulog_request(proxy, status, "GET", path, ULOG_OP_DOWNLOAD_STATUS)
    assert_ulog_request(proxy, content, "GET", path + "/content", ULOG_OP_DOWNLOAD_CONTENT)
    assert proxy.probes == [primary, proxy.approval.backup_ip] * 3
    assert proxy.credentials == [
        {"audience": "mds-drone:1", "operation": op, "target_ip": primary}
        for op in (ULOG_OP_DOWNLOAD_CREATE, ULOG_OP_DOWNLOAD_STATUS, ULOG_OP_DOWNLOAD_CONTENT)
    ]
    assert all(client.is_closed for client in proxy.clients)


@pytest.mark.parametrize("kind", ["create", "status", "content"])
async def test_actual_credentialed_proxy_reply_loss_is_not_replayed(proxy, kind):
    def no_reply(request):
        raise httpx.ReadTimeout("reply lost", request=request)

    proxy.serve = no_reply
    primary = proxy.approval.primary_ip
    method, path, operation = {
        "create": ("POST", "/api/v1/ulog/files/12/download", ULOG_OP_DOWNLOAD_CREATE),
        "status": ("GET", "/api/v1/ulog/downloads/job-12", ULOG_OP_DOWNLOAD_STATUS),
        "content": ("GET", "/api/v1/ulog/downloads/job-12/content", ULOG_OP_DOWNLOAD_CONTENT),
    }[kind]
    call = {
        "create": (log_proxy.create_drone_ulog_download_job, 12),
        "status": (log_proxy.fetch_drone_ulog_download_job, "job-12"),
        "content": (log_proxy.open_drone_ulog_download_stream, "job-12"),
    }[kind]
    with pytest.raises(log_proxy.DroneProxyUnavailableError, match="reply lost"):
        await call[0](primary, call[1], access_token="job-capability")
    request, = proxy.calls
    assert_ulog_request(proxy, request, method, path, operation)
    assert proxy.probes == [primary, proxy.approval.backup_ip]
    assert len(proxy.credentials) == 1 and proxy.clients[0].is_closed


@pytest.mark.parametrize("content", [False, True])
async def test_actual_proxy_rechecks_recipient_after_minting_without_submitting(proxy, monkeypatch, content):
    issue = log_proxy.build_auth_service().issue_machine_credential

    def reassigned(**arguments):
        issued = issue(**arguments)
        proxy.fleet[0]["hw_id"] = "2"
        return issued

    monkeypatch.setattr(log_proxy.build_auth_service(), "issue_machine_credential", reassigned)
    primary = proxy.approval.primary_ip
    with pytest.raises(log_proxy.DroneProxyNotSubmittedError) as error:
        if content:
            await log_proxy.open_drone_ulog_download_stream(primary, "job-12", access_token="job-capability")
        else:
            await log_proxy.create_drone_ulog_download_job(primary, 12, access_token="job-capability")
    assert error.value.status_code == 409
    assert proxy.credentials[0]["audience"] == "mds-drone:1"
    assert not proxy.probes and not proxy.calls
    assert proxy.clients[0].is_closed


async def test_actual_content_auth_failure_allocates_no_http_pool(proxy):
    proxy.fleet.clear()
    with pytest.raises(log_proxy.DroneProxyResponseError) as error:
        await log_proxy.open_drone_ulog_download_stream(
            proxy.approval.primary_ip, "job-12", access_token="job-capability")
    assert error.value.status_code == 503
    assert not proxy.clients and not proxy.probes and not proxy.calls


class ObservedBody(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks
        self.read_count = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read_count += 1
            yield chunk

    async def aclose(self):
        self.closed = True


async def test_actual_proxy_release_after_partial_body_revocation(proxy):
    stream = ObservedBody([b"first", b"second"])
    proxy.serve = lambda _: httpx.Response(200, stream=stream, headers=identity_headers(proxy.native))
    primary = proxy.approval.primary_ip
    client, response = await log_proxy.open_drone_ulog_download_stream(primary, "job-12", access_token="job-capability")
    iterator = response.aiter_bytes()
    try:
        assert await anext(iterator) == b"first"
        proxy.current = None
        with pytest.raises(httpx.ReadError, match="changed during the transfer"):
            await anext(iterator)
        assert stream.read_count == 1 and stream.closed
    finally:
        await response.aclose()
        await client.aclose()
    assert len(proxy.calls) == 1 and client.is_closed


async def test_actual_proxy_preserves_status_and_bounds_error_content(proxy):
    stream = ObservedBody([b"x" * 4096] * 5)

    def serve(request):
        if request.url.path.endswith("/content"):
            return httpx.Response(429, stream=stream, headers=identity_headers(proxy.native))
        return httpx.Response(409, json={"detail": {"code": "job_busy"}}, headers=identity_headers(proxy.native))

    proxy.serve = serve
    primary = proxy.approval.primary_ip
    with pytest.raises(log_proxy.DroneProxyResponseError) as status:
        await log_proxy.fetch_drone_ulog_download_job(primary, "job-12", access_token="job-capability")
    assert (status.value.status_code, status.value.detail) == (409, {"code": "job_busy"})
    with pytest.raises(log_proxy.DroneProxyResponseError) as content:
        await log_proxy.open_drone_ulog_download_stream(primary, "job-12", access_token="job-capability")
    assert (content.value.status_code, content.value.detail) == (429, "Aircraft log request failed with HTTP 429")
    assert stream.read_count == 3 and stream.closed
    assert len(proxy.calls) == 2 and all(client.is_closed for client in proxy.clients)


async def test_no_backup_approval_preserves_raw_async_job_and_content(proxy):
    proxy.current = None

    def serve(request):
        if request.url.path.endswith("/content"):
            return httpx.Response(200, content=b"ULog")
        return httpx.Response(200, json=_ulog_job(status="ready"))

    proxy.serve = serve
    primary = proxy.approval.primary_ip
    assert await log_proxy.fetch_drone_ulog_download_job(primary, "job-12",
        access_token="job-capability") == _ulog_job(status="ready")
    client, response = await log_proxy.open_drone_ulog_download_stream(primary, "job-12", access_token="job-capability")
    try:
        assert await response.aread() == b"ULog"
    finally:
        await response.aclose()
        await client.aclose()
    status, content = proxy.calls
    assert_ulog_request(proxy, status, "GET", "/api/v1/ulog/downloads/job-12", ULOG_OP_DOWNLOAD_STATUS, routed=False)
    assert_ulog_request(proxy, content, "GET", "/api/v1/ulog/downloads/job-12/content",
                        ULOG_OP_DOWNLOAD_CONTENT, routed=False)
    assert proxy.probes == []


async def test_actual_session_proxy_keeps_filters_limits_and_status_over_backup(proxy):
    body = ObservedBody([b" " * (1024 * 1024), b"too much"])
    oversized_page = ObservedBody([b" " * (4 * 1024 * 1024), b"too much"])

    def serve(request):
        headers = identity_headers(proxy.native)
        if request.url.path == "/api/logs/sessions":
            return httpx.Response(200, stream=body, headers=headers)
        if request.url.path.endswith("/oversized"):
            return httpx.Response(200, stream=oversized_page, headers=headers)
        assert dict(request.url.params) == {"limit": "10", "cursor": "opaque-cursor"}
        return httpx.Response(409, json={"detail": "cursor changed"}, headers=headers)

    proxy.serve = serve
    primary = proxy.approval.primary_ip
    assert await log_proxy.fetch_drone_sessions(primary) is None
    with pytest.raises(log_proxy.DroneProxyResponseError) as oversized:
        await log_proxy.fetch_drone_session_content(primary, "oversized")
    assert oversized.value.status_code == 413
    with pytest.raises(log_proxy.DroneProxyResponseError) as conflict:
        await log_proxy.fetch_drone_session_content(primary, "session", cursor="opaque-cursor", limit=10)
    assert (conflict.value.status_code, conflict.value.detail) == (409, "cursor changed")
    assert body.closed and oversized_page.closed
    assert all(request.url.host == proxy.approval.backup_ip for request in proxy.calls)
    assert len(proxy.calls) == 3 and all(client.is_closed for client in proxy.clients)


async def test_actual_browser_content_limit_closes_approved_upstream(proxy, tmp_path, monkeypatch):
    import ulog_job_handles
    from log_routes import create_log_router

    body = ObservedBody([b"oversized"])
    proxy.serve = lambda _: httpx.Response(200, stream=body, headers={
        **identity_headers(proxy.native), "Content-Length": "9"})
    monkeypatch.setattr(ulog_job_handles, "require_raw_ulog_actor", lambda request: "test-owner")
    monkeypatch.setattr(ulog_job_handles, "resolve_ulog_job_handle", lambda *args, **kwargs:
                        SimpleNamespace(node_job_id="job-12", access_token="job-capability"))
    monkeypatch.setenv("MDS_ULOG_DOWNLOAD_MAX_BYTES", "8")
    app = FastAPI()
    app.include_router(create_log_router(log_dir=str(tmp_path)))
    async with proxy.real_client(transport=httpx.ASGITransport(app=app), base_url="http://station") as browser:
        result = await browser.get("/api/logs/drone/1/ulog/downloads/opaque-job/content")
    assert result.status_code == 413, result.text
    request, = proxy.calls
    assert_ulog_request(proxy, request, "GET", "/api/v1/ulog/downloads/job-12/content", ULOG_OP_DOWNLOAD_CONTENT)
    assert body.read_count == 0 and body.closed and proxy.clients[0].is_closed
