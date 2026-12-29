from pathlib import Path
import subprocess

import pytest

from tools.mds_init_lib import companion_install_guard as guard


def test_standalone_setup_uses_no_camera_assignment(monkeypatch):
    monkeypatch.setattr(guard, "_installed_pixeagle", lambda: iter(()))
    assert guard.activation_status() == "standalone"


def test_existing_pixeagle_keeps_activation_pending(monkeypatch, tmp_path):
    monkeypatch.setattr(guard, "_installed_pixeagle", lambda: iter(((tmp_path, False),)))
    monkeypatch.setattr(guard, "_trusted_camera_assignment", lambda _: False)
    assert guard.activation_status() == "pending_pixeagle"


def test_setup_lock_reports_missing_python(tmp_path):
    installer = Path(__file__).resolve().parents[1] / "tools/mds_node_init.sh"
    source = installer.read_text()
    implementation = source.split("# Run all phases\n", 1)[1].split("run_all_phases()", 1)[0]
    scenario = r'''
set -euo pipefail
PATH="$1"
COMPANION_INSTALL_GUARD="$1/unused-guard.py"
command_exists() { command -v "$1" >/dev/null 2>&1; }
log_error() { printf '%s\n' "$1" >&2; }
acquire_companion_setup_lock
'''
    result = subprocess.run(
        ["bash", "-c", implementation + scenario, "test-setup", str(tmp_path)],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 1, result.stderr
    assert "Install a supported Python" in result.stderr
    assert "setup is busy" not in result.stderr


@pytest.mark.parametrize("dry_run", [False, True])
def test_deferred_scope_survives_two_resumes_and_preserves_partial_overrides(dry_run):
    installer = Path(__file__).resolve().parents[1] / "tools/mds_node_init.sh"
    source = installer.read_text()
    implementation = source.split("declare -a COMPANION_SETUP_OPTIONS=", 1)[1].split("# Run a specific phase", 1)[0]
    scenario = r'''
set -euo pipefail
DRY_RUN="$1"
declare -A values=(
    [companion_activation]=pending_pixeagle
    [companion_setup_SKIP_SERVICES]=true
    [companion_setup_MAVLINK_SKIP]=true
    [companion_setup_MAVLINK_ANYWHERE_DIR]=/custom/router
    [companion_setup_MAVLINK_MANAGEMENT_MODE]=observe
    [companion_setup_MAVLINK_BAUD]=921600
)
state_get_value() { printf '%s\n' "${values[$1]:-$2}"; }
state_set_value() { values["$1"]="$2"; }
state_set_phase() { :; }
log_error() { echo "$*" >&2; }
is_dry_run() { [[ "$DRY_RUN" == true ]]; }
RESUME=true
COMPANION_ACTIVATION=camera_only
for key in "${COMPANION_SETUP_OPTIONS[@]}"; do printf -v "$key" '%s' ''; done

COMPANION_SETUP_ARGS=(--resume --mavlink-baud 57600)
MAVLINK_BAUD=57600
apply_companion_setup_request
[[ "$MAVLINK_BAUD" == 57600 && "$MAVLINK_ANYWHERE_DIR" == /custom/router ]]
[[ "$MAVLINK_SKIP" == true && "$SKIP_SERVICES" == true && "$MAVLINK_MANAGEMENT_MODE" == observe ]]
[[ "${values[companion_activation]}" == pending_pixeagle ]]
if [[ "$DRY_RUN" == true ]]; then
    [[ "${values[companion_setup_MAVLINK_BAUD]}" == 921600 ]]
else
    COMPANION_SETUP_ARGS=(--resume)
    MAVLINK_BAUD=''
    apply_companion_setup_request
    [[ "$MAVLINK_BAUD" == 57600 && "$MAVLINK_ANYWHERE_DIR" == /custom/router ]]
fi
'''
    result = subprocess.run(
        ["bash", "-c", "declare -a COMPANION_SETUP_OPTIONS=" + implementation + scenario,
         "test-setup", str(dry_run).lower()],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr


def test_camera_assignment_requires_a_runtime_that_understands_it(monkeypatch, tmp_path):
    monkeypatch.setattr(guard, "_installed_pixeagle", lambda: iter(((tmp_path, False),)))
    monkeypatch.setattr(guard, "_trusted_camera_assignment", lambda _: True)
    assert guard.activation_status() == "pending_pixeagle"

    runtime = tmp_path / "src" / "classes"
    runtime.mkdir(parents=True)
    (runtime / "aircraft_role.py").touch()
    assert guard.activation_status() == "camera_only"

    monkeypatch.setattr(guard, "_installed_pixeagle", lambda: iter(((tmp_path, True),)))
    assert guard.activation_status() == "pending_pixeagle"
