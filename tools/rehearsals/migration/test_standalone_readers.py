"""Exercise standalone readers against synthetic, isolated files."""

from http.client import HTTPMessage
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
from types import ModuleType, SimpleNamespace
from urllib.error import HTTPError

import pytest

from tools import validate_configuration_runtime as validator
from tools.prepare_swarm_trajectory_demo import read_demo_origin


ROOT = Path(__file__).resolve().parents[3]
FLEET = [
    {"hw_id": 11, "pos_id": 3, "ip": "192.0.2.11", "mavlink_port": 14551},
    {"hw_id": 12, "pos_id": 9, "ip": "192.0.2.12", "mavlink_port": 14552},
]
RTK_ROWS = [{"id": 3, "ip": "192.0.2.11"}, {"id": 9, "ip": "192.0.2.12"}]
DEFAULT_ORIGIN = {"version": 2, "lat": 1, "lon": 2, "alt": 3, "alt_source": "sitl_default"}


def put_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")


@pytest.fixture
def rtk_loader(tmp_path, monkeypatch):
    # Deliberately only supply enough to import the GUI module. Any attempt to
    # initialize Tk, serial, or MAVLink would fail the test.
    imports = {
        "serial": (),
        "serial.tools": ("list_ports",),
        "pymavlink": ("mavutil",),
        "tkinter": ("ttk", "scrolledtext", "messagebox", "font"),
    }
    for name, attributes in imports.items():
        module = ModuleType(name)
        for attribute in attributes:
            setattr(module, attribute, ModuleType(attribute))
        monkeypatch.setitem(sys.modules, name, module)

    rel = Path("tools/rtk_streamer_gui/main.py")
    script = tmp_path / rel
    script.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / rel, script)
    monkeypatch.chdir(tmp_path)
    spec = importlib.util.spec_from_file_location("rehearsal_rtk_streamer", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    try:
        yield module.DroneConfig
    finally:
        module.logger.removeHandler(module.fh)
        module.fh.close()


def test_rtk_reads_checkout_real_roster_with_raw_and_wrapped_json(tmp_path, monkeypatch, rtk_loader):
    monkeypatch.setenv("MDS_MODE", "sitl")
    monkeypatch.setenv("MDS_ACTIVE_CONFIG_BACKEND", "sqlite")
    monkeypatch.setenv("MDS_DATA_ROOT", str(tmp_path / "external"))
    real_path = tmp_path / "config.json"
    sitl_path = tmp_path / "config_sitl.json"
    put_json(sitl_path, [{"hw_id": 20, "pos_id": 4, "ip": "198.51.100.20"}])
    with pytest.raises(FileNotFoundError, match="config.json"):
        rtk_loader().load()
    assert rtk_loader(sitl_path).load() == [{"id": 4, "ip": "198.51.100.20"}]

    rows = [*FLEET, {"hw_id": 13, "ip": "192.0.2.13"}, {"pos_id": 5}, {"ip": "192.0.2.15"}]
    for payload in (rows, {"version": 1, "drones": rows}):
        put_json(real_path, payload)
        before = real_path.read_bytes()
        assert rtk_loader().load() == [*RTK_ROWS, {"id": 13, "ip": "192.0.2.13"}]
        assert real_path.read_bytes() == before
    real_path.write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        rtk_loader().load()


@pytest.mark.parametrize(("mode", "suffix"), [("real", ""), ("sitl", "_sitl")])
def test_rtk_and_demo_read_native_export(tmp_path, rtk_loader, mode, suffix):
    source = tmp_path / "station"
    database = tmp_path / "external"
    output = tmp_path / "export"
    override = {"version": 2, "lat": 0, "lon": -2, "alt": 0, "alt_source": "manual"}
    roster = f"config{suffix}.json"
    put_json(source / roster, {"version": 1, "drones": FLEET})
    put_json(source / f"swarm{suffix}.json", {"version": 1, "assignments": []})
    put_json(source / "data/origin.json", override)
    executable = [sys.executable, str(ROOT / "tools/mds_station_data.py")]
    settings = ["--mode", mode, "--data-root", str(database)]
    for command in (["prepare", "--station-root", str(source)], ["export", "--output", str(output)]):
        result = subprocess.run([*executable, *command, *settings], capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stderr
    exported_roster = output / roster
    exported_origin = output / "data/origin.json"
    before = exported_roster.read_bytes(), exported_origin.read_bytes()
    assert rtk_loader(exported_roster).load() == RTK_ROWS
    if mode == "real":
        shutil.copyfile(exported_roster, tmp_path / roster)
        assert rtk_loader().load() == RTK_ROWS
    assert read_demo_origin(output) == {"lat": 0.0, "lon": -2.0, "alt": 0.0}
    assert (exported_roster.read_bytes(), exported_origin.read_bytes()) == before


@pytest.mark.parametrize(
    ("process_mode", "installed_mode", "roster", "local_env_present", "expected_roster", "warnings"),
    [
        (None, "real", "config.json", True, "config.json", 0),
        (" SITL ", "real", "config_sitl.json", True, "config_sitl.json", 0),
        ("sitl", "real", "config.json", True, "config_sitl.json", 1),
        (None, None, "config.json", False, "config_sitl.json", 2),
        ("", "real", "config_sitl.json", True, "config_sitl.json", 0),
    ],
)
def test_recovery_health_reports_selected_file_inventory(
    tmp_path, process_mode, installed_mode, roster, local_env_present, expected_roster, warnings,
):
    script = tmp_path / "tools/recovery.sh"
    script.parent.mkdir()
    shutil.copyfile(ROOT / "tools/recovery.sh", script)
    local_env = tmp_path / "fixture with spaces.env"
    if local_env_present:
        local_env.write_text(f"MDS_MODE={installed_mode}\n", encoding="utf-8")
    put_json(tmp_path / roster, {"version": 1, "drones": FLEET})

    # Use the real shell entry point with a deterministic service and git probe.
    # These stubs never inspect the host or accept a mutating systemctl verb.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub_commands = {
        bin_dir / "systemctl": '[[ "$1" == is-active && "$2" == --quiet ]]',
        bin_dir / "git": 'case "$*" in *--abbrev-ref*) echo synthetic;; *--short*) echo 1234567;; esac',
        tmp_path / "venv/bin/python": "exit 99",
    }
    for path, command in stub_commands.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/bash\n{command}\n", encoding="utf-8")
        path.chmod(0o700)

    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "MDS_LOCAL_ENV_FILE": str(local_env),
        "MDS_HOME": str(tmp_path),
        "MDS_ACTIVE_CONFIG_BACKEND": "sqlite",
    }
    if process_mode is not None:
        env["MDS_MODE"] = process_mode
    result = subprocess.run(["/bin/bash", script, "health"], env=env, cwd=tmp_path,
                            capture_output=True, text=True, timeout=10, check=True)
    report = result.stdout
    assert "Companion configuration file inventory" in report
    assert f"{expected_roster} {'exists' if roster == expected_roster else 'missing'}" in report
    assert f"{local_env} {'exists' if local_env_present else 'missing'}" in report
    if warnings:
        assert f"Health check found {warnings} warning(s)" in report
        assert "no issues found" not in report
    else:
        assert "Health check passed - no issues found" in report


