"""Runtime ownership and transport intent survive companion setup phases."""

import subprocess
from pathlib import Path

import pytest


LIBS = Path(__file__).resolve().parents[1] / "tools/mds_init_lib"


@pytest.mark.parametrize("mode", [0o644, 0o640, 0o600])
def test_remove_env_key_preserves_access_metadata_and_unrelated_values(tmp_path, mode):
    env = tmp_path / "local.env"
    env.write_text("MDS_MODE=real\nREMOVE_ME=old\nMDS_GCS_IP=192.0.2.10\n")
    env.chmod(mode)
    previous = env.stat()
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{LIBS / "identity.sh"}'
MDS_LOCAL_ENV='{env}'
remove_local_env_value REMOVE_ME
remove_local_env_value ABSENT_KEY
"""], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert env.read_text() == "MDS_MODE=real\nMDS_GCS_IP=192.0.2.10\n"
    assert env.stat().st_mode & 0o777 == mode
    assert (env.stat().st_uid, env.stat().st_gid) == (previous.st_uid, previous.st_gid)


def test_mavlink_clone_preserves_nonempty_install_directory(tmp_path):
    existing = tmp_path / "mavlink"
    existing.mkdir()
    fixture = existing / "existing-settings"
    fixture.write_text("board-specific settings\n")
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{LIBS / "mavlink_setup.sh"}'
log_step() {{ :; }}
is_dry_run() {{ return 1; }}
MAVLINK_ANYWHERE_DIR='{existing}'
MAVLINK_ANYWHERE_REPO_URL='{tmp_path / "missing-repo"}'
clone_mavlink_anywhere
"""], capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert fixture.read_text() == "board-specific settings\n"


@pytest.mark.parametrize("input_type", ["uart", "udp"])
def test_mavlink_auto_preserves_explicit_transport_and_endpoints(tmp_path, input_type):
    args = tmp_path / "configure-args"
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{LIBS / "mavlink_setup.sh"}'
log_step() {{ :; }}
log_info() {{ :; }}
log_success() {{ :; }}
is_raspberry_pi() {{ return 1; }}
clone_mavlink_anywhere() {{ :; }}
check_mavlink_router_installed() {{ return 0; }}
verify_mavlink_service() {{ :; }}
detect_uart_device() {{ echo unexpected-detection >&2; return 99; }}
run_mavlink_configure_headless() {{ printf '%s\\n' "$@" > '{args}'; }}
MAVLINK_UART=/dev/ttyTEST
MAVLINK_BAUD=921600
MAVLINK_ENDPOINTS=127.0.0.1:14540,127.0.0.1:12550
MAVLINK_INPUT_TYPE={input_type}
MAVLINK_INPUT_PORT=14600
run_mavlink_auto_config
"""], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert args.read_text().splitlines() == [
        "/dev/ttyTEST" if input_type == "uart" else "", "921600",
        "127.0.0.1:14540,127.0.0.1:12550", input_type, "14600",
    ]


def test_identity_setup_keeps_os_hostname_when_hardware_slot_changes(tmp_path):
    journal = tmp_path / "identity-journal"
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{LIBS / "identity.sh"}'
print_phase_header() {{ :; }}
print_section() {{ :; }}
log_step() {{ :; }}
log_info() {{ printf '%s\\n' "$*"; }}
log_success() {{ :; }}
is_dry_run() {{ return 0; }}
hostname() {{ printf 'px4-cm5-04\\n'; }}
validate_drone_id() {{ return 0; }}
get_existing_configured_hwid() {{ printf '4\\n'; }}
DIM='' NC=''
state_set_drone_id() {{ :; }}
state_set_value() {{ printf '%s=%s\\n' "$1" "$2" >> '{journal}'; }}
setup_local_env() {{ :; }}
write_node_identity_manifest() {{ :; }}
DRONE_ID=4
run_identity_phase
DRONE_ID=7
run_identity_phase
"""], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert "Would set hostname" not in result.stdout
    assert journal.read_text().splitlines() == [
        "hw_id=4", "hostname=px4-cm5-04", "hw_id=7", "hostname=px4-cm5-04",
    ]


@pytest.mark.parametrize("model,gpio", [
    ("Raspberry Pi 5 Model B Rev 1.0", True),
    ("Raspberry Pi Compute Module 5 Rev 1.0", True),
    ("Raspberry Pi 5 Model B Rev 1.0", False),
    ("Raspberry Pi Compute Module 5 Rev 1.0", False),
])
def test_pi5_auto_uart_uses_gpio_not_the_debug_alias(tmp_path, model, gpio):
    devices = tmp_path / "dev"
    devices.mkdir()
    (devices / "ttyAMA10").touch()
    (devices / "serial0").symlink_to(devices / "ttyAMA10")
    if gpio:
        (devices / "ttyAMA0").touch()
    board = tmp_path / "model"
    board.write_bytes(model.encode() + b"\x00")
    fixture = tmp_path / "mavlink_setup.sh"
    # Isolate only the hardware filesystem. Execute the real discovery functions.
    fixture.write_text((LIBS / "mavlink_setup.sh").read_text()
                       .replace("/proc/device-tree/model", str(board))
                       .replace("/dev/", str(devices) + "/"))
    result = subprocess.run(["bash", "-c", f"source '{fixture}'; detect_uart_device"],
                            capture_output=True, text=True, check=False)
    assert result.returncode == (0 if gpio else 1), result.stderr
    assert result.stdout.strip() == (str(devices / "ttyAMA0") if gpio else "")


