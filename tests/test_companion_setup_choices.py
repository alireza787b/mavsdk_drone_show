"""Ordinary companion setup preserves working networking unless explicitly changed."""

import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
LIBS = ROOT / "tools/mds_init_lib"


@pytest.mark.parametrize("installed", ["none", "smart-wifi-manager"])
@pytest.mark.parametrize("choice", ["1", "2", "invalid"])
def test_wifi_choices_preserve_existing_or_enable_observation(tmp_path, installed, choice):
    calls = tmp_path / "calls"
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{LIBS / "common.sh"}'
source '{LIBS / "identity.sh"}'
source '{LIBS / "connectivity.sh"}'
NON_INTERACTIVE=false
CONNECTIVITY_SELECTION_EXPLICIT=false
MDS_CONNECTIVITY_BACKEND={installed}
SMART_WIFI_MANAGER_MODE=local
SMART_WIFI_MANAGER_PROFILE_SOURCE=file:/private/wifi.json
SMART_WIFI_MANAGER_CONFIG_FILE=/etc/wifi/current.json
print_phase_header() {{ :; }}
print_section() {{ :; }}
prompt_input() {{ printf -v "$3" '%s' '{choice}'; }}
persist_connectivity_local_env() {{ echo persist >> '{calls}'; }}
run_connectivity_reconcile() {{ echo apply >> '{calls}'; }}
state_set_value() {{ :; }}
if run_connectivity_phase; then
    [[ '{choice}' != invalid ]] || exit 90
else
    [[ '{choice}' == invalid ]] || exit 91
fi
printf '\\nRESULT=%s,%s,%s,%s\\n' "$MDS_CONNECTIVITY_BACKEND" "$SMART_WIFI_MANAGER_MODE" "$SMART_WIFI_MANAGER_PROFILE_SOURCE" "$SMART_WIFI_MANAGER_CONFIG_FILE"
"""], cwd=ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr + result.stdout
    if choice == "2":
        assert calls.read_text().splitlines() == ["persist", "apply"]
        assert "RESULT=smart-wifi-manager,observe,,/etc/wifi/current.json" in result.stdout
    else:
        assert not calls.exists()
        assert f"RESULT={installed},local,file:/private/wifi.json,/etc/wifi/current.json" in result.stdout
    assert "Keep existing network" in result.stdout
    assert "Manage Wi-Fi from MDS" in result.stdout
    assert "repo profile" not in result.stdout