def test_standalone_origin_reader_precedence_and_checkout_snapshot(tmp_path, monkeypatch):
    default_path = tmp_path / "data/origin.sitl.default.json"
    override_path = tmp_path / "data/origin.json"
    external = tmp_path / "external"
    monkeypatch.setenv("MDS_MODE", "real")
    monkeypatch.setenv("MDS_ACTIVE_CONFIG_BACKEND", "sqlite")
    monkeypatch.setenv("MDS_DATA_ROOT", str(external))
    put_json(default_path, DEFAULT_ORIGIN)

    assert validator.load_origin_file_snapshot(tmp_path) == {
        "exists": False, "path": str(override_path), "content": None,
    }
    assert read_demo_origin(tmp_path) == {"lat": 1.0, "lon": 2.0, "alt": 3.0}
    raw = '{ "lat": 0, "lon": 0, "alt": 0, "version": 2, "alt_source": "manual" }\n'
    override_path.write_text(raw, encoding="utf-8")
    assert read_demo_origin(tmp_path) == {"lat": 0.0, "lon": 0.0, "alt": 0.0}
    assert read_demo_origin(tmp_path, default_path) == {"lat": 1.0, "lon": 2.0, "alt": 3.0}
    assert validator.load_origin_file_snapshot(tmp_path) == {
        "exists": True, "path": str(override_path), "content": raw.encode(),
    }
    assert override_path.read_bytes() == raw.encode()
    override_path.write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        read_demo_origin(tmp_path)
    assert not external.exists()


def origin_response(storage):
    response = io.BytesIO(b'{"lat": 0, "lon": 0, "alt": 0}')
    response.headers = HTTPMessage()
    for value in storage:
        response.headers.add_header("x-mds-origin-storage", value)
    return response


@pytest.mark.parametrize("storage", [(), ("files",)])
def test_validator_preflight_accepts_files_and_unmarked_legacy_responses(monkeypatch, storage):
    expected_url = "http://station.invalid/api/v1/origin"

    def get_response(url, *, timeout):
        assert url == expected_url
        return origin_response(storage)

    monkeypatch.setattr(validator.urllib.request, "urlopen", get_response)
    assert validator.ApiClient("http://station.invalid").get_origin_for_file_restore() == {
        "lat": 0, "lon": 0, "alt": 0,
    }


