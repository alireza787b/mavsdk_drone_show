"""Private station archive and idempotent dashboard handoff using real age."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import pytest

from api_routes.station_recovery import create_station_recovery_router
from api_routes import station_recovery as recovery_routes
from src.project_data import station_recovery as recovery
from src.project_data.station_recovery_inventory import installation_inventory
from tools import mds_station_recovery as worker


BASE = "/api/v1/system/recovery"


def database(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE state (value TEXT NOT NULL)")
        db.execute("INSERT INTO state VALUES (?)", (value,))


@pytest.fixture
def installed(tmp_path, monkeypatch):
    if not shutil.which("age") or not shutil.which("age-keygen"):
        pytest.skip("Install the distro age and age-keygen binaries for protected recovery tests.")
    code = tmp_path / "source-code"
    code.mkdir()
    data = tmp_path / "station-data"
    for mode in ("real", "sitl"):
        database(data / mode / "station/active.sqlite3", mode)
        database(data / mode / "projects/catalog.sqlite3", mode)
        history = data / mode / "assets"
        history.mkdir()
        (history / "retained").write_bytes(f"retained-{mode}".encode())
    runtime = data / "runtime"
    runtime.mkdir()
    (runtime / "fleet_candidates.json").write_text('{"existing":true}')
    (runtime / "fleet_candidate_events.jsonl").write_text('{"status":"retained"}\n')
    managed = data / "fleet-sidecars"
    managed.mkdir()
    (managed / "smart-wifi-manager.json").write_text('{"site":"test"}')
    commands = tmp_path / "command-data"
    database(commands / "commands.sqlite3", "terminal-consumed-command")
    (commands / "retained.ulg").write_bytes(b"synthetic aircraft log")
    config = tmp_path / "gcs.env"
    dashboard = tmp_path / "dashboard.env"
    dashboard.write_text("MDS_DASHBOARD_PORT=3030\n")
    auth = {}
    for key in ("MDS_AUTH_USERS_FILE", "MDS_API_TOKENS_FILE", "MDS_AUTH_SESSION_SECRET_FILE", "MDS_AUTH_CSRF_SECRET_FILE"):
        path = tmp_path / key
        path.write_text(f"fixture-{key.lower()}")
        path.chmod(0o600)
        auth[key] = path
    config.write_text("\n".join(f"{key}={value}" for key, value in {
        "MDS_ACTIVE_CONFIG_BACKEND": "sqlite", "MDS_DATA_ROOT": data, "MDS_MODE": "real",
        "MDS_GCS_RUNTIME_DIR": runtime, "MDS_GCS_COMMAND_STATE_DIR": commands,
        "MDS_FLEET_SIDECAR_DIR": managed, "MDS_DASHBOARD_ENV_FILE": dashboard,
        "MDS_GCS_FLEET_RPC_CONCURRENCY": 6, **auth,
    }.items()) + "\n")
    env, items, external = installation_inventory(code, config)
    unit = worker.Installation(config, os.geteuid(), os.getegid(), env, items, external,
                               {"commit": "a" * 40, "version": "6.0"})
    unit.mailbox.initialize()
    calls = []
    monkeypatch.setattr(worker, "manager", calls.append)
    monkeypatch.setattr(worker, "wait_running", lambda installation: calls.append("running-verified"))
    app = FastAPI()

    @app.middleware("http")
    async def test_roles(request: Request, call_next):
        principal = request.headers.get("x-fixture-user", "admin")
        request.state.mds_auth_context = {"role": "viewer" if principal == "viewer" else "admin",
                                          "kind": "disabled" if principal == "local-demo" else "session"}
        return await call_next(request)

    app.include_router(create_station_recovery_router(code_root=code, config_path=config, worker_ready=lambda: True))
    with TestClient(app) as client:
        yield unit, client, calls


def protected_backup(unit, client):
    ident = str(uuid4())
    queued = client.post(BASE + "/backup", json={"request_id": ident})
    assert queued.status_code == 200 and queued.json()["phase"] == "queued", queued.text
    sync = client.post(BASE + "/backup", json={"request_id": ident})
    assert sync.json() == queued.json()
    worker.run(unit)
    status = client.get(BASE, params={"request_id": ident}).json()["operation"]
    assert status["phase"] == "ready" and status["key_available"]
    saved = client.get(f"{BASE}/{ident}/archive")
    identity = client.post(f"{BASE}/{ident}/key").text
    assert client.post(f"{BASE}/{ident}/key").text == identity
    assert saved.status_code == 200 and ident in saved.headers["content-disposition"]
    assert "AGE-SECRET" not in json.dumps(status)
    assert hashlib.sha256(saved.content).hexdigest() == status["sha256"]
    assert recovery.identity_digest(identity) == status["sha256"]
    return saved.content, identity, status["sha256"]


def upload(client, encrypted):
    ident = str(uuid4())
    options = {"headers": {"x-mds-request-id": ident, "content-type": "application/octet-stream"},
               "content": encrypted}
    result = client.post(BASE + "/restore", **options)
    assert result.status_code == 200 and result.json()["phase"] == "uploaded", result.text
    assert client.post(BASE + "/restore", **options).json() == result.json()
    return ident


def verify(unit, client, ident, identity, digest):
    response = client.post(f"{BASE}/{ident}/verify", json={"identity": identity, "sha256": digest})
    assert response.status_code == 200 and response.json()["phase"] == "queued", response.text
    assert client.post(f"{BASE}/{ident}/verify", json={"identity": identity, "sha256": digest}).json() == response.json()
    worker.run(unit)
    assert client.get(BASE).json()["operation"]["phase"] == "verified"
    assert not unit.mailbox.key(ident).exists()


def test_actual_backup_verify_apply_keeps_protected_history_and_same_operation(installed):
    unit, client, calls = installed
    encrypted, identity, digest = protected_backup(unit, client)
    assert calls == ["stop", "start", "running-verified"]
    ident = upload(client, encrypted)
    root = Path(unit.env["MDS_DATA_ROOT"])
    file = root / "real/assets/retained"
    file.write_text("independent destination")
    dashboard = Path(unit.env["MDS_DASHBOARD_ENV_FILE"])
    dashboard.write_text("REACT_APP_MDS_SERVER_URL=https://receiver.invalid\n")
    verify(unit, client, ident, identity, digest)
    assert file.read_text() == "independent destination"
    assert calls == ["stop", "start", "running-verified"]
    payload = {"confirmed": True}
    queued = client.post(f"{BASE}/{ident}/apply", json=payload)
    assert queued.json()["phase"] == "queued", queued.text
    assert client.post(f"{BASE}/{ident}/apply", json=payload).json() == queued.json()
    worker.run(unit)
    assert client.post(f"{BASE}/{ident}/apply", json=payload).json()["phase"] == "restored"
    assert calls == ["stop", "start", "running-verified"] * 2
    assert file.read_bytes() == b"retained-real"
    assert dashboard.read_text() == "REACT_APP_MDS_SERVER_URL=https://receiver.invalid\n"
    commands = Path(unit.env["MDS_GCS_COMMAND_STATE_DIR"])
    with sqlite3.connect(commands / "commands.sqlite3") as db:
        assert db.execute("SELECT value FROM state").fetchall() == [("terminal-consumed-command",)]
    assert (commands / "retained.ulg").read_bytes() == b"synthetic aircraft log"
    original = root.with_name(f".mds-recover-{ident}-project_data.previous")
    assert (original / "real/assets/retained").read_text() == "independent destination"
    assert not unit.mailbox.transaction.exists()


@pytest.mark.parametrize("damage", ["wrong-key", "corrupt", "space"])
def test_failed_verification_never_stops_gcs_and_can_discard(installed, monkeypatch, tmp_path, damage):
    unit, client, calls = installed
    encrypted, identity, digest = protected_backup(unit, client)
    if damage == "wrong-key":
        other = tmp_path / "other.key"
        worker.generate_key(other)
        identity = other.read_text()
    elif damage == "corrupt":
        encrypted = encrypted[:-20]
    ident = upload(client, encrypted)
    if damage == "space":
        monkeypatch.setattr(recovery.shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(10, 10, 0))
    queued = client.post(f"{BASE}/{ident}/verify", json={"identity": identity, "sha256": digest})
    assert queued.status_code == 200
    with pytest.raises(recovery.RecoveryError):
        worker.run(unit)
    assert client.get(BASE).json()["operation"]["phase"] == "failed"
    assert not unit.mailbox.key(ident).exists() and not unit.mailbox.stage(ident).exists()
    assert calls == ["stop", "start", "running-verified"]
    discarded = client.post(f"{BASE}/{ident}/discard")
    assert discarded.status_code == 200 and discarded.json()["phase"] == "queued"
    worker.run(unit)
    assert client.get(BASE).json()["operation"]["phase"] == "discarded"
    assert not unit.mailbox.artifact(ident).exists()


def test_failed_restart_restores_predecessor_and_keeps_command_owner(installed, monkeypatch):
    unit, client, calls = installed
    encrypted, identity, digest = protected_backup(unit, client)
    ident = upload(client, encrypted)
    verify(unit, client, ident, identity, digest)
    root = Path(unit.env["MDS_DATA_ROOT"])
    file = root / "real/assets/retained"
    file.write_text("working predecessor")
    restart_tries = []
    def check(_):
        restart_tries.append(1)
        if len(restart_tries) == 1:
            raise recovery.RecoveryError("Target startup failed.")
    monkeypatch.setattr(worker, "wait_running", check)
    assert client.post(f"{BASE}/{ident}/apply", json={"confirmed": True}).status_code == 200
    with pytest.raises(recovery.RecoveryError, match="startup failed"):
        worker.run(unit)
    assert len(restart_tries) == 2 and calls[-4:] == ["stop", "start", "stop", "start"]
    assert file.read_text() == "working predecessor"
    assert not unit.mailbox.transaction.exists()
    assert client.get(BASE).json()["operation"]["phase"] == "failed"


def test_recovery_has_no_sensitive_transfer_in_trusted_demo_or_viewer(installed):
    _, client, _ = installed
    demo = client.get(BASE, headers={"x-fixture-user": "local-demo"})
    assert demo.status_code == 200 and not demo.json()["available"] and not demo.json()["inventory"]
    assert client.post(BASE + "/backup", headers={"x-fixture-user": "local-demo"}, json={}).status_code == 403
    assert client.get(BASE, headers={"x-fixture-user": "viewer"}).status_code == 403
    assert client.post(f"{BASE}/{uuid4()}/key", headers={"x-fixture-user": "viewer"}).status_code == 403


def test_uploaded_restore_may_be_cancelled_before_worker_selection(installed):
    unit, client, calls = installed
    encrypted, identity, digest = protected_backup(unit, client)
    ident = upload(client, encrypted)
    result = client.post(f"{BASE}/{ident}/discard")
    assert result.status_code == 200 and result.json()["phase"] == "discarded"
    assert client.get(BASE, params={"request_id": ident}).json()["operation"]["phase"] == "discarded"
    assert not unit.mailbox.artifact(ident).exists()
    assert calls == ["stop", "start", "running-verified"]
    assert client.post(BASE + "/backup", json={}).json()["phase"] == "queued"


def test_missing_machine_tokens_can_be_backed_up_and_restore_removes_new_tokens(installed):
    unit, client, _ = installed
    tokens = Path(unit.env["MDS_API_TOKENS_FILE"])
    tokens.unlink()
    encrypted, identity, digest = protected_backup(unit, client)
    ident = upload(client, encrypted)
    tokens.write_text("tokens created after the snapshot")
    verify(unit, client, ident, identity, digest)
    assert client.post(f"{BASE}/{ident}/apply", json={"confirmed": True}).is_success
    worker.run(unit)
    assert not tokens.exists()


def test_low_space_capture_leaves_running_station_untouched(installed, monkeypatch):
    unit, client, calls = installed
    monkeypatch.setattr(recovery.shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(10, 10, 0))
    assert client.post(BASE + "/backup", json={}).is_success
    with pytest.raises(recovery.RecoveryError, match="insufficient free space"):
        worker.run(unit)
    assert calls == []
    assert client.get(BASE).json()["operation"]["phase"] == "failed"


def test_interrupted_host_config_swap_always_has_trusted_name_and_rolls_back(installed, monkeypatch):
    unit, client, calls = installed
    unit.config.write_text(unit.config.read_text() + "MDS_GCS_API_PORT=5031\n")
    encrypted, identity, digest = protected_backup(unit, client)
    ident = upload(client, encrypted)
    unit.config.write_text(unit.config.read_text().replace("5031", "5032"))
    before = unit.config.read_bytes()
    verify(unit, client, ident, identity, digest)
    replace_file = os.replace
    names = []

    def interrupt(source, target):
        if target == unit.config:
            assert unit.config.is_file()
            if Path(source).suffix == ".new":
                assert b"MDS_GCS_API_PORT=5032" in Path(source).read_bytes()
                replace_file(source, target)
                names.append("replacement-selected")
                raise OSError("simulated power loss after selecting settings")
            names.append("predecessor-restored")
        return replace_file(source, target)

    monkeypatch.setattr(worker.os, "replace", interrupt)
    assert client.post(f"{BASE}/{ident}/apply", json={"confirmed": True}).is_success
    with pytest.raises(recovery.RecoveryError):
        worker.run(unit)
    assert names == ["replacement-selected", "predecessor-restored"]
    assert unit.config.read_bytes() == before and not unit.mailbox.transaction.exists()
    assert calls[-3:] == ["stop", "start", "running-verified"]


def test_cli_copy_failure_does_not_leave_running_receipt(installed, monkeypatch, tmp_path):
    unit, client, calls = installed
    encrypted, identity, digest = protected_backup(unit, client)
    archived = tmp_path / "saved.tar.age"
    archived.write_bytes(encrypted)
    with pytest.raises(FileNotFoundError):
        worker.restore_from_files(unit, tmp_path / "missing.tar.age", identity, digest)
    assert client.get(BASE).json()["operation"]["phase"] == "ready"
    consistent_calls = list(calls)

    def disk_full(source, target):
        target.write(source.read(20))
        raise OSError("disk full")

    monkeypatch.setattr(worker.shutil, "copyfileobj", disk_full)
    with pytest.raises(OSError, match="disk full"):
        worker.restore_from_files(unit, archived, identity, digest)
    receipt = unit.mailbox.state()
    assert receipt["phase"] == "failed"
    assert not unit.mailbox.artifact(receipt["id"]).exists() and not unit.mailbox.key(receipt["id"]).exists()
    assert calls == consistent_calls
    assert client.post(BASE + "/backup", json={}).json()["phase"] == "queued"


def test_host_settings_restore_preserves_receiving_paths_ports_and_auth_protection(tmp_path):
    receiving = tmp_path / "receiving.env"
    receiving.write_text("MDS_AUTH_ENABLED=true\nMDS_API_AUTH_ENABLED=true\nMDS_MODE=sitl\n"
                         "MDS_API_TOKENS_FILE=/target/credentials.json\nMDS_GCS_COMMAND_STATE_DIR=/target/commands\n"
                         "MDS_GCS_API_PORT=5031\nMDS_DASHBOARD_PORT=3031\nMDS_GCS_FLEET_RPC_CONCURRENCY=2\n"
                         "MDS_PRESENCE_STALE_SEC=22\n")
    saved = tmp_path / "saved.env"
    saved.write_text("MDS_AUTH_ENABLED=false\nMDS_API_AUTH_ENABLED=false\nMDS_MODE=real\n"
                     "MDS_API_TOKENS_FILE=/source/credentials.json\nMDS_GCS_COMMAND_STATE_DIR=/source/commands\n"
                     "MDS_GCS_API_PORT=5030\nMDS_DASHBOARD_PORT=3030\nMDS_GCS_FLEET_RPC_CONCURRENCY=6\n"
                     "MDS_PRESENCE_STALE_SEC=10\n")

    worker._strip_or_restore_gcs_settings(saved, receiving)

    updated = worker.env_assignments(saved.read_text())
    prior = worker.env_assignments(receiving.read_text())
    assert updated == {**prior, "MDS_GCS_FLEET_RPC_CONCURRENCY": "6"}


def test_apply_respects_existing_station_storage_lease(installed):
    unit, client, _ = installed
    encrypted, identity, digest = protected_backup(unit, client)
    ident = upload(client, encrypted)
    verify(unit, client, ident, identity, digest)
    root = Path(unit.env["MDS_DATA_ROOT"])
    original = root / "real/assets/retained"
    original.write_text("manual station writer's current state")
    assert client.post(f"{BASE}/{ident}/apply", json={"confirmed": True}).is_success
    with worker.station_storage_lease(root / "real"), pytest.raises(recovery.RecoveryError):
        worker.run(unit)
    assert original.read_text() == "manual station writer's current state"


@pytest.mark.parametrize(("source_mode", "receiving_mode", "include_unused"), [
    ("sitl", "sitl", True), ("sitl", "real", True), ("real", "sitl", False), ("sitl", "real", False),
])
def test_station_restore_maps_command_history_and_logs_by_mode(installed, tmp_path, source_mode,
                                                       receiving_mode, include_unused):
    unit, client, calls = installed
    code = tmp_path / "source-code"

    def bind(installation, site, mode):
        state_home = tmp_path / f"{site}-state"
        active_commands = tmp_path / f"{site}-custom-commands"
        config, _ = worker.render_env_updates(installation.config.read_text(), {
            "MDS_MODE": mode, "XDG_STATE_HOME": state_home, "MDS_GCS_COMMAND_STATE_DIR": active_commands,
        })
        installation.config.write_text(config)
        env, items, external = installation_inventory(code, installation.config)
        paths = {name: state_home / "mds/gcs-commands" / f"{name}-5030" for name in ("real", "sitl")}
        paths[mode] = active_commands
        return replace(installation, env=env, items=items, external=external), paths

    def seed(paths, site):
        for mode, directory in paths.items():
            database(directory / "commands.sqlite3", f"{site}-{mode}-terminal-consumed")
            (directory / "retained.ulg").write_text(f"{site}-{mode}-log")

    def verify_history(paths, site):
        for mode, directory in paths.items():
            with sqlite3.connect(directory / "commands.sqlite3") as db:
                assert db.execute("SELECT value FROM state").fetchall() == [(f"{site}-{mode}-terminal-consumed",)]
            assert (directory / "retained.ulg").read_text() == f"{site}-{mode}-log"

    source, source_paths = bind(unit, "source", source_mode)
    captured = {mode: path for mode, path in source_paths.items() if mode == source_mode or include_unused}
    seed(captured, "source")
    encrypted, identity, digest = protected_backup(source, client)

    target, target_paths = bind(unit, "target", receiving_mode)
    seed(target_paths, "target")
    ident = upload(client, encrypted)
    verify(target, client, ident, identity, digest)
    verify_history(target_paths, "target")
    assert client.post(f"{BASE}/{ident}/apply", json={"confirmed": True}).is_success
    worker.run(target)

    verify_history({mode: target_paths[mode] for mode in captured}, "source")
    verify_history(captured, "source")
    if not include_unused:
        current = target_paths[receiving_mode]
        assert not current.exists()
        from command_journal import CommandJournal

        journal = CommandJournal(current)
        try:
            with sqlite3.connect(journal.database_path) as db:
                assert db.execute("SELECT count(*) FROM commands").fetchone() == (0,)
            assert not (current / "retained.ulg").exists()
        finally:
            journal.close()
    assert worker.env_assignments(target.config.read_text())["MDS_MODE"] == receiving_mode
    assert calls == ["stop", "start", "running-verified"] * 2


def test_backup_requires_source_mode_command_journal(installed):
    unit, client, calls = installed
    (Path(unit.env["MDS_GCS_COMMAND_STATE_DIR"]) / "commands.sqlite3").unlink()

    assert client.post(BASE + "/backup", json={}).is_success
    with pytest.raises(recovery.RecoveryError, match="missing its source mode command journal"):
        worker.run(unit)

    assert client.get(BASE).json()["operation"]["phase"] == "failed"
    assert calls == ["stop", "start", "running-verified"]


def test_unverified_source_mode_and_old_role_relative_format_are_rejected(installed):
    unit, _, _ = installed
    manifest, _ = recovery.build_manifest(unit.items, uid=unit.uid, gid=unit.gid, software=unit.software,
                                          source_mode="real", external=unit.external)
    locations = manifest["locations"]

    with pytest.raises(recovery.RecoveryError, match="Unsupported station backup format"):
        recovery.verify_manifest({**manifest, "version": 1}, locations, expected_software=unit.software)
    with pytest.raises(recovery.RecoveryError, match="no verified source runtime mode"):
        recovery.verify_manifest({**manifest, "source_mode": None}, locations, expected_software=unit.software)
    with pytest.raises(recovery.RecoveryError, match="missing its source mode command journal"):
        recovery.verify_manifest({**manifest, "source_mode": "sitl"}, locations, expected_software=unit.software)


@pytest.mark.parametrize("mode", ["real", "sitl"])
@pytest.mark.parametrize("relation", ["equal", "nested", "parent"])
def test_recovery_rejects_overlapping_command_mode_bindings(installed, tmp_path, mode, relation):
    unit, _, _ = installed
    state = tmp_path / "local-state"
    alternate = "sitl" if mode == "real" else "real"
    other_path = state / "mds/gcs-commands" / f"{alternate}-5030"
    overlap = {"equal": other_path, "nested": other_path / "nested", "parent": other_path.parent}
    configured, _ = worker.render_env_updates(unit.config.read_text(), {
        "MDS_MODE": mode, "XDG_STATE_HOME": state, "MDS_GCS_COMMAND_STATE_DIR": overlap[relation],
    })
    unit.config.write_text(configured)

    with pytest.raises(recovery.RecoveryError, match="REAL and SITL command storage must use separate directories"):
        installation_inventory(tmp_path / "source-code", unit.config)


def test_recovery_allows_a_mode_command_directory_inside_project_data(installed, tmp_path):
    unit, _, _ = installed
    project_root = Path(unit.env["MDS_DATA_ROOT"])
    configured, _ = worker.render_env_updates(unit.config.read_text(), {
        "XDG_STATE_HOME": tmp_path / "local-state",
        "MDS_GCS_COMMAND_STATE_DIR": project_root / "runtime/real-commands",
    })
    unit.config.write_text(configured)
    _, items, _ = installation_inventory(tmp_path / "source-code", unit.config)

    _, locations = recovery.inventory_roots(items, capture=False)

    assert locations["commands_real"] == {"root": "project_data", "relative": "runtime/real-commands"}
    assert locations["commands_sitl"] == {"root": "commands_sitl", "relative": "."}


def test_snapshot_refresh_preserves_previous_owner_until_worker_and_queue_are_idle(installed, tmp_path, monkeypatch):
    unit, _, _ = installed
    system = tmp_path / "installed-helpers"
    staged = system / ".station-recovery.replacement"
    (staged / "tools").mkdir(parents=True)
    (staged / recovery.BUNDLE_LEAVES).write_text("leaf.py\n")
    (staged / "leaf.py").write_text("# reviewed recovery worker\n")
    link = system / "station-recovery"
    previous = system / ".station-recovery.former"
    previous.mkdir()
    link.symlink_to(previous.name)
    monkeypatch.setattr(recovery, "INSTALLED_BUNDLE", link)
    monkeypatch.setattr(recovery, "owner_spool_for", lambda config: unit.mailbox.owner_path)
    monkeypatch.setattr(worker, "CODE", staged)
    monkeypatch.setattr(worker, "BINDING", staged / "station.json")
    monkeypatch.setattr(worker.pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=unit.uid, pw_gid=unit.gid))

    with unit.mailbox.locked("worker"), pytest.raises(recovery.RecoveryError, match="already busy"):
        worker.install_snapshot(unit.config, tmp_path / "source-code")
    assert link.resolve() == previous

    recovery.atomic_json(unit.mailbox.queue, {"action": "capture"})
    with pytest.raises(recovery.RecoveryError, match="Finish the current station recovery"):
        worker.install_snapshot(unit.config, tmp_path / "source-code")
    assert link.resolve() == previous
    unit.mailbox.queue.unlink()

    worker.install_snapshot(unit.config, tmp_path / "source-code")

    assert link.resolve() == staged and previous.is_dir()
    assert recovery.read_json(staged / "station.json")["config"] == str(unit.config)
    receipt = staged / recovery.BUNDLE_RECEIPT
    assert receipt.read_text().strip() == recovery.bundle_fingerprint(staged)
    assert receipt.stat().st_mode & 0o777 == 0o644


def test_recovery_disables_new_operations_when_installed_bundle_differs(installed, tmp_path, monkeypatch):
    unit, _, _ = installed
    code = tmp_path / "source-code"
    (code / "tools").mkdir()
    (code / recovery.BUNDLE_LEAVES).write_text("leaf.py\n")
    (code / "leaf.py").write_text("# current leaf\n")
    expected = recovery.bundle_fingerprint(code)
    assert expected != recovery.digest_file(code / "leaf.py")
    installed_digest = "f" * 64
    monkeypatch.setattr(recovery, "installed_bundle_matches", lambda digest: digest == installed_digest)
    monkeypatch.setattr(recovery_routes, "_worker_ready", lambda: True)
    app = FastAPI()

    @app.middleware("http")
    async def signed_in_admin(request: Request, call_next):
        request.state.mds_auth_context = {"kind": "session", "role": "admin"}
        return await call_next(request)

    app.include_router(create_station_recovery_router(code_root=code, config_path=unit.config))
    with TestClient(app) as client:
        unavailable = client.get(BASE).json()
        assert not unavailable["available"] and "GCS installer" in unavailable["reason"]
        assert client.post(BASE + "/backup", json={}).status_code == 409
        assert not unit.mailbox.queue.exists()

        installed_digest = expected
        assert client.get(BASE).json()["available"]
        assert client.post(BASE + "/backup", json={}).json()["phase"] == "queued"
