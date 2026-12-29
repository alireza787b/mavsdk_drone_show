import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from src.project_data.companion_commands import prepare_command_storage
from src.project_data.paths import ProjectPaths


REPO_ROOT = Path(__file__).resolve().parents[1]


def run_bash(script):
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-c", script],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )


def write_executable(path, script):
    path.write_text("#!/bin/bash\n" + script)
    path.chmod(0o755)


@pytest.fixture
def installed_unit(tmp_path, monkeypatch):
    code = tmp_path / "mds checkout"
    service_dir = tmp_path / "systemd"
    bin_dir = tmp_path / "bin"
    for directory in (code / "tools", service_dir, bin_dir):
        directory.mkdir(parents=True)
    (code / "tools/coordinator.service").touch()
    unit = service_dir / "coordinator.service"
    unit.write_text(f'[Service]\nExecStart="{code}/venv/bin/python" "{code}/tools/run_companion.py"\n')

    calls = tmp_path / "manager.log"
    calls.touch()
    write_executable(bin_dir / "systemctl", r'''
printf '%s\n' "$*" >> "$MDS_TEST_MANAGER_LOG"
case "$1" in
    is-active) [[ "$MDS_TEST_SERVICE_ACTIVE" == true ]] ;;
    show) printf '4242\n' ;;
    daemon-reload) exit 0 ;;
    *) exit 1 ;;
esac
''')
    write_executable(bin_dir / "kill", r'''
printf 'kill %s\n' "$*" >> "$MDS_TEST_MANAGER_LOG"
''')
    write_executable(bin_dir / "sudo", 'exec "$@"\n')
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("MDS_USER", "companion")
    monkeypatch.setenv("MDS_HOME", str(tmp_path / "mds home"))
    monkeypatch.setenv("MDS_INSTALL_DIR", str(code))
    monkeypatch.setenv("MDS_SYSTEMD_DIR", str(service_dir))
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(tmp_path / "custom settings.env"))
    monkeypatch.setenv("MDS_COORDINATOR_SERVICE_NAME", unit.name)
    monkeypatch.setenv("MDS_SYSTEMCTL_CMD", str(bin_dir / "systemctl"))
    monkeypatch.setenv("MDS_KILL_CMD", str(bin_dir / "kill"))
    monkeypatch.setenv("MDS_TEST_MANAGER_LOG", str(calls))
    monkeypatch.setenv("MDS_TEST_SERVICE_ACTIVE", "true")
    return unit


def test_install_service_preserves_existing_unit_when_render_fails(installed_unit):
    previous_unit = installed_unit.read_bytes()
    result = run_bash(r'''
        set -e
        source tools/mds_init_lib/services.sh
        is_dry_run() { return 1; }
        log_step() { :; }
        log_success() { :; }
        log_warn() { echo "$*" >&2; }
        backup_file() { :; }
        chown() { :; }
        render_service_template() {
            printf 'partial render\n' > "$2"
            return 65
        }
        if install_service coordinator.service tools/coordinator.service; then
            exit 0
        else
            exit 1
        fi
    ''')
    assert installed_unit.read_bytes() == previous_unit
    assert result.returncode == 1, (result.stdout, result.stderr)


@pytest.mark.parametrize(("active", "deferred"), [
    ("true", "stopped_maintenance_required"),
    ("false", "inactive_left_stopped"),
], ids=["active", "inactive"])
def test_repo_sync_defers_converted_coordinator(installed_unit, tmp_path, monkeypatch, active, deferred):
    monkeypatch.setenv("MDS_TEST_SERVICE_ACTIVE", active)
    result = run_bash(r'''
        REPO_DIR="$MDS_INSTALL_DIR"
        RUNTIME_RESTART_DELAY_SECONDS=0
        MDS_COORDINATOR_RESTART_FALLBACK_ENABLED=true
        source tools/update_repo_ssh.sh
        LOG_FILE="$MDS_TEST_MANAGER_LOG.sync"
        logger() { :; }
        is_effective_root() { return 0; }
        mark_coordinator_restart_needed "runtime files changed"
        apply_post_sync_service_actions
        wait
        printf '%s\n' "$COORDINATOR_RESTART_SCHEDULED" "${DEFERRED_UNIT_ACTIONS[@]}"
    ''')
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "manager.log").read_text().splitlines()
    assert [call for call in calls if call.startswith(("restart ", "kill ")) or "MainPID" in call] == []
    assert result.stdout.splitlines() == ["false", f"coordinator.service:{deferred}"]


