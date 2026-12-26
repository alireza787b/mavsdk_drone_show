"""GCS launch choices use the installed launcher and systemd owner."""

import getpass
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("choice,interactive,active,installer_status,unit_state", [
    ("1", True, False, 0, "not-found"), ("2", True, False, 0, "not-found"),
    ("2", True, False, 7, "not-found"), ("1", False, False, 0, "not-found"),
    ("1", True, True, 0, "loaded"), ("2", True, True, 0, "loaded"),
    ("2", True, False, 0, "loaded"), ("2", True, False, 0, "masked"),
])
def test_gcs_launch_choices(tmp_path, choice, interactive, active, installer_status, unit_state):
    install = tmp_path / "GCS installation"
    (install / "app").mkdir(parents=True)
    (install / "tools").mkdir()
    calls = tmp_path / "calls"
    config = tmp_path / "station config.env"
    launcher = install / "app/linux_dashboard_start.sh"
    launcher.write_text(f"#!/bin/bash\n[[ \"$MDS_GCS_SYSTEM_CONFIG\" == '{config}' ]] || exit 92\nprintf 'launch:%s\\n' \"$*\" >> '{calls}'\n")
    launcher.chmod(0o700)
    (install / "tools/install_gcs_service.sh").write_text(
        f"#!/bin/bash\n[[ \"$MDS_GCS_SYSTEM_CONFIG\" == '{config}' ]] || exit 93\nprintf 'install-service\\n' >> '{calls}'\nexit {installer_status}\n")
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
GCS_CONFIG_FILE='{config}'
source '{ROOT / "tools/mds_gcs_init.sh"}'
print_gcs_banner() {{ :; }}
gcs_state_get_value() {{ case "$1" in verified) echo true ;; install_dir) printf '%s\\n' '{install}' ;; esac; }}
get_existing_gcs_env_value() {{ echo '{getpass.getuser()}'; }}
NON_INTERACTIVE={str(not interactive).lower()}
prompt_input() {{ printf -v "$3" '%s' '{choice}'; }}
confirm() {{ return 1; }}
systemctl() {{
    if [[ "$1" == is-active ]]; then {'return 0' if active else 'return 1'}; fi
    if [[ "$1" == is-enabled ]]; then return 1; fi
    if [[ "$1" == show ]]; then
        [[ "$2" != --property=ActiveState ]] || {{ echo inactive; return 0; }}
        echo '{unit_state}'; return 0;
    fi
    printf 'systemctl:%s\\n' "$*" >> '{calls}'
}}
print_next_steps() {{ :; }}
run_mode
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    failed = interactive and choice == "2" and (unit_state == "masked" or
                                               (unit_state == "not-found" and installer_status))
    assert result.returncode == (1 if failed else 0), result.stderr
    actual = calls.read_text().splitlines() if calls.exists() else []
    if not interactive or (active and choice == "1") or unit_state == "masked":
        assert actual == []
    elif choice == "1":
        assert actual == ["install-service", "systemctl:start mds-gcs.service"]
    elif unit_state == "not-found" and installer_status:
        assert actual == ["install-service"]
    else:
        prefix = ["install-service"] if unit_state == "not-found" else []
        assert actual == prefix + ["systemctl:enable mds-gcs.service"]
        assert "next boot" in result.stdout
    assert "Start in background" not in result.stdout
    if not active:
        assert "Run now" in result.stdout
        assert "Start at boot" in result.stdout


@pytest.mark.parametrize("outcome", [0, 7])
def test_run_entrypoint_reports_its_actual_completion(outcome):
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{ROOT / "tools/mds_gcs_init.sh"}'
gcs_init_logging() {{ :; }}
run_mode() {{ return {outcome}; }}
log_info() {{ :; }}
log_warn() {{ printf '%s\\n' "$*"; }}
main --run -y
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == outcome
    assert ("interrupted or failed" in result.stdout) == (outcome != 0)


