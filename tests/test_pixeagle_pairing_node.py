"""Test opt-in check-in and bounded local camera work on a disposable companion."""

import asyncio
import json
import os
import ssl
import subprocess
import threading
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from src import heartbeat_sender
from src import pixeagle_pairing_node as camera


@pytest.fixture
def installed_camera(monkeypatch, tmp_path):
    setup = tmp_path / "pixeagle"
    setup.mkdir(mode=0o755)
    role_path = setup / "aircraft-role.json"
    role_path.write_text('{"version":1,"role":"camera_only"}')
    camera_id = str(uuid4())
    id_path = setup / "instance-id.json"
    id_path.write_text(json.dumps({"version": 1, "instance_id": camera_id}))
    role_path.chmod(0o644)
    id_path.chmod(0o644)
    monkeypatch.setattr(camera, "_PIXEAGLE_SETUP", setup)
    monkeypatch.setattr(camera, "_INSTALLER_UID", os.getuid())
    return camera_id, role_path, id_path


@pytest.fixture
def node_identity():
    return {"node_uuid": str(uuid4()), "hw_id": "42", "runtime_mode": "sitl"}


@pytest.mark.parametrize("damage", ["role", "permissions", "symlink", "owner", "duplicate", "oversize", "version"])
def test_camera_identity_requires_both_protected_records(installed_camera, monkeypatch, tmp_path, damage):
    expected, role, identity = installed_camera
    assert camera._camera_instance() == expected
    match damage:
        case "role":
            role.write_text('{"version":1,"role":"standalone"}')
        case "permissions":
            identity.chmod(0o666)
        case "symlink":
            target = tmp_path / "different.json"
            identity.rename(target)
            identity.symlink_to(target)
        case "owner":
            monkeypatch.setattr(camera, "_INSTALLER_UID", os.getuid() + 1)
        case "duplicate":
            identity.write_text(f'{{"version":2,"version":1,"instance_id":"{expected}"}}')
        case "oversize":
            identity.write_text(" " * 4097)
        case "version":
            identity.write_text(f'{{"version":true,"instance_id":"{expected}"}}')
    assert camera._camera_instance() is None


@pytest.mark.parametrize("case", ["ready", "no_assignment", "no_token", "http", "old_station", "denied", "unsigned"])
def test_heartbeat_only_schedules_authenticated_accepted_work(
    installed_camera, node_identity, monkeypatch, case,
):
    monkeypatch.setattr(heartbeat_sender.Params, "runtime_mode", "sitl")
    monkeypatch.setattr(heartbeat_sender, "load_node_identity", lambda: node_identity)
    monkeypatch.setattr(heartbeat_sender, "resolve_hw_id", lambda: 42)
    monkeypatch.setattr(
        heartbeat_sender, "resolve_runtime_mode",
        lambda: type("Mode", (), {"mode": "sitl"})(),
    )
    scheme = "http" if case == "http" else "https"
    base = f"{scheme}://station.test/prefix"
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", base)
    headers = {} if case == "no_token" else {"Authorization": "Bearer synthetic-test-token"}
    monkeypatch.setattr(heartbeat_sender, "gcs_auth_headers", lambda: headers)
    if case == "no_assignment":
        installed_camera[1].unlink()
    sender = heartbeat_sender.HeartbeatSender(identity=node_identity)
    monkeypatch.setattr(sender, "_get_netbird_ip", lambda: "192.0.2.42")
    monkeypatch.setattr(sender, "_get_network_info", lambda: {})
    monkeypatch.setattr(sender, "_interface_report", lambda *args, **kwargs: {
        **node_identity, "observed_at_ms": 1000, "addresses": [],
    })

    receipt = {"success": True, "accepted": case != "denied"}
    if case != "old_station":
        receipt["camera_pairing_pending"] = True
    if case == "unsigned":
        receipt.pop("accepted")
    sent = []
    scheduled = []

    class Response:
        status_code = 200

        def json(self):
            return receipt

    def post(url, **options):
        sent.append((url, options))
        return Response()

    monkeypatch.setattr(heartbeat_sender.requests, "post", post)
    monkeypatch.setattr(sender._camera_pairing, "schedule", scheduled.append)
    sender.send_heartbeat()
    assert len(sent) == 1
    url, options = sent[0]
    assert url.startswith(f"{base}/api/v1/")
    info = options["json"]["network_info"]
    available = case not in {"no_assignment", "no_token", "http"}
    assert info.get("camera_pairing_available") is (True if available else None)
    assert installed_camera[0] not in json.dumps(info)
    assert len(scheduled) == int(case == "ready")
    if scheduled:
        offer = scheduled[0]
        assert offer.url == f"{base}{camera._RECEIVER_PATH}"
        assert offer.identity.model_dump() == node_identity
        assert offer.authorization not in repr(offer)


