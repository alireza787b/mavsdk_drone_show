"""An explicit OS-name choice survives setup recovery independently of MDS identity."""

import json
import os
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
LIBS = ROOT / "tools/mds_init_lib"


@pytest.mark.parametrize("choice,requested,status,dry_run,expected", [
    ("1", "", 0, False, "px4-cm5-04"),
    ("2", "", 0, False, "drone4"),
    ("invalid", "", 0, False, "px4-cm5-04"),
    (None, "bench-companion", 0, False, "bench-companion"),
    (None, "px4-cm5-04", 0, False, "px4-cm5-04"),
    (None, "bad name", 1, False, "px4-cm5-04"),
    (None, "bench-companion", 0, True, "px4-cm5-04"),
    (None, "", 0, False, "px4-cm5-04"),
])
def test_hostname_choice_uses_native_owner(tmp_path, choice, requested, status, dry_run, expected):
    current = tmp_path / "hostname"
    current.write_text("px4-cm5-04\n")
    calls = tmp_path / "calls"
    state = tmp_path / "init_state.json"
    state.write_text('{"values": {}}')
    # Relocate the existing installer state file, not its behavior.
    common = tmp_path / "common.sh"
    common.write_text((LIBS / "common.sh").read_text().replace(
        'readonly MDS_STATE_DIR="/var/lib/mds"', f'readonly MDS_STATE_DIR="{tmp_path}"').replace(
        'readonly MDS_LOG_DIR="/var/log/mds"', f'readonly MDS_LOG_DIR="{tmp_path}"'))
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
MDS_REPO_ROOT='{ROOT}'
source '{common}'
source '{LIBS / "identity.sh"}'
DRONE_ID=4
NODE_HOSTNAME_REQUESTED="$TEST_REQUESTED"
HOSTNAME_SELECTION_EXPLICIT={str(bool(requested)).lower()}
DRY_RUN={str(dry_run).lower()}
hostname() {{ cat '{current}'; }}
hostnamectl() {{
    printf '%s\\n' "$@" >> '{calls}'
    [[ '{status}' == 0 ]] || return 1
    printf '%s\\n' "${{!#}}" > '{current}'
}}
can_prompt() {{ {'return 0' if choice is not None else 'return 1'}; }}
prompt_input() {{ printf -v "$3" '%s' '{choice or "1"}'; }}
record_hostname
"""], cwd=ROOT, env=os.environ | {"TEST_REQUESTED": requested}, capture_output=True, text=True, check=False)
    failed = choice == "invalid" or (status and not dry_run)
    assert result.returncode == (1 if failed else 0), result.stderr + result.stdout
    assert current.read_text().strip() == expected
    mutated = (requested or choice == "2") and not dry_run and choice != "invalid"
    if mutated:
        wanted = requested or "drone4"
        assert calls.read_text().splitlines() == ["--static", "set-hostname", "--", wanted]
    else:
        assert not calls.exists()
    if not failed:
        assert json.loads(state.read_text())["values"]["hostname"] == expected
        if requested or choice == "2":
            if dry_run:
                assert "Would set OS hostname: px4-cm5-04 -> bench-companion" in result.stdout
            else:
                assert f"Device name: px4-cm5-04 -> {expected}" in result.stdout
        else:
            assert "Device name: px4-cm5-04" in result.stdout


@pytest.mark.parametrize("requested", ["bad\nname", "bad\rname", "bad\n"])
@pytest.mark.parametrize("resume", [False, True])
def test_hostname_line_break_is_rejected_before_it_can_be_queued(tmp_path, requested, resume):
    state = tmp_path / "init_state.json"
    original = json.dumps({"values": {"pending_hostname": requested if resume else "previous-name"}})
    state.write_text(original)
    common = tmp_path / "common.sh"
    common.write_text((LIBS / "common.sh").read_text().replace(
        'readonly MDS_STATE_DIR="/var/lib/mds"', f'readonly MDS_STATE_DIR="{tmp_path}"').replace(
        'readonly MDS_LOG_DIR="/var/log/mds"', f'readonly MDS_LOG_DIR="{tmp_path}"'))
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
MDS_REPO_ROOT='{ROOT}'
source '{common}'
source '{LIBS / "identity.sh"}'
RESUME={str(resume).lower()}
HOSTNAME_SELECTION_EXPLICIT={str(not resume).lower()}
NODE_HOSTNAME_REQUESTED="$TEST_REQUESTED"
prepare_hostname_request
"""], env=os.environ | {"TEST_REQUESTED": "" if resume else requested},
        capture_output=True, text=True, check=False)
    assert result.returncode == 1, result.stdout + result.stderr
    assert state.read_text() == original
    assert "single line" in result.stdout + result.stderr


@pytest.mark.parametrize("value", ['a"quoted\\name\nline', "-n"])
def test_installer_state_round_trips_literal_request(tmp_path, value):
    common = tmp_path / 'common.sh'
    common.write_text((LIBS / 'common.sh').read_text().replace(
        'readonly MDS_STATE_DIR="/var/lib/mds"', f'readonly MDS_STATE_DIR="{tmp_path}"').replace(
        'readonly MDS_LOG_DIR="/var/log/mds"', f'readonly MDS_LOG_DIR="{tmp_path}"'))
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
MDS_REPO_ROOT='{ROOT}'
source '{common}'
printf '{{"values":{{}},"phases":{{"identity":{{"status":"completed"}}}}}}' > "$MDS_STATE_FILE"
state_set_value pending_hostname "$TEST_VALUE"
state_get_value pending_hostname
"""], env=os.environ | {"TEST_VALUE": value}, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout == value + "\n"
    assert json.loads((tmp_path / "init_state.json").read_text())["phases"]["identity"]["status"] == "completed"