@pytest.mark.parametrize("status", [0, 7])
def test_managed_dashboard_preparation_has_calm_progress_and_retains_diagnostics(tmp_path, status):
    diagnostic = "npm warn deprecated example-package: maintainer detail"
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
GCS_LOG_FILE='{tmp_path / "installer.log"}'
source '{ROOT / "tools/mds_gcs_init.sh"}'
GCS_INSTALL_DIR='{tmp_path}'
check_dashboard_exists() {{ return 0; }}
is_dry_run() {{ return 1; }}
managed_installer_dashboard() {{
    printf '%s\\n' '{diagnostic}' >&2
    printf '%s\\n' '{tmp_path / "verified-build"}'
    return {status}
}}
start_progress() {{ printf 'PROGRESS: %s\\n' "$1"; }}
stop_progress() {{ printf 'PROGRESS STOPPED\\n'; }}
gcs_state_set_value() {{ :; }}
run_nodejs_env_phase
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == status, result.stdout + result.stderr
    assert "Preparing dashboard" in result.stdout
    assert "PROGRESS STOPPED" in result.stdout
    assert diagnostic not in result.stdout + result.stderr
    logs = list(tmp_path.glob("dashboard-prepare.*.log"))
    assert len(logs) == 1
    assert diagnostic in logs[0].read_text()
    if status:
        assert str(logs[0]) in result.stdout + result.stderr
        assert "Dashboard ready" not in result.stdout
    else:
        assert f"Dashboard ready at {tmp_path / 'verified-build'}" in result.stdout


@pytest.mark.parametrize("contents,expected", [("", 1), ("\n \t", 1), ("lab-only-password\n", 0)])
def test_password_file_is_checked_before_installation_phases(tmp_path, contents, expected):
    password_file = tmp_path / "admin.pass"
    password_file.write_text(contents)
    marker = tmp_path / "installation-started"
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
GCS_STATE_FILE='{tmp_path / "state.json"}'
GCS_LOG_FILE='{tmp_path / "installer.log"}'
source '{ROOT / "tools/mds_gcs_init.sh"}'
check_root() {{ return 0; }}
gcs_init_logging() {{ :; }}
print_gcs_banner() {{ :; }}
gcs_first_install_options() {{ touch '{marker}'; return 1; }}
main --auth --auth-admin-password-file '{password_file}' -y
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    # The valid input deliberately stops at the first stateful operation.
    assert result.returncode == 1
    assert marker.exists() == (expected == 0)
    if expected:
        assert "password file is empty" in result.stdout + result.stderr
    assert "lab-only-password" not in result.stdout + result.stderr


@pytest.mark.parametrize("found", [True, False])
def test_managed_dashboard_discovers_tools_after_a_resumed_node_phase(tmp_path, found):
    marker = tmp_path / "discovery"
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{ROOT / "tools/mds_gcs_init.sh"}'
discover_nodejs() {{ touch '{marker}'; export DISCOVERED_NODE=yes; return {0 if found else 1}; }}
run_as_gcs_dashboard_user() {{
    test -f '{marker}' || return 91
    {'test "$DISCOVERED_NODE" = yes || return 92' if found else ':'}
    printf '/verified-build\\n'
}}
managed_installer_dashboard prepare
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker.exists()
    assert result.stdout == "/verified-build\n"


@pytest.mark.parametrize("inherited_repo", ["", "https://example.org/stale.git"])
def test_repository_verification_uses_the_installed_station_authority(tmp_path, inherited_repo):
    repo = tmp_path / "software"
    subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Rehearsal", "-c",
                    "user.email=rehearsal@example.org", "commit", "--allow-empty", "-m", "fixture"],
                   check=True, capture_output=True)
    remote = "https://example.org/mds.git"
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", remote], check=True)
    config = tmp_path / "gcs.env"
    config.write_text(f"MDS_REPO_URL={remote}\n")
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
GCS_CONFIG_FILE='{config}'
source '{ROOT / "tools/mds_gcs_init.sh"}'
GCS_INSTALL_DIR='{repo}'
MDS_REPO_URL='{inherited_repo}'
verify_repository
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Configured Repo: {remote}" in result.stdout
    assert "Repo Authority: MATCH" in result.stdout


@pytest.mark.parametrize("requested,interactive,choice,enabled,expected", [
    ("", False, "", False, []), ("", False, "", True, []),
    ("", True, "1", False, ["enable mds-gcs.service"]),
    ("", True, "2", True, ["disable mds-gcs.service"]),
    ("true", False, "", False, ["enable mds-gcs.service"]),
    ("false", False, "", True, ["disable mds-gcs.service"]),
])
def test_installation_and_later_startup_choice_have_one_native_owner(tmp_path, requested, interactive, choice, enabled, expected):
    calls = tmp_path / "calls"
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{ROOT / "tools/mds_gcs_init.sh"}'
GCS_AUTOSTART='{requested}'
NON_INTERACTIVE={str(not interactive).lower()}
prompt_input() {{ printf -v "$3" '%s' '{choice}'; }}
systemctl() {{
    case "$1" in
        is-enabled) return {0 if enabled else 1} ;;
        show) printf 'loaded\\n' ;;
        *) printf '%s\\n' "$*" >> '{calls}' ;;
    esac
}}
configure_gcs_autostart
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    actual = calls.read_text().splitlines() if calls.exists() else []
    assert actual == expected
    assert "--now" not in result.stdout
    if interactive:
        assert "Start at boot" in result.stdout
        assert "Manual startup" in result.stdout


