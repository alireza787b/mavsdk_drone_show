import json
import os
from pathlib import Path
import pwd
import shlex
import shutil
import subprocess
import sys
from uuid import uuid4

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
ABSENT_UNIT = "LoadState=not-found\nActiveState=inactive\nJob="


@pytest.fixture
def installation(tmp_path, monkeypatch):
    user = pwd.getpwuid(os.geteuid()).pw_name
    code = tmp_path / "software"
    home = tmp_path / "companion home"
    data = tmp_path / "custom companion data"
    systemd = tmp_path / "systemd"
    log = tmp_path / "calls"
    for path in (code / "tools", code / "venv/bin", home, systemd):
        path.mkdir(parents=True)
    for directory in ("src", "mds_logging", "deployment", "config"):
        (code / directory).symlink_to(REPO_ROOT / directory, target_is_directory=True)
    for filename in ("mds_companion_data.py", "render_companion_service.py", "coordinator.service"):
        shutil.copyfile(REPO_ROOT / "tools" / filename, code / "tools" / filename)
    for directory, unit in (("led_indicator", "led_indicator.service"), ("git_sync_mds", "git_sync_mds.service")):
        (code / "tools" / directory).mkdir()
        shutil.copyfile(REPO_ROOT / "tools" / directory / unit, code / "tools" / directory / unit)

    identity = {"node_uuid": str(uuid4()), "hw_id": 41, "runtime_mode": "real"}
    identity_file = tmp_path / "identity.json"
    identity_file.write_text(json.dumps(identity))
    local_env = tmp_path / "local service.env"
    local_env.write_text(f"MDS_MODE=real\nMDS_HW_ID=41\nMDS_NODE_IDENTITY_FILE='{identity_file}'\n"
                         f"MDS_DATA_ROOT='{data}'\n")
    log.touch()
    python = code / "venv/bin/python"
    python.write_text(f"""#!/bin/bash
set -eu
# The fixture owns its temporary settings directory. Exercise the real writer
# with that account while the production CLI retains its root-only check.
if [[ "$1" == -m && "$2" == src.settings.node_env_install ]]; then
    [[ "$3" == --path && "$4" == "$MDS_LOCAL_ENV_FILE" && "$5" == --home && "$6" == "$MDS_HOME" ]]
    [[ "$7" == --user && "$8" == "$MDS_USER" ]]
    exec {shlex.quote(sys.executable)} -c 'import os, sys
from src.settings.node_env_install import prepare_node_env
prepare_node_env(sys.argv[1], sys.argv[2], uid=os.geteuid(), gid=os.getegid())' "$4" "$6"
fi
case "${{1##*/}}" in
    mds_companion_data.py)
        printf 'prepare:%s:%s:%s:%s:%s:%s\\n' "$(id -un)" "$HOME" "$MDS_LOCAL_ENV_FILE" \
            "$(pwd)" "$2" "$3" >> {shlex.quote(str(log))}
        [[ -z "${{MDS_DATA_ROOT:-}}${{MDS_MODE:-}}${{MDS_HW_ID:-}}${{MDS_NODE_IDENTITY_FILE:-}}${{XDG_DATA_HOME:-}}" ]]
        [[ -z "${{MDS_SWARM_RUNTIME_ASSIGNMENT_PATH:-}}" ]]
        ;;
    render_companion_service.py)
        if [[ "${{MDS_TEST_RENDER:-}}" == fail ]]; then exit 29; fi
        if [[ "${{MDS_TEST_RENDER:-}}" == legacy ]]; then
            cp "$3" "$5"
            exit 0
        fi
        ;;
esac
exec {shlex.quote(sys.executable)} "$@"
""")
    python.chmod(0o755)
    monkeypatch.setenv("MDS_USER", user)
    monkeypatch.setenv("MDS_HOME", str(home))
    monkeypatch.setenv("MDS_INSTALL_DIR", str(code))
    monkeypatch.setenv("MDS_SYSTEMD_DIR", str(systemd))
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(local_env))
    monkeypatch.setenv("MDS_MODE", "sitl")
    monkeypatch.setenv("MDS_HW_ID", "99")
    monkeypatch.setenv("MDS_DATA_ROOT", str(tmp_path / "unrelated data"))
    monkeypatch.setenv("MDS_NODE_IDENTITY_FILE", str(tmp_path / "unrelated identity"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "unrelated xdg"))
    monkeypatch.setenv("MDS_SWARM_RUNTIME_ASSIGNMENT_PATH", str(tmp_path / "unrelated assignment"))
    monkeypatch.setenv("MDS_TEST_LOG", str(log))
    monkeypatch.setenv("MDS_TEST_UNIT_STATE", ABSENT_UNIT)
    monkeypatch.delenv("MDS_TEST_RENDER", raising=False)
    return identity, data, systemd / "coordinator.service", local_env, log


