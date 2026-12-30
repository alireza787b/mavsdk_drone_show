"""Rehearse an offline move of the native GCS enrollment runtime directory."""

from hashlib import sha256
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys

import pytest


REPO = Path(__file__).resolve().parents[3]
PROBE = Path(__file__).with_name("enrollment_storage_probe.py").resolve()
LAUNCHER_PROBE = Path(__file__).with_name("enrollment_launcher_probe.py").resolve()
STATE = "fleet_candidates.json"
EVENTS = "fleet_candidate_events.jsonl"
OTHER_STATE = "other-owner/retained-state.bin"
ENROLLED = "real:rehearsal-node-18"
NEW_NODE = "real:rehearsal-node-19"


def _stage_software(source, destination):
    for name in ("functions", "gcs-server", "mds_logging", "src"):
        shutil.copytree(source / name, destination / name, ignore=shutil.ignore_patterns("__pycache__"))
    # The current GCS and standalone dashboard share the public settings reader.
    # Older release archives predate this dependency.
    public_settings = source / "tools" / "dashboard_public_settings.py"
    if public_settings.is_file():
        (destination / "tools").mkdir()
        shutil.copy2(public_settings, destination / "tools")
    return destination


def _start_registry(bwrap, software, backing, action, control_ip="203.0.113.18", *, mode="real"):
    child = subprocess.run(
        [bwrap, "--unshare-user", "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev",
         "--bind", str(backing), str(software / "runtime_data"), "--",
         sys.executable, "-I", "-B", str(PROBE), str(software), str(backing), action, control_ip, mode],
        capture_output=True, text=True, timeout=30,
    )
    assert child.returncode == 0, child.stderr
    return json.loads(child.stdout)


def _files(directory):
    return {path.relative_to(directory).as_posix(): path.read_bytes()
            for path in directory.rglob("*") if path.is_file()}


def _event_keys(event_bytes):
    return [(entry["event_type"], entry["candidate_id"])
            for entry in map(json.loads, event_bytes.splitlines())]


def _verify_enrolled(candidate, control_ip="203.0.113.18"):
    assert candidate["node_uuid"] == "rehearsal-node-18"
    assert candidate["hw_id"] == "18"
    assert candidate["runtime_mode"] == "real"
    assert candidate["registration_state"] == "accepted"
    assert candidate["resolution"] == "accepted_as_new"
    assert candidate["replacement_target_pos_id"] == "18"
    assert candidate["primary_control_ip"] == control_ip
    assert candidate["ip_addresses"] == ["192.0.2.18", "198.51.100.18"]


@pytest.fixture
def bwrap():
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        pytest.skip("Bubblewrap is required for the isolated runtime_data bind rehearsal")

    # Some CI kernels include bwrap but disable unprivileged user namespaces.
    capability = subprocess.run(
        [bwrap, "--unshare-user", "--unshare-net", "--ro-bind", "/", "/", "--", "/bin/true"],
        capture_output=True, text=True, timeout=10,
    )
    if capability.returncode and any(reason in capability.stderr.lower() for reason in (
        "no permissions to create", "operation not permitted", "permission denied",
    )):
        pytest.skip(f"Host disallows the isolated bind rehearsal: {capability.stderr.strip()}")
    assert capability.returncode == 0, capability.stderr
    return bwrap


@pytest.fixture
def previous_source():
    return Path(os.environ.get("MDS_REHEARSAL_PREVIOUS_SOFTWARE", REPO)).resolve()