def test_one_worker_at_a_time_and_stop_blocks_new_work(monkeypatch):
    stopped, entered, release = threading.Event(), threading.Event(), threading.Event()
    owner = camera.CameraPairingNode(stopped)
    processed = []

    def work(offer):
        processed.append(offer)
        entered.set()
        assert release.wait(2)

    monkeypatch.setattr(owner, "_run", work)
    owner.schedule("first")
    assert entered.wait(2)
    assert not owner.settled()
    owner.schedule("parallel")
    stopped.set()
    release.set()
    assert owner.settled(wait=True)
    owner.schedule("after-stop")
    assert processed == ["first"]


@pytest.fixture
def local_certificate(tmp_path):
    key, cert = tmp_path / "fixture.key", tmp_path / "fixture.crt"
    subprocess.run(
        ["openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-x509",
         "-days", "1", "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
         "-keyout", str(key), "-out", str(cert)],
        check=True, capture_output=True,
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    return tls, cert


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["valid", "local_error", "redirect", "bad_verb", "oversize", "stop"])
async def test_node_forwards_one_fixed_authenticated_work_item(
    installed_camera, node_identity, monkeypatch, local_certificate, case,
):
    tls, certificate = local_certificate
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(certificate))
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.setattr(camera, "read_gcs_api_token", lambda: "synthetic-test-token")
    monkeypatch.setattr(camera, "require_installed_identity", lambda identity: identity)
    stopped = threading.Event()
    owner = camera.CameraPairingNode(stopped)
    work_id = str(uuid4())
    requested = {"version": 1, "operation": "unknown" if case == "bad_verb" else "describe"}
    observed = []
    calls = []

    def exchange(request, *, deadline):
        calls.append(request)
        assert deadline > camera.time.monotonic()
        if case == "local_error":
            raise camera.CameraLocalError("Test failure details must stay on the node")
        return {"status": "staged"}

    monkeypatch.setattr(camera, "exchange", exchange)

    async def serve(reader, writer):
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("ascii").split("\r\n")
            method, target, _ = head[0].split()
            headers = dict(header.split(": ", 1) for header in head[1:] if header)
            body = await reader.readexactly(int(headers.get("Content-Length", 0)))
            observed.append((method, urlsplit(target), headers, body))
            response = json.dumps({"work_id": work_id, "request": requested}).encode()
            status = "200 OK"
            if method == "POST":
                status, response = "204 No Content", b""
            elif case == "redirect":
                status = "302 Found\r\nLocation: https://unapproved.test/other"
            elif case == "oversize":
                response = b" " * (camera._MAX_WORK_BYTES + 1)
            elif case == "stop":
                stopped.set()
            writer.write(
                f"HTTP/1.1 {status}\r\nConnection: close\r\nContent-Length: {len(response)}\r\n\r\n".encode()
                + response
            )
            await writer.drain()
        finally:
            writer.close()

    async with await asyncio.start_server(serve, "127.0.0.1", 0, ssl=tls) as server:
        port = server.sockets[0].getsockname()[1]
        origin = f"https://127.0.0.1:{port}/prefix"
        monkeypatch.setenv("MDS_GCS_API_BASE_URL", origin)
        offer = owner.prepare(
            heartbeat_url=f"{origin}/api/v1/fleet/heartbeats",
            report=node_identity,
            authorization="Bearer synthetic-test-token",
        )
        if case in {"redirect", "bad_verb", "oversize"}:
            with pytest.raises(ValueError):
                await owner._process(offer)
        else:
            await owner._process(offer)

    forward = case in {"valid", "local_error"}
    assert calls == ([requested] if forward else [])
    assert [row[0] for row in observed] == (["GET", "POST"] if forward else ["GET"])
    for _, url, headers, _ in observed:
        assert url.path == f"/prefix{camera._RECEIVER_PATH}"
        assert parse_qs(url.query) == {key: [value] for key, value in node_identity.items()}
        assert headers["Authorization"] == "Bearer synthetic-test-token"
    if forward:
        expected = {"status": "staged"} if case == "valid" else {"error": "camera_unavailable"}
        assert json.loads(observed[1][3]) == {"work_id": work_id, "result": expected}
