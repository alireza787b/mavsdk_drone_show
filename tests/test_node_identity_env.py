"""Real-mode identity rendering must use the file-only credential contract."""

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest


TOOLS = Path(__file__).resolve().parents[1] / "tools"
IDENTITY_LIB = TOOLS / "mds_init_lib/identity.sh"


@pytest.mark.parametrize("configured", [False, True])
def test_local_env_renders_under_strict_shell_without_inline_token(tmp_path, configured):
    token = tmp_path / "machine-token"
    token.write_text("test-only-credential\n")
    token.chmod(0o600)
    output = tmp_path / "local.env"
    result = subprocess.run(
        ["bash", "-c", f"""
set -euo pipefail
unset gcs_api_token
source '{IDENTITY_LIB}'
log_step() {{ :; }}
log_success() {{ :; }}
log_warn() {{ :; }}
is_dry_run() {{ return 1; }}
MDS_VERSION=test
MDS_CONFIG_DIR='{tmp_path}'
MDS_LOCAL_ENV='{output}'
GCS_API_TOKEN_FILE='{"" if not configured else token}'
setup_local_env 9 192.0.2.10 https://github.com/example/aircraft.git main http://192.0.2.10:5030
"""],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    rendered = output.read_text()
    assert "MDS_HW_ID=9\n" in rendered
    if configured:
        assert f"MDS_GCS_API_TOKEN_FILE={token}\n" in rendered
    else:
        assert "MDS_GCS_API_TOKEN_FILE=" not in rendered
    assert "test-only-credential" not in rendered + result.stdout + result.stderr
    assert token.read_text() == "test-only-credential\n"
    assert token.stat().st_mode & 0o777 == 0o600


def test_local_env_replay_preserves_station_and_unrelated_assignments(tmp_path):
    output = tmp_path / "local.env"
    preserved = (
        "# Local serial and logging preferences\n"
        "MDS_MAVLINK_MANAGEMENT_MODE=observe\n"
        "MDS_ROLE_HINT='field spare'\n"
        "MDS_LOG_LEVEL=DEBUG\n"
        "MDS_GCS_API_BASE_URL='https://station.example/api'\n"
        "MDS_GCS_API_PORT=5443\n"
        "MDS_GCS_API_TOKEN_FILE='/secrets/station token'\n"
    )
    output.write_text(preserved + "MDS_GCS_IP=192.0.2.10\n")
    output.chmod(0o640)
    before = output.stat()
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{IDENTITY_LIB}'
unset MDS_GCS_API_BASE_URL MDS_GCS_API_PORT MDS_GCS_API_TOKEN_FILE GCS_API_TOKEN_FILE
log_step() {{ :; }}
log_success() {{ :; }}
is_dry_run() {{ return 1; }}
MDS_LOCAL_ENV='{output}'
MDS_GCS_IP=192.0.2.20
setup_local_env 9 2001:db8::10 https://github.com/example/aircraft.git main
setup_local_env 9 2001:db8::10 https://github.com/example/aircraft.git main
"""], capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
    rendered = output.read_text()
    assert rendered.startswith(preserved)
    assert rendered.count("MDS_GCS_IP=2001:db8::10\n") == 1
    assert output.stat().st_mode == before.st_mode
    assert (output.stat().st_uid, output.stat().st_gid) == (before.st_uid, before.st_gid)


def test_local_env_update_failure_leaves_existing_file_intact(tmp_path):
    output = tmp_path / "local.env"
    output.write_text("MDS_GCS_API_PORT=5030\nMDS_LOG_LEVEL=DEBUG\n")
    output.chmod(0o600)
    before = output.stat()
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{IDENTITY_LIB}'
is_dry_run() {{ return 1; }}
mv() {{ return 1; }}
MDS_LOCAL_ENV='{output}'
MDS_GCS_API_PORT=5443
refresh_bootstrap_gcs_env
"""], capture_output=True, text=True, check=False)

    assert result.returncode == 1, result.stderr
    assert output.read_text() == "MDS_GCS_API_PORT=5030\nMDS_LOG_LEVEL=DEBUG\n"
    assert output.stat().st_ino == before.st_ino
    assert list(tmp_path.iterdir()) == [output]


