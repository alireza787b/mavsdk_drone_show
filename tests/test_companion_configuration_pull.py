"""Native pull, actual HTTP and durable external state without a flight runtime."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
from uuid import uuid4

import pytest

pytestmark = pytest.mark.asyncio

from src.project_data.contracts import MAX_PAYLOAD_BYTES
from src.project_data.node_cache import build_projection, PairingMismatch
from src.project_data.paths import ProjectPaths


def projection(revision=1, **overrides):
    return build_projection(**{**dict(deployment_id="station-a", project_id="project-a",
        device_uuid="node-a", incarnation="enrollment-a", hw_id=1, runtime_mode="real",
        revision=revision, payload={"fleet": [{"hw_id": 1, "pos_id": 7 + revision,
        "ip": "192.0.2.11", "mavlink_port": 14550}], "swarm": [{"hw_id": 1}], "origin": None}), **overrides})


@pytest.fixture
def endpoint(request, tmp_path):
    state = {"status": 200, "body": json.dumps({"intent_id": str(uuid4()),
        "projection": projection().model_dump(), "operational_adoption": False}).encode(), "seen": [], "headers": {}}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            state["seen"].append({"path": self.path, "headers": dict(self.headers),
                "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])))})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"accepted":true}')

        def do_GET(self):
            state["seen"].append({"path": self.path, "headers": dict(self.headers)})
            if state.get("blocked"):
                state["entered"].set()
                state["release"].wait(timeout=3)
            if state.get("slow_headers"):
                time.sleep(.2)
            self.send_response(state["status"])
            for key, value in state["headers"].items():
                self.send_header(key, value)
            self.end_headers()
            try:
                if state.get("slow"):
                    for byte in state["body"]:
                        self.wfile.write(bytes([byte]))
                        self.wfile.flush()
                        time.sleep(.02)
                else:
                    self.wfile.write(state["body"])
            except (BrokenPipeError, ConnectionResetError):
                pass
        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    scheme = "http"
    if getattr(request, "param", None) == "https":
        cert, key = tmp_path / "station.crt", tmp_path / "station.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
            "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        scheme = "https"
        state["ca_file"] = str(cert)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"{scheme}://127.0.0.1:{server.server_port}", state
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def setup(tmp_path, monkeypatch, endpoint):
    url, state = endpoint
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", url)
    monkeypatch.setenv("MDS_NODE_IDENTITY_FILE", str(tmp_path / "node_identity.json"))
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(tmp_path / "local.env"))
    monkeypatch.setenv("MDS_HW_ID", "1")
    monkeypatch.setenv("MDS_MODE", "real")
    identity = {"node_uuid": "node-a", "hw_id": 1, "runtime_mode": "real"}
    Path(tmp_path / "node_identity.json").write_text(json.dumps(identity))
    paths = ProjectPaths.resolve(code_root=tmp_path / "code", mode="real",
        environ={"MDS_DATA_ROOT": str(tmp_path / "data")})
    return paths, identity, state


def open_owner(setup):
    from src.project_data.companion_pull import CompanionConfigurationPull
    paths, identity, _ = setup
    return CompanionConfigurationPull(paths, identity=identity, process_boot_id=str(uuid4()))


async def test_initial_pull_uses_local_identity_persists_and_pins_a_consumer(setup, monkeypatch, tmp_path):
    paths, _, state = setup
    token = tmp_path / "token"
    token.write_text("mds_fixture_secret")
    monkeypatch.setenv("MDS_GCS_API_TOKEN_FILE", str(token))
    async with open_owner(setup) as owner:
        assert owner.selected_context() is None
        assert (await owner.refresh())["state"] == "selected"
        context = owner.selected_context()
        assert context.fleet_entry()["pos_id"] == 8
        assert owner.status()["consumers"] == {}
        state["body"] = json.dumps({"intent_id": str(uuid4()), "projection": projection(2).model_dump(),
                                    "operational_adoption": False}).encode()
        assert (await owner.refresh())["state"] == "selected"
        assert owner.selected_context().fleet_entry()["pos_id"] == 9
        assert context.fleet_entry()["pos_id"] == 8
    assert paths.mode_root.joinpath("node/config-cache.sqlite3").exists()
    request = state["seen"][0]
    assert request["path"].startswith("/api/v1/fleet/configuration?")
    assert "hw_id=1" in request["path"] and "node_uuid=node-a" in request["path"] and "runtime_mode=real" in request["path"]
    assert request["headers"]["Authorization"] == "Bearer mds_fixture_secret"
    async with open_owner(setup) as rebooted:
        assert rebooted.selected_context().revision == 2
        assert rebooted.status()["consumers"] == {}


@pytest.mark.parametrize("status,state_name", [(404, "awaiting_assignment"), (401, "access_denied"),
    (403, "access_denied"), (409, "review_required"), (502, "station_unavailable")])
async def test_unavailable_station_never_publishes_fake_configuration(setup, status, state_name):
    _, _, state = setup
    state["status"] = status
    async with open_owner(setup) as owner:
        assert (await owner.refresh())["state"] == state_name
        assert owner.selected_context() is None
        assert "mds_fixture_secret" not in json.dumps(owner.status())


async def test_unavailable_or_interrupted_fetch_keeps_the_last_durable_selection(setup):
    _, _, state = setup
    async with open_owner(setup) as owner:
        await owner.refresh()
        before = owner.selected_context()
        state["body"] = b'{"projection": '
        assert (await owner.refresh())["state"] == "invalid_response"
        assert owner.selected_context().digest == before.digest
        state["status"] = 503
        assert (await owner.refresh())["state"] == "station_unavailable"
        assert owner.selected_context().digest == before.digest


@pytest.mark.parametrize("changes", [{"device_uuid": "different-node"}, {"runtime_mode": "sitl"},
    {"project_id": "different-project"}, {"deployment_id": "different-station"}, {"incarnation": "replacement"}])
async def test_rebinding_or_wrong_receiver_never_replaces_the_installed_pairing(setup, changes):
    _, _, state = setup
    async with open_owner(setup) as owner:
        await owner.refresh()
        before = owner.selected_context()
        state["body"] = json.dumps({"intent_id": str(uuid4()), "projection": projection(2, **changes).model_dump(),
                                    "operational_adoption": False}).encode()
        assert (await owner.refresh())["state"] == "review_required"
        assert owner.selected_context().digest == before.digest


async def test_conditional_fetch_is_sent_only_after_persistence_and_checked_on_every_reconnect(setup):
    _, _, state = setup
    state["headers"]["ETag"] = '"configuration:' + json.loads(state["body"])["intent_id"] + '"'
    async with open_owner(setup) as owner:
        assert (await owner.refresh())["state"] == "selected"
        state["status"], state["body"] = 304, b""
        assert (await owner.refresh())["state"] == "unchanged"
        assert state["seen"][-1]["headers"]["If-None-Match"] == state["headers"]["ETag"]
    async with open_owner(setup) as rebooted:
        assert (await rebooted.refresh())["state"] == "invalid_response"
        assert "If-None-Match" not in state["seen"][-1]["headers"]
        assert rebooted.selected_context().revision == 1


async def test_native_fetch_rejects_redirect_without_following_or_forwarding_credentials(setup):
    _, _, state = setup
    state["status"] = 302
    state["headers"]["Location"] = "/somewhere-else"
    async with open_owner(setup) as owner:
        assert (await owner.refresh())["state"] == "invalid_response"
        assert owner.selected_context() is None
    assert len(state["seen"]) == 1


async def test_oversized_and_duplicate_key_projection_is_not_selected(setup):
    _, _, state = setup
    async with open_owner(setup) as owner:
        for body in (b" " * (MAX_PAYLOAD_BYTES + 1), b'{"projection":{},"projection":{}}'):
            state["body"] = body
            assert (await owner.refresh())["state"] == "invalid_response"
            assert owner.selected_context() is None


async def test_older_delayed_response_is_not_a_rollback(setup):
    _, _, state = setup
    async with open_owner(setup) as owner:
        old = state["body"]
        state["body"] = json.dumps({"intent_id": str(uuid4()), "projection": projection(2).model_dump(),
                                    "operational_adoption": False}).encode()
        await owner.refresh()
        state["body"] = old
        assert (await owner.refresh())["state"] == "review_required"
        assert owner.selected_context().revision == 2


async def test_one_native_owner_per_store_and_closed_owner_cannot_reopen_it(setup):
    async with open_owner(setup) as first:
        await first.refresh()
        with pytest.raises(RuntimeError, match="owner"):
            open_owner(setup)
    with pytest.raises(RuntimeError, match="closed"):
        await first.refresh()
    async with open_owner(setup) as next_boot:
        assert next_boot.selected_context().revision == 1


async def test_corrupt_selected_data_is_an_error_not_an_online_repair(setup):
    paths, _, state = setup
    async with open_owner(setup) as owner:
        await owner.refresh()
    database = paths.mode_root / "node/config-cache.sqlite3"
    database.write_bytes(b"corrupt")
    count = len(state["seen"])
    with pytest.raises(sqlite3.DatabaseError):
        open_owner(setup)
    assert len(state["seen"]) == count
    assert database.read_bytes() == b"corrupt"


async def test_changed_local_identity_is_rejected_before_fetch(setup):
    _, identity, state = setup
    async with open_owner(setup) as owner:
        await owner.refresh()
    identity["node_uuid"] = "replacement-node"
    with pytest.raises(PairingMismatch):
        open_owner(setup)
    assert len(state["seen"]) == 1


async def test_slow_trickle_cannot_keep_a_pull_running_indefinitely(setup, monkeypatch):
    import src.project_data.companion_pull as pull
    _, _, state = setup
    state["slow"] = True
    monkeypatch.setattr(pull, "FETCH_BODY_TIMEOUT_SEC", .05, raising=False)
    async with open_owner(setup) as owner:
        started = time.monotonic()
        assert (await owner.refresh())["state"] == "station_unavailable"
        assert time.monotonic() - started < 1
        assert owner.selected_context() is None


async def test_missing_installed_ledger_is_not_permission_to_repair_from_network(setup):
    paths, _, state = setup
    async with open_owner(setup) as owner:
        await owner.refresh()
    (paths.mode_root / "node/config-cache.sqlite3").unlink()
    before = len(state["seen"])
    with pytest.raises(FileNotFoundError):
        open_owner(setup)
    assert len(state["seen"]) == before


async def test_actual_heartbeat_uses_same_installed_proxy_path_without_a_host_override(endpoint, monkeypatch):
    from src.heartbeat_sender import HeartbeatSender
    from src.params import Params
    from types import SimpleNamespace
    url, state = endpoint
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", url + "/station")
    monkeypatch.setattr(Params, "GCS_IP", None)
    config = SimpleNamespace(hw_id=1, pos_id=0, detected_pos_id=0, config={})
    sender = HeartbeatSender(config)
    monkeypatch.setattr(sender, "_get_netbird_ip", lambda: None)
    monkeypatch.setattr(sender, "_get_network_info", lambda: {})
    monkeypatch.setattr(sender, "_interface_report", lambda *args: None)
    sender.send_heartbeat()
    assert state["seen"][0]["path"] == "/station/api/v1/fleet/heartbeats"
    assert state["seen"][0]["body"]["pos_id"] == 0
    assert state["seen"][0]["body"]["ip"] == "unknown"


async def test_status_is_available_while_a_network_response_is_waiting(setup):
    _, _, state = setup
    async with open_owner(setup) as owner:
        state.update(blocked=True, entered=threading.Event(), release=threading.Event())
        pulling = asyncio.create_task(owner.refresh())
        try:
            assert await asyncio.to_thread(state["entered"].wait, 1)
            status = await asyncio.wait_for(asyncio.to_thread(owner.status), timeout=.2)
            assert status["selected"] is None
            assert status["state"] == "receiving"
        finally:
            state["release"].set()
            await pulling


async def test_mutating_an_exposed_identity_cannot_retarget_the_native_owner(setup):
    _, _, state = setup
    async with open_owner(setup) as owner:
        exposed = owner.identity
        try:
            exposed.node_uuid = "changed-node"
        except (ValueError, AttributeError):
            pass
        assert (await owner.refresh())["state"] == "selected"
        assert "node_uuid=node-a" in state["seen"][0]["path"]


async def test_absolute_fetch_budget_includes_response_headers(setup, monkeypatch):
    import src.project_data.companion_pull as pull
    _, _, state = setup
    state["slow_headers"] = True
    monkeypatch.setattr(pull, "FETCH_BODY_TIMEOUT_SEC", .05, raising=False)
    async with open_owner(setup) as owner:
        started = time.monotonic()
        assert (await owner.refresh())["state"] == "station_unavailable"
        assert time.monotonic() - started < .18


async def test_delayed_response_cannot_publish_after_owner_lock_replacement(setup):
    paths, _, state = setup
    async with open_owner(setup) as owner:
        state.update(blocked=True, entered=threading.Event(), release=threading.Event())
        pulling = asyncio.create_task(owner.refresh())
        try:
            assert await asyncio.to_thread(state["entered"].wait, 1)
            lock = paths.mode_root / "node/pull-owner.lock"
            lock.rename(lock.with_suffix(".retired"))
            async with open_owner(setup) as successor:
                state["release"].set()
                with pytest.raises(ValueError, match="identity changed"):
                    await pulling
                assert successor.selected_context() is None
                assert not (paths.mode_root / "node/config-cache.sqlite3").exists()
        finally:
            state["release"].set()
            if not pulling.done():
                pulling.cancel()
                await asyncio.gather(pulling, return_exceptions=True)


async def test_first_publication_failure_reopens_as_bound_but_awaiting_data(setup, monkeypatch):
    from src.project_data.assets import AssetStore
    def fail_put(*args, **kwargs):
        raise OSError("injected disk failure")
    async with open_owner(setup) as owner:
        with monkeypatch.context() as fault:
            fault.setattr(AssetStore, "put", fail_put)
            with pytest.raises(OSError, match="injected disk failure"):
                await owner.refresh()
            assert owner.status()["state"] == "storage_error"
            assert owner.selected_context() is None
    async with open_owner(setup) as rebooted:
        assert rebooted.status()["state"] == "awaiting_assignment"
        assert rebooted.status()["consumers"] == {}
        assert (await rebooted.refresh())["state"] == "selected"


async def test_hot_sqlite_journal_reopens_the_last_committed_selection(setup):
    import subprocess
    import sys
    paths, _, _ = setup
    async with open_owner(setup) as owner:
        await owner.refresh()
    database = paths.mode_root / "node/config-cache.sqlite3"
    subprocess.run([sys.executable, "-c", "import sqlite3,os,sys; "
        "db=sqlite3.connect(sys.argv[1]); db.execute('PRAGMA cache_size=1'); "
        "db.execute('BEGIN IMMEDIATE'); db.execute(\"UPDATE cache_context SET boot_id='interrupted'\"); "
        "db.execute('CREATE TABLE interrupted (data BLOB)'); "
        "db.execute('INSERT INTO interrupted VALUES (?)',(bytes(2000000),)); os._exit(0)", str(database)], check=True)
    journal = database.with_name(database.name + "-journal")
    assert journal.read_bytes()[:8] != bytes(8)
    async with open_owner(setup) as recovered:
        assert recovered.selected_context().revision == 1
        assert recovered.selected_context().fleet_entry()["pos_id"] == 8
        assert recovered.status()["consumers"] == {}


async def test_wrong_response_tag_cannot_become_conditional_evidence(setup):
    _, _, state = setup
    state["headers"]["ETag"] = '"configuration:wrong-intent"'
    async with open_owner(setup) as owner:
        assert (await owner.refresh())["state"] == "invalid_response"
        assert owner.selected_context() is None


async def test_old_conditional_tag_does_not_verify_a_different_local_selection(setup):
    _, _, state = setup
    from src.project_data.node_cache import NodeConfigCache
    intent = json.loads(state["body"])["intent_id"]
    state["headers"]["ETag"] = f'"configuration:{intent}"'
    async with open_owner(setup) as owner:
        await owner.refresh()
        # A local publication between pulls must invalidate the old HTTP evidence.
        newer = projection(2)
        paths = setup[0]
        cache = NodeConfigCache.open_installed(paths, device_uuid="node-a", hw_id=1,
            runtime_mode="real", boot_id=owner.process_boot_id)
        try:
            cache.stage(newer)
            cache.select(2, newer.digest, expected_selected_revision=1)
        finally:
            cache.close()
        state["status"], state["body"] = 304, b""
        assert (await owner.refresh())["state"] == "invalid_response"
        assert "If-None-Match" not in state["seen"][-1]["headers"]
        assert owner.selected_context().revision == 2


async def test_empty_initialized_external_directories_can_receive_the_first_assignment(setup):
    paths, _, _ = setup
    paths.initialize()
    async with open_owner(setup) as owner:
        assert owner.selected_context() is None
        assert (await owner.refresh())["state"] == "selected"


@pytest.mark.parametrize("token_present", [False, True])
async def test_machine_identity_ignores_ambient_netrc_for_pull_and_heartbeat(setup, monkeypatch, tmp_path, token_present):
    from src.heartbeat_sender import HeartbeatSender
    from types import SimpleNamespace
    _, _, state = setup
    netrc = tmp_path / "netrc"
    netrc.write_text("machine 127.0.0.1 login unrelated password unrelated-password\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    if token_present:
        token = tmp_path / "token"
        token.write_text("mds_explicit_machine_secret")
        monkeypatch.setenv("MDS_GCS_API_TOKEN_FILE", str(token))
    else:
        monkeypatch.delenv("MDS_GCS_API_TOKEN_FILE", raising=False)
    async with open_owner(setup) as owner:
        assert (await owner.refresh())["state"] == "selected"
    config = SimpleNamespace(hw_id=1, pos_id=0, detected_pos_id=0, config={})
    sender = HeartbeatSender(config)
    monkeypatch.setattr(sender, "_get_netbird_ip", lambda: None)
    monkeypatch.setattr(sender, "_get_network_info", lambda: {})
    monkeypatch.setattr(sender, "_interface_report", lambda *args: None)
    sender.send_heartbeat()
    expected = "Bearer mds_explicit_machine_secret" if token_present else None
    assert len(state["seen"]) == 2
    assert all(request["headers"].get("Authorization") == expected for request in state["seen"])


async def test_redirect_is_rejected_without_waiting_for_its_response_body(setup):
    paths, _, state = setup
    state["status"] = 302
    state["headers"]["Location"] = "/another-service"
    state["slow"] = True
    async with open_owner(setup) as owner:
        started = time.monotonic()
        assert (await owner.refresh())["state"] == "invalid_response"
        assert time.monotonic() - started < .5
        assert len(state["seen"]) == 1
        assert not (paths.mode_root / "node/config-cache.sqlite3").exists()


@pytest.mark.parametrize("endpoint", ["https"], indirect=True)
async def test_https_station_verifies_its_certificate_and_honors_installed_ca(setup, monkeypatch):
    _, _, state = setup
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    async with open_owner(setup) as unknown_ca:
        assert (await unknown_ca.refresh())["state"] == "station_unavailable"
        assert unknown_ca.selected_context() is None
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", state["ca_file"])
    async with open_owner(setup) as trusted:
        assert (await trusted.refresh())["state"] == "selected"
        assert trusted.selected_context().fleet_entry()["pos_id"] == 8


async def test_cancelling_a_fetch_leaves_no_late_publication_and_allows_retry(setup):
    paths, _, state = setup
    async with open_owner(setup) as owner:
        state.update(blocked=True, entered=threading.Event(), release=threading.Event())
        pending = asyncio.create_task(owner.refresh())
        try:
            assert await asyncio.to_thread(state["entered"].wait, 1)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert owner.status()["state"] == "interrupted"
            assert not (paths.mode_root / "node/config-cache.sqlite3").exists()
        finally:
            state["blocked"] = False
            state["release"].set()
        assert (await owner.refresh())["state"] == "selected"


async def test_stopped_rebind_requires_exact_current_intent_and_preserves_prior_cache(setup, tmp_path, monkeypatch):
    from src.project_data.companion_commands import prepare_command_storage
    from src.project_data.companion_pairing import rebind_configuration, restore_configuration

    paths, identity, station = setup
    code = tmp_path / "code"
    prepare_command_storage(paths, identity=identity, code_root=code, fresh=True, stopped=True)
    async with open_owner(setup) as owner:
        assert (await owner.refresh())["state"] == "selected"
        previous = owner.selected_context()
        owner.record_running(previous, verified_consumers=("fleet",))
        with pytest.raises(ValueError, match="busy"):
            await rebind_configuration(paths, identity=identity, code_root=code, intent_id=str(uuid4()))
    live = paths.mode_root / "node" / "config-cache.sqlite3"
    old_bytes = live.read_bytes()
    intent = str(uuid4())
    station["body"] = json.dumps({
        "intent_id": intent, "projection": projection(2, deployment_id="station-b", project_id="project-b").model_dump(),
        "operational_adoption": False,
    }).encode()
    station["headers"] = {"ETag": f'"configuration:{intent}"'}
    with pytest.raises(ValueError, match="review_required"):
        await rebind_configuration(paths, identity=identity, code_root=code, intent_id=str(uuid4()))
    assert live.read_bytes() == old_bytes
    monkeypatch.setenv("MDS_DATA_ROOT", str(paths.root))
    script = Path(__file__).resolve().parents[1] / "tools/mds_companion_data.py"
    executed = await asyncio.to_thread(subprocess.run, [
        sys.executable, str(script), "--rebind-configuration", intent, "--stopped",
    ], cwd=tmp_path, text=True, capture_output=True, timeout=30)
    assert executed.returncode == 0, executed.stderr
    result = json.loads(executed.stdout)
    retained = live.with_name(result["previous_cache"])
    assert result["status"] == "rebound"
    assert retained.read_bytes() == old_bytes
    repeated = await rebind_configuration(paths, identity=identity, code_root=code, intent_id=intent)
    assert repeated["status"] == "already_rebound"
    async with open_owner(setup) as owner:
        assert owner.selected_context().revision == 2
        assert owner.status()["last_working"] is None
        owner.record_running(owner.selected_context(), verified_consumers=("fleet",))
    restored = restore_configuration(paths, identity=identity, code_root=code, intent_id=intent)
    assert restored["revision"] == previous.revision
    assert retained.read_bytes() == old_bytes
    async with open_owner(setup) as owner:
        assert owner.selected_context().revision == previous.revision
        assert owner.status()["last_working"]["digest"] == previous.digest
