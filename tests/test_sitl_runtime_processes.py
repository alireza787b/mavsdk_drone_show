"""Exercise the startup wrapper's actual shell functions with inert children."""
import os
from pathlib import Path
import shlex
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'multiple_sitl/startup_sitl.sh').read_text()


def shell_function(name):
    return name + '() {' + SOURCE.split(name + '() {', 1)[1].split('\n}', 1)[0] + '\n}'


@pytest.mark.parametrize('verbose', ['true', 'false'])
@pytest.mark.parametrize('managed', [True, False])
def test_wrapper_supervises_installed_or_legacy_entry(tmp_path, verbose, managed):
    (tmp_path / 'tools').mkdir()
    (tmp_path / 'logs').mkdir()
    for path in (tmp_path / 'coordinator.py', tmp_path / 'tools/run_companion.py'):
        path.write_text('from pathlib import Path\nPath("entry").write_text(__file__)\n')
    env = dict(os.environ)
    env.pop('MDS_CONTAINER_LAUNCH_FILE', None)
    if managed:
        env['MDS_CONTAINER_LAUNCH_FILE'] = '/run/mds-container/launch.json'
    script = f'''
set -euo pipefail
BASE_DIR={shlex.quote(str(tmp_path))}
USE_GLOBAL_PYTHON=true
VERBOSE_MODE={verbose}
log_message() {{ :; }}
describe_log_policy_target() {{ :; }}
launch_with_log_policy() {{ shift; "$@" & LAUNCH_WITH_LOG_POLICY_LAST_PID=$!; }}
{shell_function('run_coordinator')}
run_coordinator
test -n "${{coordinator_pid:-}}"
wait "$coordinator_pid"
'''
    result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
    expected = tmp_path / ('tools/run_companion.py' if managed else 'coordinator.py')
    assert (tmp_path / 'entry').read_text() == str(expected)


@pytest.mark.parametrize('before_wait', ['', 'sleep .1'])
def test_wrapper_leaves_when_entry_dies_instead_of_waiting_for_simulator(before_wait):
    script = f'''
set -euo pipefail
log_message() {{ :; }}
cleanup() {{ kill "$simulation_pid"; wait "$simulation_pid" || true; exit "$1"; }}
{shell_function('wait_for_runtime')}
sleep 3 & simulation_pid=$!
(exit 17) & coordinator_pid=$!
{before_wait}
wait_for_runtime
'''
    result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=5)
    assert result.returncode == 17, result.stderr


@pytest.mark.parametrize('managed', [True, False])
def test_readiness_checks_the_same_selected_entry(tmp_path, managed):
    create = (ROOT / 'multiple_sitl/create_dockers.sh').read_text()
    function = 'instance_is_ready() {' + create.split('instance_is_ready() {', 1)[1].split('\n}', 1)[0] + '\n}'
    env = dict(os.environ, MDS_BASE_DIR=str(tmp_path), PROBES=str(tmp_path / 'probes'))
    env.pop('MDS_CONTAINER_LAUNCH_FILE', None)
    if managed:
        env['MDS_CONTAINER_LAUNCH_FILE'] = '/run/mds-container/launch.json'
    script = f'''
set -euo pipefail
pgrep() {{ printf '%s\\n' "$*" >> "$PROBES"; }}
export -f pgrep
docker() {{ shift 4; bash -c "$1"; }}
{function}
instance_is_ready fixture
'''
    result = subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
    probes = (tmp_path / 'probes').read_text().splitlines()
    assert probes[-1] == '-f ' + str(tmp_path / ('tools/run_companion.py' if managed else 'coordinator.py'))


@pytest.mark.parametrize('slot', [2, 91])
def test_px4_receives_the_resolved_slot_through_its_native_parameter_environment(slot, tmp_path):
    (tmp_path / 'multiple_sitl').mkdir()
    (tmp_path / 'multiple_sitl/px4_gz_runtime.sh').write_text('''
configure_px4_gz_runtime() {
    SIMULATION_COMMAND=(python3 -c 'import os; print(os.environ["PX4_PARAM_MAV_SYS_ID"])')
}
''')
    script = f'''
set -euo pipefail
log_message() {{ :; }}
NEW_LAT=37.42
NEW_LON=-122.16
DEFAULT_ALT=0
RUNTIME_HW_ID={slot}
PX4_PARAM_MAV_SYS_ID=1
PX4_GZ_TARGET=gz_x500
PX4_DIR=/fixture
BASE_DIR={shlex.quote(str(tmp_path))}
QT_QPA_PLATFORM_VALUE=offscreen
GZ_PARTITION_VALUE=fixture
PX4_PARAM_ENV_VARS=(PX4_PARAM_MAV_SYS_ID=1)
{shell_function('export_env_vars')}
{shell_function('determine_simulation_command')}
export_env_vars
determine_simulation_command
env "${{SIMULATION_ENV_VARS[@]}}" "${{SIMULATION_COMMAND[@]}}"
'''
    result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(slot)