def prepare_init_script(tmp_path, lib_overrides=None):
    # These cases exercise identity persistence and overall failure propagation,
    # not host provisioning. Resume now rechecks prereqs and verification even
    # when their saved checkpoints are completed. Model those unrelated host
    # phases explicitly instead of depending on their old skip behavior. Caller
    # overrides retain the real verification runner for component-failure cases.
    lib_overrides = {
        "prereqs.sh": "run_prereqs_phase() { :; }",
        "verify.sh": "run_verify_phase() { :; }",
        **(lib_overrides or {}),
    }
    # The installer prepares host time before running phases; never touch the
    # machine's time service from this copied installer fixture.
    (tmp_path / "sync_time_linux.sh").write_text("#!/bin/bash\nexit 0\n")
    init_script = tmp_path / "mds_node_init.sh"
    init_script.write_text((TOOLS / init_script.name).read_text())
    libs = tmp_path / "mds_init_lib"
    libs.mkdir()
    (libs / "companion_install_guard.py").symlink_to(IDENTITY_LIB.parent / "companion_install_guard.py")
    for lib in IDENTITY_LIB.parent.glob("*.sh"):
        if lib.name in lib_overrides:
            (libs / lib.name).write_text(f"source {shlex.quote(str(lib))}\n{lib_overrides[lib.name]}")
        elif lib.name not in {"common.sh", "identity.sh"}:
            (libs / lib.name).symlink_to(lib)
    (libs / "common.sh").write_text(
        (IDENTITY_LIB.parent / "common.sh").read_text()
        .replace('readonly MDS_STATE_DIR="/var/lib/mds"', f'readonly MDS_STATE_DIR={shlex.quote(str(tmp_path))}')
        .replace('readonly MDS_CONFIG_DIR="/etc/mds"', f'readonly MDS_CONFIG_DIR={shlex.quote(str(tmp_path))}')
        .replace('readonly MDS_LOG_DIR="/var/log/mds"', f'readonly MDS_LOG_DIR={shlex.quote(str(tmp_path))}')
        + "\ncheck_root() { return 0; }\nset_led_state() { :; }\n"
    )
    if "identity.sh" not in lib_overrides:
        (libs / "identity.sh").write_text(f"""
    source {shlex.quote(str(IDENTITY_LIB))}
    record_hostname() {{ return 99; }}
    write_node_identity_manifest() {{ :; }}
    write_bootstrap_report() {{ :; }}
    """)
    return init_script