@pytest.mark.parametrize(
    ("storage", "status", "error"),
    [
        (("sqlite",), 200, "requires file-backed origin storage"),
        (("unknown",), 200, "requires file-backed origin storage"),
        (("files", "sqlite"), 200, "requires file-backed origin storage"),
        (("sqlite",), 404, "HTTP 404"),
    ],
)
def test_validator_rejects_unrestorable_origin_before_writes(tmp_path, monkeypatch, storage, status, error):
    base_url = "http://station.invalid"
    origin_path = tmp_path / "data/origin.json"
    put_json(origin_path, DEFAULT_ORIGIN)
    before = origin_path.read_bytes()
    report = tmp_path / "report.json"
    args = SimpleNamespace(base_url=base_url, repo_root=tmp_path, drone_ids=[11], json_output=report)
    requests = []

    def get_response(url, *, timeout):
        assert url == base_url + "/api/v1/origin"
        requests.append(url)
        response = origin_response(storage)
        if status == 404:
            raise HTTPError(url, status, "Origin not set", response.headers, response)
        return response

    monkeypatch.setattr(validator, "parse_args", lambda: args)
    monkeypatch.setattr(validator, "wait_api_ready", lambda client: {"ok": True})
    monkeypatch.setattr(validator, "fetch_and_require_sitl_runtime", lambda url: {"mode": "sitl"})
    monkeypatch.setattr(validator.urllib.request, "urlopen", get_response)
    assert validator.main() == 1
    assert requests == [base_url + "/api/v1/origin"]
    outcome = json.loads(report.read_text(encoding="utf-8"))
    assert outcome["result"] == "FAIL"
    assert error in outcome["error"]
    assert outcome["cleanup"] == {"steps": []}
    assert origin_path.read_bytes() == before


@pytest.mark.parametrize("original, fail_restore", [
    (b'{\r\n  "version": 1,\r\n  "lat": 1, "lon": 2\r\n}\r\n', False),
    (None, False),
    (b'{\r\n  "lat": 1, "lon": 2\r\n}\r\n', True),
])
def test_validator_rolls_back_origin_bytes_after_migrating_read(tmp_path, monkeypatch, original, fail_restore):
    base_url = "http://station.invalid"
    origin_path = tmp_path / "data/origin.json"
    origin_path.parent.mkdir()
    if original is not None:
        origin_path.write_bytes(original)
    computed = {"lat": 1, "lon": 2, "alt": 3}
    state = {"fleet": FLEET, "swarm": {"assignments": [{"hw_id": 11, "follow": 0}]}, "origin": computed}
    origin_reads = []

    def get_response(url, *, timeout):
        assert url == base_url + "/api/v1/origin"
        origin_reads.append(url)
        if origin_path.is_file():
            # Model the legacy file-backed origin GET's on-disk upgrade.
            put_json(origin_path, {**computed, "version": 2})
        return origin_response(("files",))

    def put_origin(payload):
        state["origin"] = {**payload, "version": 2}
        put_json(origin_path, state["origin"])
        return state["origin"]

    real_client = validator.ApiClient(base_url)
    api = SimpleNamespace(
        get_origin_for_file_restore=real_client.get_origin_for_file_restore,
        get_gcs_config=dict,
        get_fleet_config=lambda: state["fleet"],
        put_fleet_config=lambda payload, *, commit: state.update(fleet=payload),
        get_swarm_config=lambda: state["swarm"],
        get_swarm_status=lambda: {"unavailable_hw_ids": []},
        put_swarm_config=lambda payload, *, commit: state.update(swarm=payload),
        patch_swarm_assignment=lambda hw_id, payload: state["swarm"]["assignments"][0].update(payload),
        get_telemetry=lambda: {"11": {"telemetry_available": True, "global_position_valid": True,
                                      "position_source": "global_position_int", "global_position_age_ms": 0,
                                      "position_lat": 1, "position_long": 2, "position_alt": 3}},
        compute_origin=lambda payload: {"status": "success", "origin": computed},
        put_origin=put_origin,
        get_origin_bootstrap=lambda: state["origin"],
        get_global_origin=lambda: {"latitude": state["origin"]["lat"], "has_origin": True},
        get_origin_deviations=lambda: {"deviations": {"11": {}}},
    )
    report = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["validator", "--repo-root", str(tmp_path), "--json-output", str(report),
                                     "--drone-ids", "11", "--base-url", base_url])
    monkeypatch.setattr(validator, "ApiClient", lambda url: api)
    monkeypatch.setattr(validator, "wait_api_ready", lambda client: {"ok": True})
    monkeypatch.setattr(validator, "fetch_and_require_sitl_runtime", lambda url: {"mode": "sitl"})
    monkeypatch.setattr(validator.urllib.request, "urlopen", get_response)
    if fail_restore:
        monkeypatch.setattr(validator, "restore_origin_file_snapshot", lambda snapshot: {"status": "restored_file"})

    assert validator.main() == int(fail_restore)
    assert origin_reads == [base_url + "/api/v1/origin"]
    outcome = json.loads(report.read_text(encoding="utf-8"))
    assert "origin_roundtrip" in outcome
    if fail_restore:
        assert outcome["result"] == "FAIL"
        assert "Restored origin file differs" in outcome["cleanup"]["errors"][0]
    else:
        assert outcome["result"] == "PASS"
        assert outcome["cleanup"]["steps"][-1]["origin_file_restore"]["status"] == (
            "removed_override" if original is None else "restored_file"
        )
        if original is None:
            assert not origin_path.exists()
        else:
            assert origin_path.read_bytes() == original
