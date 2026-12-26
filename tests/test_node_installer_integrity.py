"""Installer regressions run against isolated shell owners, without provisioning."""
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / 'tools/mds_init_lib'


def shell(code):
    return subprocess.run(['bash', '-c', '''set -euo pipefail
log_step() { :; }; log_info() { :; }; log_success() { :; }
log_warn() { echo "$*" >&2; }; log_error() { echo "$*" >&2; }; log_debug() { :; }
is_dry_run() { return 1; }
''' + code], text=True, capture_output=True)


def test_repair_instructions_work_outside_private_runtime_home():
    import shlex

    result = shell(f'''source '{LIB}/verify.sh'
MDS_INSTALL_DIR='/home/runtime owner/mds'
WHITE= DIM= NC= CROSS= WARN= GREEN= ARROW= INFO=
verify_component_stream() {{ echo services; }}
verify_get_result() {{ [[ "$1" != services ]] || echo FAIL:fixture; }}
display_next_steps
''')
    assert result.returncode == 0, result.stderr
    commands = [shlex.split(line.strip()) for line in result.stdout.splitlines()
                if line.strip().startswith('sudo ')]
    assert ['sudo', '/home/runtime owner/mds/tools/mds_node_init.sh', '--resume'] in commands
    assert 'sudo systemctl status coordinator.service' in result.stdout
    assert './tools/recovery.sh' not in result.stdout
    assert 'sudo reboot' not in result.stdout


def test_failed_import_cannot_pass_python_verification(tmp_path):
    bin_dir = tmp_path / 'venv/bin'
    bin_dir.mkdir(parents=True)
    python = bin_dir / 'python'
    python.write_text('#!/bin/bash\nif [[ "$1" == --version ]]; then echo "Python 3.13.0"; else exit 1; fi\n')
    python.chmod(0o755)
    result = shell(f'''MDS_INSTALL_DIR='{tmp_path}'
source '{LIB}/python_env.sh'
source '{LIB}/verify.sh'
verify_python_env || {{ verify_get_result python_env; exit 1; }}
''')
    assert result.returncode == 1, result.stdout + result.stderr
    assert 'FAIL:' in result.stdout


@pytest.mark.parametrize('missing', ['coordinator.service', 'git_sync_mds.service'])
def test_required_unit_missing_fails_verification(missing):
    result = shell(f'''source '{LIB}/verify.sh'
is_raspberry_pi() {{ return 1; }}
systemctl() {{
    case "$1" in
        is-enabled|is-active) [[ "$2" != '{missing}' ]] ;;
        is-failed) return 1 ;;
        *) return 99 ;;
    esac
}}
verify_service_status || {{ verify_get_result services; exit 1; }}
''')
    assert result.returncode == 1
    assert 'FAIL:' in result.stdout