def test_git_sync_renders_managed_units_from_prepared_binding(installed_unit, tmp_path):
    code = tmp_path / "mds checkout"
    bin_dir = tmp_path / "bin"
    write_executable(bin_dir / "sudo", '[[ "$1" != -n ]] || shift\nexec "$@"\n')
    for relative in ("tools", "tools/git_sync_mds", "src/project_data", "venv/bin"):
        (code / relative).mkdir(parents=True, exist_ok=True)
    for relative in (
        "tools/coordinator.service", "tools/git_sync_mds/git_sync_mds.service",
        "tools/render_companion_service.py", "src/project_data/coordinator_service.py",
    ):
        target = code / relative
        target.unlink(missing_ok=True)
        target.symlink_to(REPO_ROOT / relative)
    write_executable(code / "venv/bin/python", f'exec {shlex.quote(sys.executable)} "$@"\n')
    write_executable(bin_dir / "systemd-analyze", '[[ "$1" == verify ]]\n')

    identity = {"node_uuid": str(uuid4()), "hw_id": 4, "runtime_mode": "real"}
    manifest = tmp_path / "identity.json"
    manifest.write_text(json.dumps(identity))
    paths = ProjectPaths(tmp_path / "instance-data", "real")
    (tmp_path / "custom settings.env").write_text(
        f'MDS_MODE=real\nMDS_DATA_ROOT="{paths.root}"\nMDS_NODE_IDENTITY_FILE="{manifest}"\n'
    )
    prepare_command_storage(paths, identity=identity, code_root=code, fresh=True, stopped=True, environ={})
    git_unit = installed_unit.with_name("git_sync_mds.service")
    git_unit.write_text(f'[Service]\nExecStart="{code}/tools/update_repo_ssh.sh" --station-approved\n')

    result = run_bash(r'''
        REPO_DIR="$MDS_INSTALL_DIR"
        source tools/update_repo_ssh.sh
        log_info() { :; }
        log_warn() { :; }
        logger() { :; }
        unit_metadata_matches() { [[ -f "$1" && $(stat -c %a "$1") == 644 ]]; }
        check_service_updates
        printf '%s\n' "${UPDATED_SYSTEMD_UNITS[@]}"
    ''')

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.splitlines() == ["coordinator.service", "git_sync_mds.service"], result.stderr
    assert f"ExecStart={code}/venv/bin/python {code}/tools/run_companion.py\n" in installed_unit.read_text()
    assert f"ExecStart={code}/tools/update_repo_ssh.sh --station-approved\n" in git_unit.read_text()


def test_installer_leaves_active_converted_coordinator_serving(installed_unit, tmp_path):
    result = run_bash(r'''
        set -e
        source tools/mds_init_lib/services.sh
        is_dry_run() { return 1; }
        service_is_active() { systemctl is-active --quiet "$1"; }
        log_debug() { :; }
        log_warn() { echo "$*" >&2; }
        restart_service_if_needed coordinator.service
    ''')
    assert (tmp_path / "manager.log").read_text().splitlines() == ["is-active --quiet coordinator.service"]
    assert result.returncode == 0, result.stderr
    assert "stopped maintenance" in (result.stdout + result.stderr).lower()


def test_software_sync_preserves_both_installed_native_profiles(installed_unit):
    result = run_bash(r'''
        source tools/update_repo_ssh.sh
        MDS_CONNECTIVITY_BACKEND=smart-wifi-manager
        MDS_MAVLINK_MANAGEMENT_MODE=fleet-merge
        log_info() { :; }
        log_debug() { :; }
        log_warn() { :; }
        run_privileged() { exit 91; }
        check_connectivity_updates
        check_mavlink_runtime_updates
        printf '%s\n' "$CONNECTIVITY_RECONCILE_STATUS" "$MAVLINK_RUNTIME_RECONCILE_STATUS"
    ''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["not_required", "not_required"]


def test_update_service_restarts_converted_unit_through_canonical_owner(installed_unit, tmp_path, monkeypatch):
    code = tmp_path / "mds checkout"
    rendered = installed_unit.read_text() + "Restart=always\n"
    (code / "rendered.service").write_text(rendered)
    (code / "src/project_data").mkdir(parents=True)
    (code / "src/project_data/coordinator_service.py").touch()
    (code / "tools/render_companion_service.py").touch()
    (code / "venv/bin").mkdir(parents=True)
    restart_log = tmp_path / "restart.log"
    restart_log.touch()
    monkeypatch.setenv("MDS_TEST_RESTART_LOG", str(restart_log))
    write_executable(code / "venv/bin/python", r'''
set -eu
if [[ "$1" == -m && "$2" == src.project_data.coordinator_service && "$3" == render ]]; then
    shift 2
else
    [[ "$1" == "$MDS_INSTALL_DIR/tools/render_companion_service.py" ]]
    shift
fi
case "$1" in
    render)
        while [[ "$1" != --output ]]; do shift; done
        cp "$MDS_INSTALL_DIR/rendered.service" "$2"
        ;;
    restart) printf '%s\n' "$@" >> "$MDS_TEST_RESTART_LOG" ;;
    *) exit 2 ;;
esac
''')
    result = run_bash('bash tools/update_service.sh')
    assert installed_unit.read_text() == rendered
    assert (tmp_path / "manager.log").read_text().splitlines() == ["daemon-reload"]
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert restart_log.read_text().splitlines() == [
        "restart", "--unit", "coordinator.service", "--user", "companion",
        "--home", str(tmp_path / "mds home"), "--code", str(code),
        "--environment-file", str(tmp_path / "custom settings.env"),
    ]