@pytest.mark.parametrize("dry_run", [False, True])
def test_init_resume_saves_station_settings_after_completed_identity(tmp_path, dry_run):
    init_script = prepare_init_script(tmp_path)
    phase_block = init_script.read_text().split('declare -a PHASES=(', 1)[1].split(')', 1)[0]
    phases = shlex.split(phase_block)
    state = {"phases": {phase: {"status": "completed"} for phase in phases}, "values": {"hw_id": 9}}
    (tmp_path / "init_state.json").write_text(json.dumps(state))
    local_env = tmp_path / "local.env"
    local_env.write_text("MDS_HW_ID=9\nMDS_MODE=real\nMDS_LOG_LEVEL=DEBUG\n")
    selected_token = tmp_path / "chosen token"
    selected_token.write_text("a-test-bearer-token\n")
    env = os.environ.copy()
    env.update(
        MDS_REPO_ROOT=str(TOOLS.parent),
        MDS_GCS_API_PORT="5443",
        MDS_GCS_API_BASE_URL="https://ignored.example/api",
    )
    args = [
        "bash", str(init_script), "--resume", "--gcs-ip", "2001:db8::10",
        "--gcs-api-url", "https://station.example/api/v1/", "--gcs-api-token-file", str(selected_token),
    ]
    if dry_run:
        args.append("--dry-run")

    result = subprocess.run(args, env=env, capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
    assert "Skipping identity (already completed)" in (tmp_path / "mds_init.log").read_text()
    rendered = local_env.read_text()
    assert rendered.startswith("MDS_HW_ID=9\nMDS_MODE=real\nMDS_LOG_LEVEL=DEBUG\n")
    if dry_run:
        assert "MDS_GCS_" not in rendered
    else:
        assert "MDS_GCS_IP=2001:db8::10\n" in rendered
        assert "MDS_GCS_API_PORT=5443\n" in rendered
        assert "MDS_GCS_API_BASE_URL=https://station.example/api/v1/\n" in rendered
        assert f"MDS_GCS_API_TOKEN_FILE='{selected_token}'\n" in rendered
    assert "a-test-bearer-token" not in rendered + result.stdout + result.stderr


@pytest.mark.parametrize("skip", [False, True])
def test_init_force_applies_explicit_mavlink_selection_before_identity(tmp_path, skip):
    init_script = prepare_init_script(tmp_path, {
        "prereqs.sh": "run_prereqs_phase() { :; }",
        "mavlink_setup.sh": """
display_mavlink_status() { :; }
check_mavlink_router_installed() { return 0; }
check_mavlink_router_running() { return 0; }
clone_mavlink_anywhere() {
    printf '%s\n' "$MAVLINK_ANYWHERE_REPO_URL" "$MAVLINK_ANYWHERE_REF" "$MAVLINK_ANYWHERE_DIR" > "$MDS_CONFIG_DIR/selected-mavlink"
}
run_mavlink_configure_headless() { :; }
ensure_mavlink_dashboard_managed() { :; }
""",
        "repo.sh": "run_repository_phase() { :; }",
        "firewall.sh": "run_firewall_phase() { :; }",
        "python_env.sh": "run_python_env_phase() { :; }",
        "mavsdk.sh": "run_mavsdk_phase() { :; }",
        "services.sh": "run_services_phase() { :; }",
        "network.sh": "run_ntp_phase() { :; }; run_netbird_phase() { :; }; run_static_ip_phase() { :; }",
        "connectivity.sh": "run_connectivity_phase() { :; }",
        "verify.sh": "run_verify_phase() { :; }",
        "announce.sh": "run_candidate_announce_phase() { :; }",
    })
    identity = tmp_path / "mds_init_lib" / "identity.sh"
    with identity.open("a") as handle:
        handle.write("\nrecord_hostname() { :; }\n")
    (tmp_path / "init_state.json").write_text('{"phases":{"mavlink_setup":{"status":"completed"}}}')
    local_env = tmp_path / "local.env"
    original_mode = "fleet-merge" if skip else "local"
    local_env.write_text(
        f"MDS_HW_ID=9\nMDS_MODE=real\nMDS_MAVLINK_MANAGEMENT_MODE={original_mode}\nMDS_LOG_LEVEL=DEBUG\n"
    )
    repo = "https://example.org/mavlink-anywhere.git"
    install_dir = tmp_path / "mavlink"

    args = [
        "bash", str(init_script), "--force", "-y", "--mavlink-input", "udp",
        "--repo-url", "https://example.org/mds.git", "--branch", "main",
    ]
    if skip:
        args.append("--mavlink-skip")
    else:
        args.extend(["--mavlink-repo-url", repo, "--mavlink-ref", "v9.2", "--mavlink-install-dir", str(install_dir)])
    result = subprocess.run(
        args, env=os.environ | {"MDS_REPO_ROOT": str(TOOLS.parent)}, capture_output=True, text=True, check=False,
    )

    assert result.returncode == 0, result.stderr + result.stdout
    selection = tmp_path / "selected-mavlink"
    rendered = local_env.read_text()
    if skip:
        assert not selection.exists()
        assert "MDS_MAVLINK_MANAGEMENT_MODE=local\n" in rendered
    else:
        assert selection.read_text().splitlines() == [repo, "v9.2", str(install_dir)]
        assert "MDS_MAVLINK_MANAGEMENT_MODE=fleet-merge\n" in rendered
        assert f"MDS_MAVLINK_ANYWHERE_REPO_URL={repo}\n" in rendered
        assert "MDS_MAVLINK_ANYWHERE_REF=v9.2\n" in rendered
        assert f"MDS_MAVLINK_ANYWHERE_INSTALL_DIR={install_dir}\n" in rendered
    assert "MDS_LOG_LEVEL=DEBUG\n" in rendered


def test_setup_local_env_applies_explicit_mavlink_ref_without_resetting_other_saved_settings(tmp_path):
    output = tmp_path / "local.env"
    output.write_text(
        "MDS_MAVLINK_MANAGEMENT_MODE=fleet-merge\n"
        "MDS_MAVLINK_ANYWHERE_DASHBOARD_LISTEN=127.0.0.1:8777\n"
        "MDS_MAVLINK_ANYWHERE_REF=v9.1\n"
    )
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{IDENTITY_LIB}'
log_step() {{ :; }}
log_success() {{ :; }}
is_dry_run() {{ return 1; }}
MDS_LOCAL_ENV='{output}'
MAVLINK_MANAGEMENT_SELECTION_EXPLICIT=false
MAVLINK_ANYWHERE_REF_EXPLICIT=true
MAVLINK_ANYWHERE_REF=v9.2
setup_local_env 9 '' https://example.org/mds.git main
"""], capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
    rendered = output.read_text()
    assert "MDS_MAVLINK_MANAGEMENT_MODE=fleet-merge\n" in rendered
    assert "MDS_MAVLINK_ANYWHERE_DASHBOARD_LISTEN=127.0.0.1:8777\n" in rendered
    assert "MDS_MAVLINK_ANYWHERE_REF=v9.2\n" in rendered


@pytest.mark.parametrize("resumed_request", [False, True])
def test_init_resume_applies_requested_name_without_replacing_identity(tmp_path, resumed_request):
    init_script = prepare_init_script(tmp_path, {"identity.sh": f"""
hostname() {{ cat '{tmp_path / "os-name"}'; }}
hostnamectl() {{ printf '%s\\n' "${{!#}}" > '{tmp_path / "os-name"}'; }}
write_node_identity_manifest() {{ :; }}
write_bootstrap_report() {{ :; }}
"""})
    phases = shlex.split(init_script.read_text().split('declare -a PHASES=(', 1)[1].split(')', 1)[0])
    state = {"phases": {phase: {"status": "completed"} for phase in phases}, "values": {
        "hw_id": 9, "node_uuid": "stable-node", "pending_hostname": "recovered-board" if resumed_request else "",
    }}
    (tmp_path / "init_state.json").write_text(json.dumps(state))
    (tmp_path / "os-name").write_text("old-board\n")
    local_env = tmp_path / "local.env"
    local_env.write_text("MDS_HW_ID=9\nMDS_MODE=real\nMDS_ROLE_HINT=spare\nMDS_LOG_LEVEL=DEBUG\n")
    identity = tmp_path / "node_identity.json"
    identity.write_text('{"node_uuid":"stable-node","hw_id":9}')
    args = ["bash", str(init_script), "--resume", "-y"]
    if not resumed_request:
        args += ["--hostname", "recovered-board"]
    result = subprocess.run(args, env=os.environ | {"MDS_REPO_ROOT": str(TOOLS.parent)},
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr + result.stdout
    assert (tmp_path / "os-name").read_text().strip() == "recovered-board"
    saved = json.loads((tmp_path / "init_state.json").read_text())
    assert saved["values"]["node_uuid"] == "stable-node"
    assert saved["values"]["pending_hostname"] == ""
    assert saved["values"]["hostname"] == "recovered-board"
    assert identity.read_text() == '{"node_uuid":"stable-node","hw_id":9}'
    assert "MDS_HW_ID=9\n" in local_env.read_text()
    assert "MDS_ROLE_HINT=spare\n" in local_env.read_text()
    rerun = subprocess.run(["bash", str(init_script), "--resume", "-y"],
                           env=os.environ | {"MDS_REPO_ROOT": str(TOOLS.parent)},
                           capture_output=True, text=True, check=False)
    assert rerun.returncode == 0, rerun.stderr + rerun.stdout
    assert "Skipping identity (already completed)" in (tmp_path / "mds_init.log").read_text()
    assert "interrupted or failed" not in result.stdout + rerun.stdout


@pytest.mark.parametrize("failure", ["hostname", "station_refresh"])
def test_failed_recovery_invalidates_previous_overall_completion(tmp_path, failure):
    init_script = prepare_init_script(tmp_path, {"identity.sh": f"""
hostname() {{ printf 'old-board\\n'; }}
hostnamectl() {{ return 1; }}
write_node_identity_manifest() {{ :; }}
write_bootstrap_report() {{ :; }}
{'refresh_bootstrap_gcs_env() { return 1; }' if failure == 'station_refresh' else ''}
"""})
    phases = shlex.split(init_script.read_text().split('declare -a PHASES=(', 1)[1].split(')', 1)[0])
    state = {"phases": {phase: {"status": "completed"} for phase in [*phases, "completed"]},
             "values": {"hw_id": 9, "node_uuid": "stable-node"}}
    (tmp_path / "init_state.json").write_text(json.dumps(state))
    (tmp_path / "local.env").write_text("MDS_HW_ID=9\nMDS_MODE=real\n")
    result = subprocess.run(["bash", str(init_script), "--resume", "-y", "--hostname", "recovered-board"],
                            env=os.environ | {"MDS_REPO_ROOT": str(TOOLS.parent)},
                            capture_output=True, text=True, check=False)
    assert result.returncode == 1, result.stderr + result.stdout
    saved = json.loads((tmp_path / "init_state.json").read_text())
    assert saved["phases"]["completed"]["status"] != "completed"
    assert saved["values"]["node_uuid"] == "stable-node"
    assert "completed successfully!" not in result.stdout
    if failure == "hostname":
        assert saved["phases"]["identity"]["status"] == "failed"
        assert saved["phases"]["completed"]["status"] == "failed"


def test_recovery_preview_cannot_certify_a_previously_failed_installation(tmp_path):
    init_script = prepare_init_script(tmp_path, {"identity.sh": """
hostname() { printf 'old-board\\n'; }
hostnamectl() { return 99; }
write_node_identity_manifest() { :; }
write_bootstrap_report() { :; }
"""})
    phases = shlex.split(init_script.read_text().split('declare -a PHASES=(', 1)[1].split(')', 1)[0])
    state = {"phases": {phase: {"status": "completed"} for phase in phases}, "values": {"hw_id": 9}}
    state["phases"]["identity"]["status"] = "failed"
    state["phases"]["completed"] = {"status": "failed"}
    (tmp_path / "init_state.json").write_text(json.dumps(state))
    (tmp_path / "local.env").write_text("MDS_HW_ID=9\nMDS_MODE=real\n")
    result = subprocess.run(["bash", str(init_script), "--resume", "-y", "--dry-run", "--hostname", "recovered-board"],
                            env=os.environ | {"MDS_REPO_ROOT": str(TOOLS.parent)},
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr + result.stdout
    saved = json.loads((tmp_path / "init_state.json").read_text())
    assert saved["phases"] == state["phases"]


@pytest.mark.parametrize("repository_status,expected", [("FAIL", 1), ("WARN", 0), ("SKIP", 0)])
def test_native_component_failure_reaches_installer_completion(tmp_path, repository_status, expected):
    # Keep the real repository check for a missing installation; isolate host services.
    checks = "hw_id runtime_mode connectivity_backend python_env mavsdk local_env firewall service_status ntp mavlink_router serial_config netbird network smart_wifi_manager".split()
    overrides = "\n".join(f"verify_{name}() {{ :; }}" for name in checks)
    if repository_status != "FAIL":
        overrides += f'\nverify_repository() {{ verify_set_result repository "{repository_status}:Not required by fixture"; }}'
    init_script = prepare_init_script(tmp_path, {"verify.sh": overrides})
    phases = shlex.split(init_script.read_text().split('declare -a PHASES=(', 1)[1].split(')', 1)[0])
    state = {"phases": {phase: {"status": "completed"} for phase in [*phases, "completed"]},
             "values": {"hw_id": 9}}
    state["phases"]["verify"]["status"] = "failed"
    (tmp_path / "init_state.json").write_text(json.dumps(state))
    (tmp_path / "local.env").write_text("MDS_HW_ID=9\nMDS_MODE=real\n")
    result = subprocess.run(["bash", str(init_script), "--resume", "-y"],
                            env=os.environ | {"MDS_REPO_ROOT": str(TOOLS.parent),
                                              "MDS_INSTALL_DIR": str(tmp_path / "missing-install")},
                            capture_output=True, text=True, check=False)
    assert result.returncode == expected, result.stderr + result.stdout
    saved = json.loads((tmp_path / "init_state.json").read_text())
    assert saved["phases"]["completed"]["status"] == ("failed" if expected else "completed")
    assert saved["phases"]["verify"]["status"] == ("failed" if expected else "completed")
    if expected:
        assert "SOME CHECKS FAILED" in result.stdout
        assert "MDS initialization completed successfully!" not in result.stdout