@pytest.mark.parametrize("option,value", [("--autostart", "true"), ("--no-autostart", "false")])
def test_startup_options_are_available_through_the_existing_entry(option, value):
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{ROOT / "tools/mds_gcs_init.sh"}'
parse_arguments --run {option} -y
printf 'startup=%s\\n' "$GCS_AUTOSTART"
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"startup={value}" in result.stdout


@pytest.mark.parametrize("phase_status", [0, 7])
def test_installation_applies_startup_only_after_successful_verification(tmp_path, phase_status):
    calls = tmp_path / "calls"
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
GCS_STATE_FILE='{tmp_path / "state.json"}'
GCS_LOG_FILE='{tmp_path / "install.log"}'
source '{ROOT / "tools/mds_gcs_init.sh"}'
gcs_init_logging() {{ :; }}
check_root() {{ return 0; }}
print_gcs_banner() {{ :; }}
gcs_first_install_options() {{ return 0; }}
gcs_state_init() {{ :; }}
gcs_state_set_value() {{ :; }}
run_all_phases() {{ printf 'verify\\n' >> '{calls}'; return {phase_status}; }}
configure_gcs_autostart() {{ printf 'startup:%s\\n' "$GCS_AUTOSTART" >> '{calls}'; }}
configure_gcs_run_now() {{ printf 'run-now\\n' >> '{calls}'; }}
main --autostart -y
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == (0 if phase_status == 0 else 1), result.stdout + result.stderr
    assert calls.read_text().splitlines() == (["verify", "startup:true", "run-now"] if phase_status == 0 else ["verify"])


@pytest.mark.parametrize("state,enabled,expected", [
    ("activating", False, []), ("deactivating", True, []),
    ("inactive", True, ["start mds-gcs.service"]),
    ("active", True, []), ("failed", True, ["start mds-gcs.service"]),
])
def test_run_now_keeps_systemd_as_owner(tmp_path, state, enabled, expected):
    install = tmp_path / "software"
    (install / "app").mkdir(parents=True)
    launcher = install / "app/linux_dashboard_start.sh"
    launcher.write_text("#!/bin/bash\nexit 92\n")
    launcher.chmod(0o700)
    calls = tmp_path / "calls"
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{ROOT / "tools/mds_gcs_init.sh"}'
gcs_state_get_value() {{ case "$1" in verified) echo true ;; install_dir) echo '{install}' ;; esac; }}
NON_INTERACTIVE=false
prompt_input() {{ printf -v "$3" 1; }}
systemctl() {{
    case "$1" in
        is-active) return {0 if state == 'active' else 1} ;;
        is-enabled) return {0 if enabled else 1} ;;
        show) [[ "$2" != --property=LoadState ]] || {{ echo loaded; return 0; }}; echo '{state}' ;;
        *) echo "$*" >> '{calls}' ;;
    esac
}}
print_next_steps() {{ :; }}
run_mode
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == (1 if state == 'deactivating' else 0), result.stdout + result.stderr
    assert (calls.read_text().splitlines() if calls.exists() else []) == expected


def test_completed_resume_reports_success_only_after_startup_policy(tmp_path):
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
GCS_STATE_FILE='{tmp_path / "state.json"}'
GCS_LOG_FILE='{tmp_path / "install.log"}'
source '{ROOT / "tools/mds_gcs_init.sh"}'
gcs_init_logging() {{ :; }}
check_root() {{ return 0; }}
print_gcs_banner() {{ :; }}
gcs_first_install_options() {{ :; }}
gcs_state_init() {{ :; }}
gcs_state_set_value() {{ :; }}
gcs_state_get_value() {{ echo true; }}
run_all_phases() {{ :; }}
configure_gcs_autostart() {{ echo 'startup policy settled'; }}
print_summary() {{ :; }}
print_next_steps() {{ echo 'next step'; }}
main --resume -y
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "All verifications passed" in result.stdout
    assert result.stdout.index("startup policy settled") < result.stdout.index("Initialization Complete") < result.stdout.index("next step")
