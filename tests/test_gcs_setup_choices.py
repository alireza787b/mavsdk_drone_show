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
    if [[ "$1" == show ]]; then echo '{unit_state}'; return 0; fi
    printf 'systemctl:%s\\n' "$*" >> '{calls}'
}}
run_mode
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    failed = interactive and choice == "2" and (unit_state == "masked" or
                                               (unit_state == "not-found" and installer_status))
    assert result.returncode == (1 if failed else 0), result.stderr
    actual = calls.read_text().splitlines() if calls.exists() else []
    if not interactive or (active and choice == "1") or unit_state == "masked":
        assert actual == []
    elif choice == "1":
        assert actual == ["launch:"]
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