def test_enrollment_storage_upgrade_and_rollback(tmp_path, bwrap, previous_source):
    previous_app = _stage_software(previous_source, tmp_path / "software-before")
    upgraded_app = _stage_software(REPO, tmp_path / "software-after")
    legacy = previous_app / "runtime_data"
    (legacy / OTHER_STATE).parent.mkdir(parents=True)
    (legacy / OTHER_STATE).write_bytes(b"other station owner\x00\n")

    # Let the previous release create the enrollment files at its legacy path.
    initial = _start_registry(bwrap, previous_app, legacy, "seed")
    _verify_enrolled(initial[ENROLLED])
    before = _files(legacy)
    assert set(before) == {STATE, EVENTS, OTHER_STATE}
    original_events = [("candidate.announced", ENROLLED), ("candidate.announced", ENROLLED),
                       ("candidate.accepted", ENROLLED)]
    assert _event_keys(before[EVENTS]) == original_events

    # Copy the entire offline directory, using an exclusive destination name.
    # A rejected repeated copy must leave the selected store intact.
    external = tmp_path / "installation" / "runtime_data"
    external.parent.mkdir()
    shutil.copytree(legacy, external, symlinks=True)
    assert _files(external) == before
    (upgraded_app / "runtime_data").mkdir()
    upgraded = _start_registry(bwrap, upgraded_app, external, "read")
    _verify_enrolled(upgraded[ENROLLED])
    restarted = _files(external)
    assert restarted[EVENTS] == before[EVENTS]
    assert restarted[OTHER_STATE] == before[OTHER_STATE]

    written = _start_registry(bwrap, upgraded_app, external, "append")
    _verify_enrolled(written[ENROLLED])
    assert written[NEW_NODE]["primary_control_ip"] == "192.0.2.19"
    assert written[NEW_NODE]["registration_state"] == "pending_operator_review"
    after = _files(external)
    assert set(after) == set(before)
    assert NEW_NODE in {record["candidate_id"] for record in json.loads(after[STATE])["candidates"]}
    assert after[EVENTS].startswith(before[EVENTS])
    assert _event_keys(after[EVENTS]) == original_events + [("candidate.announced", NEW_NODE)]
    assert after[OTHER_STATE] == before[OTHER_STATE]
    with pytest.raises(FileExistsError):
        shutil.copytree(legacy, external, symlinks=True)
    assert _files(external) == after

    # Software rollback retains the external mount containing the latest writes.
    rolled_back = _start_registry(bwrap, previous_app, external, "read")
    _verify_enrolled(rolled_back[ENROLLED])
    assert rolled_back[NEW_NODE]["primary_control_ip"] == "192.0.2.19"
    rollback_snapshot = _files(external)
    assert rollback_snapshot[EVENTS] == after[EVENTS]
    assert rollback_snapshot[OTHER_STATE] == after[OTHER_STATE]

    # If the layout itself must be rolled back, stage the latest data in a fresh
    # legacy tree. The original legacy copy is still an earlier snapshot.
    recovered_app = _stage_software(previous_source, tmp_path / "software-recovered")
    recovered = recovered_app / "runtime_data"
    shutil.copytree(external, recovered, symlinks=True)
    assert _files(recovered) == rollback_snapshot
    assert _start_registry(bwrap, recovered_app, recovered, "read") == rolled_back
    assert (recovered / EVENTS).read_bytes() == after[EVENTS]
    assert (recovered / OTHER_STATE).read_bytes() == after[OTHER_STATE]
    assert _files(external) == rollback_snapshot
    assert _files(legacy) == before
    assert list((upgraded_app / "runtime_data").iterdir()) == []