@pytest.mark.parametrize("entry,input_type", [("auto", "uart"), ("headless", "uart"), ("headless", "udp")])
def test_uart_discovery_failure_does_not_configure_an_invented_port(tmp_path, entry, input_type):
    called = tmp_path / "configured"
    invocation = "run_mavlink_auto_config" if entry == "auto" else "run_mavlink_setup_phase"
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{LIBS / "mavlink_setup.sh"}'
log_step() {{ :; }}
log_info() {{ :; }}
log_success() {{ :; }}
log_error() {{ printf '%s\\n' "$*" >&2; }}
is_raspberry_pi() {{ return 1; }}
clone_mavlink_anywhere() {{ :; }}
check_mavlink_router_installed() {{ return 0; }}
verify_mavlink_service() {{ :; }}
detect_uart_device() {{ return 1; }}
run_mavlink_configure_headless() {{ touch '{called}'; }}
MAVLINK_UART=''
MAVLINK_INPUT_TYPE={input_type}
MAVLINK_ENDPOINTS=127.0.0.1:14540
NON_INTERACTIVE=true
print_phase_header() {{ :; }}
set_led_state() {{ :; }}
state_get_value() {{ echo false; }}
display_mavlink_status() {{ :; }}
check_mavlink_router_running() {{ return 1; }}
if {invocation}; then
    [[ '{input_type}' == udp ]] || exit 90
else
    [[ '{input_type}' == uart ]] || exit 91
fi
"""], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert called.exists() == (input_type == "udp")


@pytest.mark.parametrize("alias_target,conflict", [("ttyAMA10", False), ("ttyAMA0", True)])
def test_uart_repair_only_removes_console_for_selected_device(tmp_path, alias_target, conflict):
    devices = tmp_path / "dev"
    devices.mkdir()
    for name in ["ttyAMA0", "ttyAMA10"]:
        (devices / name).touch()
    (devices / "serial0").symlink_to(devices / alias_target)
    boot = tmp_path / "boot"
    boot.mkdir()
    cmdline = boot / "cmdline.txt"
    original = "console=serial0,115200 root=LABEL=rootfs console=ttyAMA10,115200\n"
    cmdline.write_text(original)
    fixture = tmp_path / "mavlink_setup.sh"
    fixture.write_text((LIBS / "mavlink_setup.sh").read_text()
                       .replace("/dev/", str(devices) + "/")
                       .replace("/boot/firmware/cmdline.txt", str(boot / "absent"))
                       .replace("/boot/cmdline.txt", str(cmdline)))
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{fixture}'
MAVLINK_UART='{devices / "ttyAMA0"}'
log_info() {{ :; }}
if check_serial_console_enabled; then echo conflict; else echo separate; fi
fix_cmdline
"""], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ("conflict" if conflict else "separate")
    expected = original.replace("console=serial0,115200", "") if conflict else original
    assert cmdline.read_text() == expected


@pytest.mark.parametrize("skip", [True, False])
def test_identity_input_does_not_infer_a_router_configuration_from_device_discovery(tmp_path, skip):
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{LIBS / "identity.sh"}'
MAVLINK_SKIP={str(skip).lower()}
MAVLINK_UART=''
MAVLINK_INPUT_TYPE=uart
detect_uart_device() {{ echo /dev/ttyFAKE; }}
detect_mavlink_input_device
"""], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ""


@pytest.mark.parametrize("input_type,status", [("uart", 0), ("udp", 0), ("uart", 9)])
def test_identity_input_records_only_successful_native_setup_selection(tmp_path, input_type, status):
    native = tmp_path / "mavlink"
    native.mkdir()
    configure = native / "configure_mavlink_router.sh"
    configure.write_text(f"#!/bin/bash\nexit {status}\n")
    configure.chmod(0o700)
    result = subprocess.run(["bash", "-c", f"""
set -euo pipefail
source '{LIBS / "mavlink_setup.sh"}'
source '{LIBS / "identity.sh"}'
log_step() {{ :; }}
is_dry_run() {{ return 1; }}
MAVLINK_ANYWHERE_DIR='{native}'
MAVLINK_UART=''
if run_mavlink_configure_headless /dev/ttyAMA0 921600 127.0.0.1:14540 {input_type} 14600; then
    [[ '{status}' == 0 ]] || exit 90
else
    [[ '{status}' == 9 ]] || exit 91
fi
detect_mavlink_input_device
"""], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    expected = "" if status else ("udp:14600" if input_type == "udp" else "/dev/ttyAMA0")
    assert result.stdout.strip() == expected