def test_optional_led_is_not_required_on_non_pi():
    result = shell(f'''source '{LIB}/verify.sh'
is_raspberry_pi() {{ return 1; }}
systemctl() {{
    case "$1" in
        is-enabled|is-active) [[ "$2" != led_indicator.service ]] ;;
        is-failed) [[ "$2" == led_indicator.service ]] ;;
        *) return 99 ;;
    esac
}}
verify_service_status
verify_get_result services
''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith('PASS:')


def test_invalid_sudoers_keeps_previous_file(tmp_path):
    previous = tmp_path / 'sudoers'
    previous.write_text('# working configuration\n')
    result = shell(f'''MDS_SUDOERS_FILE='{previous}' MDS_USER=tester MDS_INSTALL_DIR=/srv/mds
source '{LIB}/services.sh'
backup_file() {{ :; }}
chown() {{ :; }}
visudo() {{ return 1; }}
configure_sudoers
''')
    assert result.returncode == 1
    assert previous.read_text() == '# working configuration\n'


@pytest.mark.parametrize('phase', ['identity', 'python_env', 'services', 'verify'])
def test_required_phase_stops_before_later_phases(tmp_path, phase):
    # Load definitions without invoking root-only main.
    script = (ROOT / 'tools/mds_node_init.sh').read_text().rsplit('main "$@"', 1)[0]
    fixture = tmp_path / 'init.sh'
    fixture.write_text(script.replace('LIB_DIR="${SCRIPT_DIR}/mds_init_lib"', f'LIB_DIR="{LIB}"'))
    result = shell(f'''source '{fixture}'
PHASES=({phase} candidate_announce)
run_phase() {{ echo "$1"; [[ "$1" != '{phase}' ]]; }}
NON_INTERACTIVE=true
if run_all_phases; then exit 0; else exit 1; fi
''')
    assert result.returncode != 0
    assert phase in result.stdout
    assert 'candidate_announce' not in result.stdout


def test_dpkg_status_probe_avoids_pipefail_and_command_detection():
    result = shell(f'''source '{LIB}/prereqs.sh'
dpkg-query() {{ [[ "$*" == *git-repair* ]] && printf 'install ok installed'; }}
dpkg() {{ return 99; }}
package_is_installed git-repair
''')
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('existing,requested_name', [('7', ''), ('', 'drone7')])
def test_identity_single_prompt_default_and_fresh_naming(tmp_path, existing, requested_name):
    journal = tmp_path / 'journal'
    result = shell(f'''source '{LIB}/identity.sh'
print_phase_header() {{ :; }}; print_section() {{ :; }}
log_step() {{ echo "$*"; }}
is_dry_run() {{ return 0; }}
can_prompt() {{ return 0; }}
get_existing_configured_hwid() {{ printf '%s' '{existing}'; }}
validate_drone_id() {{ [[ "$1" == 7 ]]; }}
prompt_input() {{
    printf '%s|%s\\n' "$1" "$2" >> '{journal}'
    if [[ "$1" == *'drone ID'* ]]; then printf -v "$3" '%s' 7;
    else printf -v "$3" '%s' "$2"; fi
}}
confirm() {{ echo unexpected-confirm >&2; return 99; }}
hostname() {{ echo board-name; }}
state_set_drone_id() {{ :; }}; state_set_value() {{ :; }}
setup_local_env() {{ :; }}; write_node_identity_manifest() {{ :; }}
DIM= NC= NON_INTERACTIVE=false DRONE_ID=
run_identity_phase
''')
    assert result.returncode == 0, result.stderr
    prompts = journal.read_text().splitlines()
    assert prompts[0] == f'Enter drone ID (1-999)|{existing or "1"}'
    assert len(prompts) == 2
    assert 'unexpected-confirm' not in result.stderr
    assert ('Would set OS hostname' in result.stdout) == bool(requested_name)
    if requested_name:
        assert requested_name in result.stdout


@pytest.mark.parametrize('has_supported', [True, False])
def test_python_prerequisite_uses_installed_selector_and_stops_unsupported(tmp_path, has_supported):
    calls = tmp_path / 'calls'
    result = shell(f'''source '{LIB}/prereqs.sh'
MDS_INSTALL_DIR=/srv/node
state_set_value() {{ :; }}
python3() {{
    printf '%s\\n' "$*" >> '{calls}'
    [[ "$*" == *'python_runtime.py select --venv /srv/node/venv'* ]] || return 99
    {'echo /fixture/python3.13' if has_supported else 'return 1'}
}}
# No interpreter provisioner and no shell version whitelist.
/fixture/python3.13() {{ echo 3.13.1; }}
check_python_version
''')
    assert result.returncode == (0 if has_supported else 1), result.stderr
    assert len(calls.read_text().splitlines()) == 1
    if not has_supported:
        assert 'Python 3.11–3.13' in result.stderr


def test_unsupported_venv_is_preserved_and_recreated_with_selected_python(tmp_path):
    venv = tmp_path / 'venv'
    (venv / 'bin').mkdir(parents=True)
    old = venv / 'bin/python'
    old.write_text('#!/bin/bash\nexit 1\n')
    old.chmod(0o755)
    (venv / 'bin/pip').touch()
    result = shell(f'''MDS_INSTALL_DIR='{tmp_path}' MDS_USER=tester MDS_NODE_PYTHON=/fixture/python3.13
source '{LIB}/python_env.sh'
sudo() {{ [[ "$*" == '-u tester /fixture/python3.13 -m venv {venv}' ]] || return 99; mkdir -p '{venv}/bin'; touch '{venv}/bin/python' '{venv}/bin/pip'; }}
chown() {{ :; }}
create_venv
''')
    assert result.returncode == 0, result.stderr
    preserved = list(tmp_path.glob('venv.before-bootstrap.*'))
    assert len(preserved) == 1
    assert (preserved[0] / 'bin/python').read_text().endswith('exit 1\n')
    assert old.read_text() == ''


def test_missing_packages_survive_installer_ifs_and_are_installed_separately(tmp_path):
    journal = tmp_path / 'apt-args'
    result = shell(f'''source '{LIB}/prereqs.sh'
IFS=$'\\n\\t'
state_set_value() {{ missing_saved="$2"; }}
state_get_value() {{ printf '%s' "$missing_saved"; }}
package_is_installed() {{ [[ "$1" != curl && "$1" != jq ]]; }}
apt-get() {{ printf '%s\\n' "$@" >> '{journal}'; }}
check_required_packages || :
install_missing_packages
''')
    assert result.returncode == 0, result.stderr
    args = journal.read_text().splitlines()
    assert args == ['update', '-qq', 'install', '-y', '-qq', 'curl', 'jq']


@pytest.mark.parametrize('phase', ['prereqs', 'verify', 'identity'])
def test_resume_rechecks_live_truth_and_explicit_identity(tmp_path, phase):
    script = (ROOT / 'tools/mds_node_init.sh').read_text().rsplit('main "$@"', 1)[0]
    fixture = tmp_path / 'init.sh'
    fixture.write_text(script.replace('LIB_DIR="${SCRIPT_DIR}/mds_init_lib"', f'LIB_DIR="{LIB}"'))
    result = shell(f'''source '{fixture}'
RESUME=true DRONE_ID=8
prepare_hostname_request() {{ :; }}
state_get_phase() {{ echo completed; }}
state_set_phase() {{ echo "$1:$2"; }}
run_prereqs_phase() {{ echo rechecked; return 1; }}
run_verify_phase() {{ echo rechecked; return 1; }}
run_identity_phase() {{ echo rechecked; return 1; }}
if run_phase {phase}; then exit 0; else exit 1; fi
''')
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.splitlines() == [f'{phase}:in_progress', 'rechecked', f'{phase}:failed']


def test_generic_linux_never_autoselects_the_pc_serial_console(tmp_path):
    devices = tmp_path / 'dev'
    devices.mkdir()
    (devices / 'ttyS0').touch()
    fixture = tmp_path / 'mavlink.sh'
    fixture.write_text((LIB / 'mavlink_setup.sh').read_text().replace('/dev/', str(devices) + '/'))
    result = shell(f'''source '{fixture}'
detect_rpi_model() {{ echo not_pi; }}
detect_uart_device
''')
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout == ''


def test_no_uart_fails_before_router_installation():
    result = shell(f'''source '{LIB}/mavlink_setup.sh'
is_raspberry_pi() {{ return 1; }}
detect_uart_device() {{ return 1; }}
clone_mavlink_anywhere() {{ echo unexpected-mutation; }}
check_mavlink_router_installed() {{ return 0; }}
run_mavlink_auto_config
''')
    assert result.returncode == 1
    assert 'unexpected-mutation' not in result.stdout


@pytest.mark.parametrize('selection', ['3', '4'])
def test_existing_routing_option_uses_same_nonmutating_path(tmp_path, selection):
    # Redirect only the terminal input in this isolated source fixture.
    fixture = tmp_path / 'mavlink.sh'
    fixture.write_text((LIB / 'mavlink_setup.sh').read_text().replace('</dev/tty', ''))
    code = f'''source '{fixture}'
print_phase_header() {{ :; }}; set_led_state() {{ :; }}
state_get_value() {{ echo false; }}
display_mavlink_status() {{ :; }}
check_mavlink_router_installed() {{ return 1; }}
persist_mavlink_local_env() {{ echo persisted; }}
confirm() {{ echo unexpected-confirm; return 1; }}
NON_INTERACTIVE=false CYAN= WHITE= GREEN= YELLOW= BLUE= DIM= NC=
run_mavlink_setup_phase <<<'{selection}'
[[ "$MAVLINK_SKIP" == true ]]
'''
    result = shell(code)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'unexpected-confirm' not in result.stdout
    assert 'Use existing routing' in result.stdout
    assert '[4]' not in result.stdout
    assert '127.0.0.1:14540,127.0.0.1:14569,127.0.0.1:12550' in result.stdout
    assert 'mavlink-routing-setup.md' in result.stdout


@pytest.mark.parametrize('choice,expected_type', [('1', 'uart'), ('2', 'uart'), ('3', 'udp')])
def test_managed_source_selection_keeps_selected_transport(tmp_path, choice, expected_type):
    serial = tmp_path / 'ttyUSB0'
    serial.touch()
    result = shell(f'''source '{LIB}/mavlink_setup.sh'
detect_uart_device() {{ echo '{serial}'; }}
detect_usb_serial() {{ echo '{serial}'; }}
prompt_input() {{
    if [[ "$1" == 'MAVLink source (1-3)' ]]; then printf -v "$3" '%s' '{choice}';
    else printf -v "$3" '%s' "$2"; fi
}}
select_mavlink_input
printf '%s|%s|%s|%s\\n' "$MAVLINK_INPUT_TYPE" "$MAVLINK_UART" "$MAVLINK_BAUD" "$MAVLINK_INPUT_PORT"
''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == f'{expected_type}|{serial if expected_type == "uart" else ""}|57600|14550'


def test_generic_linux_skips_gpio_but_keeps_serial_access():
    result = shell(f'''MDS_USER=tester
source '{LIB}/services.sh'
is_raspberry_pi() {{ return 1; }}
getent() {{ [[ "$2" == dialout ]]; }}
groupadd() {{ echo unexpected-gpio; return 99; }}
usermod() {{ printf '%s\\n' "$*"; }}
configure_gpio_access
''')
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ['-aG dialout tester']


@pytest.mark.parametrize('available', ['https://github.com/', 'https://pypi.org/simple/', ''])
def test_prereq_https_fallback_is_bounded_and_inconclusive_is_advisory(tmp_path, available):
    probes = tmp_path / 'probes'
    result = shell(f'''source '{LIB}/prereqs.sh'
state_set_value() {{ printf '%s:%s\\n' "$1" "$2"; }}
ping() {{ echo unexpected-ping; return 1; }}
curl() {{
    [[ "$*" == *'--connect-timeout 4'* && "$*" == *'--max-time 8'* && "$*" == *'--fail'* && "$*" == *'--head'* ]] || return 99
    printf '%s\\n' "${{@: -1}}" >> '{probes}'
    [[ "${{@: -1}}" == '{available}' ]]
}}
check_internet
''')
    assert result.returncode == 0, result.stderr
    expected = ['https://github.com/']
    if available != expected[0]:
        expected.append('https://pypi.org/simple/')
    assert probes.read_text().splitlines() == expected
    assert 'unexpected-ping' not in result.stdout
    assert result.stdout.strip() == f'internet_check:{"https" if available else "inconclusive"}'
    if not available:
        assert 'inconclusive' in result.stderr
        assert 'verified' not in result.stderr


def test_inconclusive_network_probe_does_not_hide_required_package_failure():
    result = shell(f'''source '{LIB}/prereqs.sh'
state_set_value() {{ :; }}
curl() {{ return 28; }}
ping() {{ return 1; }}
apt-get() {{ return 100; }}
check_internet
install_missing_packages curl
''')
    assert result.returncode == 1, result.stdout + result.stderr
    assert 'inconclusive' in result.stderr
    assert 'Failed to update package lists' in result.stderr


def test_banner_uses_existing_owner_aware_checkout_query(tmp_path, monkeypatch):
    # Git's test knob reproduces root reading a runtime-user-owned checkout
    # without changing fixture ownership or any Git configuration.
    # Hosted checkout marks its directory globally safe. Keep that real runner
    # condition outside the isolated child used to exercise the ownership error.
    global_config = tmp_path / 'gitconfig'
    global_config.write_text(f'[safe]\n\tdirectory = {ROOT}\n')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(global_config))
    branch = subprocess.check_output(['git', 'branch', '--show-current'], cwd=ROOT, text=True).strip()
    commit = subprocess.check_output(['git', 'rev-parse', '--short', 'HEAD'], cwd=ROOT, text=True).strip()
    result = shell(f'''MDS_INSTALL_DIR='{ROOT}'
source '{LIB}/common.sh'
source '{LIB}/identity.sh'
export GIT_TEST_ASSUME_DIFFERENT_OWNER=true
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
if git -C '{ROOT}' rev-parse --short HEAD 2>/dev/null; then exit 99; fi
print_banner unknown unknown
''')
    assert result.returncode == 0, result.stderr
    assert f'Branch:   {branch}' in result.stdout
    assert f'Commit:   {commit}' in result.stdout


@pytest.mark.parametrize('failed_unit,coordinator_active,expected,detail', [
    ('git_sync_mds.service', True, 1, 'git_sync_mds.service failed'),
    ('coordinator.service', False, 1, 'coordinator.service failed'),
    ('', True, 0, 'PASS:'),
    ('', False, 1, 'coordinator.service inactive'),
])
def test_required_unit_failure_and_inactive_oneshot_status(failed_unit, coordinator_active, expected, detail):
    result = shell(f'''source '{LIB}/verify.sh'
systemctl() {{
    case "$1" in
        is-enabled) return 0 ;;
        is-failed) [[ "$2" == '{failed_unit}' ]] ;;
        is-active)
            # A completed oneshot is normally inactive. Only the coordinator
            # must remain active; unit failure is a separate native observation.
            [[ "$2" == coordinator.service && '{coordinator_active}' == True ]]
            ;;
        *) return 99 ;;
    esac
}}
result=0
verify_service_status || result=$?
verify_get_result services
exit "$result"
''')
    assert result.returncode == expected, result.stdout + result.stderr
    assert detail in result.stdout