def run_services():
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-c", r'''
set -euo pipefail
source tools/mds_init_lib/common.sh
source tools/mds_init_lib/services.sh
print_phase_header() { :; }
print_section() { :; }
set_led_state() { :; }
log_step() { :; }
log_info() { :; }
log_warn() { echo "$*" >&2; }
log_error() { echo "$*" >&2; }
log_success() { echo "$*"; }
log_debug() { :; }
is_dry_run() { return 1; }
configure_sudoers() { :; }
configure_polkit() { :; }
configure_gpio_access() { :; }
chown() { :; }
mv() {
    if [[ "${MDS_TEST_RENDER:-}" == install-fail && "${@: -1}" == "$MDS_SYSTEMD_DIR/coordinator.service" ]]; then
        return 1
    fi
    command mv "$@"
    printf 'publish:%s\n' "$(basename "${@: -1}")" >> "$MDS_TEST_LOG"
}
runuser() {
    [[ "$1" == -u && "$2" == "$MDS_USER" && "$3" == -- ]] || return 1
    printf 'runuser:%s\n' "$2" >> "$MDS_TEST_LOG"
    shift 3
    "$@"
}
systemctl() {
    printf 'systemctl:%s\n' "$*" >> "$MDS_TEST_LOG"
    if [[ "$*" == "${MDS_TEST_MANAGER_FAILURE:-}" ]]; then return 1; fi
    case " $* " in
        *" show "*)
            [[ "$MDS_TEST_UNIT_STATE" != unavailable ]] || return 1
            printf '%s\n' "$MDS_TEST_UNIT_STATE"
            ;;
        *" is-active "*) [[ "$MDS_TEST_UNIT_STATE" == *$'\nActiveState=active\n'* ]] ;;
        *) return 0 ;;
    esac
}
result=0
run_services_phase || result=$?
exit "$result"
'''],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_fresh_service_phase_prepares_real_config_before_installing_and_enabling(installation, tmp_path):
    identity, data, unit, local_env, log = installation
    result = run_services()
    assert result.returncode == 0, (result.stdout, result.stderr)
    command_dir = data / "real/node/commands"
    binding = json.loads((command_dir / "binding.json").read_text())
    assert binding["identity"] == {**identity, "hw_id": "41"}
    assert Path(binding["assignment"]) == command_dir / "smart_swarm_assignment.json"
    assert (command_dir / "node-command-41.sqlite3").stat().st_uid == os.geteuid()
    assert "tools/run_companion.py" in unit.read_text()
    assert f'Environment="MDS_LOCAL_ENV_FILE={local_env}"' in unit.read_text()
    user = os.environ["MDS_USER"]
    calls = log.read_text().splitlines()
    prepare = f'prepare:{user}:{os.environ["MDS_HOME"]}:{local_env}:{tmp_path / "software"}:--fresh:--stopped'
    assert calls.index(f"runuser:{user}") < calls.index(prepare) < next(i for i, call in enumerate(calls) if call.startswith("publish:"))
    assert calls.index("publish:coordinator.service") < calls.index("systemctl:enable coordinator.service")
    assert not (tmp_path / "unrelated data").exists()

    repeat = run_services()
    assert repeat.returncode == 0, (repeat.stdout, repeat.stderr)
    assert log.read_text().count("prepare:") == 1


@pytest.mark.parametrize("render", ["fail", "legacy", "install-fail"])
def test_render_failure_or_legacy_output_leaves_fresh_unit_uninstalled_and_setup_retries(
    installation, monkeypatch, render,
):
    _, data, unit, _, log = installation
    monkeypatch.setenv("MDS_TEST_RENDER", render)
    result = run_services()
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert not unit.exists()
    calls = log.read_text()
    assert "systemctl:enable " not in calls
    assert "systemctl:start " not in calls
    assert "Services installation complete" not in result.stdout
    database = data / "real/node/commands/node-command-41.sqlite3"
    prepared = database.stat()

    monkeypatch.delenv("MDS_TEST_RENDER")
    result = run_services()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "tools/run_companion.py" in unit.read_text()
    assert database.stat().st_ino == prepared.st_ino
    assert log.read_text().count("prepare:") == 2


@pytest.mark.parametrize("existing", ["active", "inactive", "disk", "orphan-active", "queued"])
def test_existing_coordinator_skips_fresh_preparation(installation, monkeypatch, existing):
    _, data, unit, _, log = installation
    if existing == "disk":
        unit.write_text("[Service]\nExecStart=/installed/venv/bin/python /installed/coordinator.py\n")
    elif existing == "orphan-active":
        monkeypatch.setenv("MDS_TEST_UNIT_STATE", ABSENT_UNIT.replace("inactive", "active"))
    elif existing == "queued":
        monkeypatch.setenv("MDS_TEST_UNIT_STATE", ABSENT_UNIT + "21")
    else:
        monkeypatch.setenv("MDS_TEST_UNIT_STATE", f"LoadState=loaded\nActiveState={existing}\nJob=")
    result = run_services()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "coordinator.py" in unit.read_text()
    assert not data.exists()
    assert "prepare:" not in log.read_text()
    assert "systemctl:stop " not in log.read_text()


@pytest.mark.parametrize("problem", ["legacy-history", "custom-assignment", "manager-unavailable"])
def test_unqualified_fresh_setup_does_not_install_or_enable_any_unit(installation, monkeypatch, problem, tmp_path):
    _, _, unit, local_env, log = installation
    if problem == "legacy-history":
        history = tmp_path / "software/logs/runtime/node-command-41.sqlite3"
        history.parent.mkdir(mode=0o700, parents=True)
        history.write_bytes(b"previous command history")
        history.chmod(0o600)
    elif problem == "custom-assignment":
        with local_env.open("a") as stream:
            stream.write(f"MDS_SWARM_RUNTIME_ASSIGNMENT_PATH='{tmp_path / 'custom-assignment.json'}'\n")
    else:
        monkeypatch.setenv("MDS_TEST_UNIT_STATE", "unavailable")

    result = run_services()
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert not list(unit.parent.iterdir())
    calls = log.read_text()
    assert "systemctl:enable " not in calls
    assert "systemctl:start " not in calls
    assert "Services installation complete" not in result.stdout
    if problem == "legacy-history":
        assert history.read_bytes() == b"previous command history"
        assert "Fresh preparation cannot discard existing command history" in result.stderr
    elif problem == "custom-assignment":
        assert "Fresh custom bindings require an existing history" in result.stderr
    else:
        assert "prepare:" not in calls


@pytest.mark.parametrize("failure", [
    "daemon-reload", "enable coordinator.service", "start coordinator.service",
])
def test_services_phase_reports_failed_manager_operation_and_can_resume(installation, monkeypatch, failure):
    _, data, unit, _, log = installation
    monkeypatch.setenv("MDS_TEST_MANAGER_FAILURE", failure)
    result = run_services()
    assert result.returncode != 0, (result.stdout, result.stderr)
    assert "Services installation complete" not in result.stdout
    if failure != "start coordinator.service":
        assert "systemctl:start coordinator.service" not in log.read_text()
    assert "tools/run_companion.py" in unit.read_text()
    database = data / "real/node/commands/node-command-41.sqlite3"
    prepared = database.stat()

    monkeypatch.delenv("MDS_TEST_MANAGER_FAILURE")
    result = run_services()
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert database.stat().st_ino == prepared.st_ino
    assert log.read_text().count("prepare:") == 1