def _stage_launcher(source, destination, control_ip):
    software = _stage_software(source, destination)
    for name in ("config", "deployment", "resources", "smart_swarm_src"):
        shutil.copytree(source / name, software / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("VERSION", "process_formation.py"):
        shutil.copy2(source / name, software / name)
    (software / "data").mkdir()
    shutil.copy2(source / "data/origin.sitl.default.json", software / "data")
    roster = [{"hw_id": 18, "pos_id": 18, "ip": control_ip, "mavlink_port": 14550}]
    (software / "config.json").write_text(json.dumps({"version": 1, "drones": roster}))
    (software / "swarm.json").write_text(json.dumps({"version": 1, "assignments": []}))
    (software / "runtime_data").mkdir()
    return software


def _start_launcher(bwrap, software, backing, scratch, phase, payload=None, *, settings_override=None, station_edit=None, probe=LAUNCHER_PROBE):
    env_file = scratch / "gcs.env"
    local_env = scratch / "local.env"
    local_env.touch()
    settings = {
        "MDS_MODE": "real",
        "MDS_VENV_PATH": sys.prefix,
        "MDS_LOCAL_ENV_FILE": local_env,
        "MDS_LOG_DIR": scratch / "logs",
        "MDS_GCS_COMMAND_STATE_DIR": scratch / "commands",
        "MDS_GIT_AUTO_PUSH": "false",
        "MDS_GCS_ACCESS_LOGS": "true",
        "MDS_AUTH_ENABLED": "false",
        "MDS_API_AUTH_ENABLED": "false",
    }
    settings.update(settings_override or {})
    env_file.write_text("".join(f"{key}={shlex.quote(str(value))}\n" for key, value in settings.items()))
    child = subprocess.run(
        [
            bwrap, "--die-with-parent", "--unshare-user", "--unshare-pid", "--unshare-net",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/run",
            "--bind", str(backing), str(software / "runtime_data"),
            "--bind", str(scratch), str(scratch), "--chdir", str(software), "--",
            sys.executable, "-I", "-B", str(probe), str(software), str(backing),
            phase, str(scratch), os.readlink("/proc/self/ns/net"), json.dumps(payload), json.dumps(station_edit),
        ],
        env={
            "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
            "HOME": str(scratch),
            "TMPDIR": str(scratch),
            "PYTHONDONTWRITEBYTECODE": "1",
            "MDS_GCS_SYSTEM_CONFIG": str(env_file),
        },
        capture_output=True, text=True, timeout=55,
    )
    log_file = scratch / f"{phase}.log"
    assert child.returncode == 0, child.stderr + (log_file.read_text() if log_file.exists() else "")
    receipt = json.loads(child.stdout)
    (scratch / f"{phase}.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def test_native_enrollment_launcher_upgrade_and_restart(tmp_path, bwrap, previous_source):
    control_ip = "127.0.0.18"
    previous = _stage_launcher(previous_source, tmp_path / "previous", control_ip)
    upgraded = _stage_launcher(REPO, tmp_path / "upgraded", control_ip)
    legacy = previous / "runtime_data"
    _verify_enrolled(_start_registry(bwrap, previous, legacy, "seed", control_ip)[ENROLLED], control_ip)
    (legacy / OTHER_STATE).parent.mkdir()
    (legacy / OTHER_STATE).write_bytes(b"other station owner\x00\n")
    scratch = tmp_path / "launcher-receipts"
    scratch.mkdir()

    before_launch = _files(legacy)
    before = _start_launcher(bwrap, previous, legacy, scratch, "previous")
    _verify_enrolled(before["candidates"][ENROLLED], control_ip)
    assert (legacy / EVENTS).read_bytes() == before_launch[EVENTS]

    external = tmp_path / "persistent" / "runtime_data"
    external.parent.mkdir()
    shutil.copytree(legacy, external, symlinks=True)
    offline = _files(legacy)
    assert _files(external) == offline
    payload = {
        "runtime_mode": "real", "node_uuid": "rehearsal-node-19", "hw_id": 19,
        "primary_control_ip": "192.0.2.19", "hostname": "rehearsal-node-19",
    }
    cutover = _start_launcher(bwrap, upgraded, external, scratch, "cutover", payload)
    assert set(cutover["candidates"]) == {ENROLLED}
    _verify_enrolled(cutover["candidates"][ENROLLED], control_ip)
    assert cutover["announced"]["candidate_id"] == NEW_NODE
    after_events = (external / EVENTS).read_bytes()
    assert after_events.startswith(offline[EVENTS])
    assert _event_keys(after_events) == _event_keys(offline[EVENTS]) + [("candidate.announced", NEW_NODE)]
    assert json.loads(after_events.splitlines()[-1])["payload"]["hostname"] == payload["hostname"]

    for software, phase in ((upgraded, "restart"), (previous, "rollback")):
        reopened = _start_launcher(bwrap, software, external, scratch, phase)
        assert set(reopened["candidates"]) == {ENROLLED, NEW_NODE}
        _verify_enrolled(reopened["candidates"][ENROLLED], control_ip)
        assert reopened["candidates"][NEW_NODE]["primary_control_ip"] == payload["primary_control_ip"]
        assert reopened["candidates"][NEW_NODE]["hostname"] == payload["hostname"]
        assert reopened["candidates"][NEW_NODE]["registration_state"] == "pending_operator_review"
        assert (external / EVENTS).read_bytes() == after_events

    assert (external / OTHER_STATE).read_bytes() == offline[OTHER_STATE]
    assert _files(legacy) == offline
    assert not list((upgraded / "runtime_data").iterdir())
    (scratch / "legacy-events.jsonl").write_bytes(offline[EVENTS])
    (scratch / "persistent-events.jsonl").write_bytes(after_events)
    storage_receipt = {
        "offline_copy_sha256": {name: sha256(content).hexdigest() for name, content in offline.items()},
        "final_event_history_sha256": sha256(after_events).hexdigest(),
        "legacy_event_count": len(_event_keys(offline[EVENTS])),
        "final_event_count": len(_event_keys(after_events)),
        "sibling_file_preserved": True,
        "legacy_snapshot_preserved": True,
        "upgraded_checkout_mountpoint_empty": True,
    }
    (scratch / "storage.json").write_text(json.dumps(storage_receipt, indent=2) + "\n")


def _probe_credentials(scratch, *, include_companion=False):
    from dataclasses import replace
    from src.security.auth import AuthSettings, AuthStore

    tokens = scratch / "test-tokens.json"
    auth = AuthStore(replace(AuthSettings.from_env(), tokens_file=tokens))
    roles = {"probe-token": "admin"}
    if include_companion:
        roles["companion-token"] = "drone"
    for filename, role in roles.items():
        issued = auth.create_token(f"loopback-{role}", [role], ttl_seconds=600)
        with open(scratch / filename, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
            file.write(issued["token"])
    return {"MDS_API_AUTH_ENABLED": "true", "MDS_API_TOKENS_FILE": tokens,
                   "MDS_AUTH_USERS_FILE": scratch / "users.json",
                   "MDS_AUTH_CSRF_SECRET_FILE": scratch / "csrf",
                   "MDS_AUTH_SESSION_SECRET_FILE": scratch / "session"}


def _prepare_selected_project(paths):
    """The cutover fixture needs the project owner required by fleet Save."""
    from contextlib import closing
    from src.project_data.active_station import ActiveStationStore
    from src.project_data.assets import AssetStore
    from src.project_data.catalog import ProjectCatalog
    from src.project_data.service import ProjectService
    from src.project_data.resources import configuration_schema_version
    from src.project_data.station_sources import ActiveStationInputs, inspect_station
    from src.project_data.workspace import choose_workspace, read_workspace

    paths.initialize()
    station = ActiveStationStore(paths.active_station, paths.mode, read_only=True)
    with station.snapshot():
        fleet, swarm = station.read_pair()
        origin = station.read_origin()
    reviewed = inspect_station(REPO, paths.mode, include_custom_fields=True,
                               active_inputs=ActiveStationInputs(fleet, swarm, origin))
    fleet, swarm, origin = (reviewed[key].data for key in ("fleet", "swarm", "origin"))
    version = configuration_schema_version(fleet, origin)
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        saved = service.import_snapshot("Native cutover rehearsal", [{
            "domain": "fleet-plan", "payload": {"schema_version": version,
                "data": {"fleet": fleet, "swarm": swarm, "origin": origin}}, "assets": [],
        }], actor="rehearsal")
        choose_workspace(service, saved["project"]["project_id"],
                         expected_tag=read_workspace(catalog)["etag"], candidate_etag=None,
                         actor="rehearsal")


def test_native_launcher_active_station_sqlite_cutover_and_legacy_export(tmp_path, bwrap, previous_source):
    from src.project_data.paths import ProjectPaths
    from tools.mds_station_data import export_station, prepare_station

    previous = _stage_launcher(previous_source, tmp_path / "previous", "127.0.0.18")
    upgraded = _stage_launcher(REPO, tmp_path / "upgraded", "127.0.0.18")
    backing = previous / "runtime_data"
    scratch = tmp_path / "station-receipts"
    scratch.mkdir()
    paths = ProjectPaths(scratch / "data", "real")
    prepare_station(previous, paths)
    _prepare_selected_project(paths)
    credentials = _probe_credentials(scratch)
    selection = {**credentials, "MDS_DATA_ROOT": paths.root, "MDS_ACTIVE_CONFIG_BACKEND": "sqlite"}
    names = ["config.json", "swarm.json"]
    source_bytes = {name: (upgraded / name).read_bytes() for name in names}
    edit = {"callsign": "Workshop 18", "assignments": [{"hw_id": 18, "follow": 0, "field_label": "west"}]}
    initial = _start_launcher(bwrap, previous, backing, scratch, "files-before",
                              settings_override=credentials, station_edit={})["station"]
    assert initial["fleet"][0].get("callsign") is None and initial["formation"]["assignments"] == []
    announce = {"runtime_mode": "real", "hw_id": 19, "node_uuid": "rehearsal-node-19",
                "primary_control_ip": "127.0.0.19"}
    applied = _start_launcher(bwrap, upgraded, backing, scratch, "sqlite-save", payload=announce,
                              settings_override=selection, station_edit=edit)["station"]
    assert int(applied["fleet"][0]["hw_id"]) == applied["formation"]["assignments"][0]["hw_id"] == 19
    assert applied["fleet"][0]["callsign"] == edit["callsign"]
    assert applied["formation"]["assignments"][0]["field_label"] == "west"
    assert _start_launcher(bwrap, upgraded, backing, scratch, "sqlite-restart",
                           settings_override=selection, station_edit={})["station"] == applied
    assert {name: (upgraded / name).read_bytes() for name in names} == source_bytes
    exported = export_station(paths, tmp_path / "exported")
    for name in names:
        shutil.copy2(exported / name, previous / name)
    rolled_back = _start_launcher(bwrap, previous, backing, scratch, "files-rollback",
                                  settings_override=credentials, station_edit={})
    assert rolled_back["station"] == applied
    assert rolled_back["candidates"][NEW_NODE]["resolution"] == "replaced_existing"
    assert _event_keys((backing / EVENTS).read_bytes()).count(("candidate.replaced", NEW_NODE)) == 1


@pytest.mark.parametrize("mode", ["real", "sitl"])
def test_returning_companion_metadata_and_address_readback(tmp_path, bwrap, mode):
    from src.project_data.paths import ProjectPaths
    from tools.mds_station_data import export_station, prepare_station

    selected = "192.0.2.18"
    software = _stage_launcher(REPO, tmp_path / "software", selected)
    scratch = tmp_path / "receipts"
    node = scratch / "companion"
    node.mkdir(parents=True)
    suffix = "_sitl" if mode == "sitl" else ""
    names = (f"config{suffix}.json", f"swarm{suffix}.json")
    roster = software / names[0]
    original = json.loads((software / "config.json").read_text())
    if mode == "sitl":
        shutil.copy2(software / "swarm.json", software / names[1])
    original["drones"][0].update(callsign="Hangar 18", inventory_tag="KIT-18")
    roster.write_text(json.dumps(original))
    for name in names:
        shutil.copy2(software / name, node / name)
    shutil.copy2(roster, node / "online_config.json")
    original_bytes = roster.read_bytes()
    paths = ProjectPaths(scratch / "data", mode)
    prepare_station(software, paths)
    _prepare_selected_project(paths)
    backing = software / "runtime_data"
    _start_registry(bwrap, software, backing, "seed", selected, mode=mode)
    env = {**_probe_credentials(scratch, include_companion=True),
           "MDS_MODE": mode, "MDS_DATA_ROOT": paths.root, "MDS_ACTIVE_CONFIG_BACKEND": "sqlite"}
    identity = {"runtime_mode": mode, "node_uuid": "rehearsal-node-18", "hw_id": "18"}

    def observe(phase, edit=None):
        return _start_launcher(bwrap, software, backing, scratch, phase, identity, settings_override=env,
                               station_edit=edit, probe=PROBE.with_name("returning_companion_probe.py"))

    offline = observe("returned", {"callsign": "Survey 18"})
    assert offline["companion_after_heartbeat"] == original["drones"][0]
    assert offline["station"]["callsign"] == "Survey 18"
    assert (node / names[0]).read_bytes() == roster.read_bytes() == original_bytes

    # Deliberate stopped-node maintenance handoff, using the existing exporter.
    exported = export_station(paths, tmp_path / "export")
    for name in names:
        shutil.copy2(exported / name, node / name)
    installed = observe("after-install-and-restart")
    assert installed["companion_at_start"] == installed["companion_after_heartbeat"] == installed["station"]
    assert installed["station"] == offline["station"]
    assert installed["companion_at_start"]["inventory_tag"] == "KIT-18"
    assert installed["candidate"] == offline["candidate"] == f"{mode}:rehearsal-node-18"
    assert roster.read_bytes() == (node / "online_config.json").read_bytes() == original_bytes
    journal = scratch / "commands/commands.sqlite3"
    with sqlite3.connect(f"{journal.as_uri()}?mode=ro", uri=True) as db:
        assert db.execute("SELECT count(*) FROM commands").fetchone() == (0,)


@pytest.mark.parametrize("mode", ["real", "sitl"])
def test_origin_native_save_restart_and_legacy_export(tmp_path, bwrap, previous_source, mode):
    from src.project_data.paths import ProjectPaths
    from tools.mds_station_data import export_station, prepare_station

    software = _stage_launcher(REPO, tmp_path / "software", "192.0.2.18")
    previous = _stage_launcher(previous_source, tmp_path / "previous", "192.0.2.18")
    if mode == "sitl":
        for tree in (software, previous):
            for domain in ("config", "swarm"):
                shutil.copy2(tree / f"{domain}.json", tree / f"{domain}_sitl.json")
    scratch = tmp_path / "origin-receipts"
    scratch.mkdir()
    paths = ProjectPaths(scratch / "data", mode)
    prepare_station(software, paths)
    auth = _probe_credentials(scratch)
    environment = dict(auth, MDS_MODE=mode, MDS_DATA_ROOT=paths.root)
    # Simulate an obsolete legacy coordinate left behind after preparation.
    checkout = software / "data/origin.json"
    old_file = json.dumps({"version": 2, "lat": 77, "lon": 76, "alt": 75, "alt_source": "manual"})
    checkout.write_text(old_file)

    def start(tree, phase, backend, status=200, edit=None, *, review_origin=True):
        return _start_launcher(
            bwrap, tree, tree / "runtime_data", scratch, phase,
            {"expected_status": status, "review_origin": review_origin},
            settings_override=dict(environment, MDS_ACTIVE_CONFIG_BACKEND=backend),
            probe=PROBE.with_name("origin_launcher_probe.py"), station_edit=edit,
        )

    manual = {"lat": 0.0, "lon": 0.0, "alt": 123.25}
    update = start(software, "sqlite-save", "sqlite", status=404 if mode == "real" else 200, edit=manual)
    if mode == "sitl":
        assert update["before"]["source"] == "sitl_default"
    for key, value in manual.items():
        assert update["origin"][key] == value
    assert update["origin"]["source"] == "manual" and update["origin"]["timestamp"] > 0
    assert update["review_source"] == ["Active station SQLite (origin)"]
    reopened = start(software, "sqlite-restart", "sqlite")
    assert reopened["origin"] == reopened["before"] == update["origin"]
    assert checkout.read_text() == old_file
    exported = export_station(paths, tmp_path / "legacy-export")
    shutil.copytree(exported, software, dirs_exist_ok=True)
    file_review = start(software, "files-review", "files")
    assert file_review["origin"] == update["origin"]
    assert file_review["review_source"] == ["data/origin.json"]
    shutil.copytree(exported, previous, dirs_exist_ok=True)
    # The legacy API is available before Mission Config station preview.
    rolled_back = start(previous, "files-rollback", "files", review_origin=False)
    assert rolled_back["origin"] == update["origin"]
    journal = scratch / "commands/commands.sqlite3"
    with sqlite3.connect(f"{journal.as_uri()}?mode=ro", uri=True) as db:
        assert db.execute("SELECT count(*) FROM commands").fetchone() == (0,)
