"""Run the shell's real allocation-to-owner boundary without a Docker daemon."""
import os
from pathlib import Path
import shlex
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('add_only', ['true', 'false'])
@pytest.mark.parametrize('verbose', ['true', 'false'])
def test_shell_creation_uses_persistent_owner_without_force_removal(tmp_path, add_only, verbose):
    source = (ROOT / 'multiple_sitl/create_dockers.sh').read_text()
    function = 'create_instance() {' + source.split('create_instance() {', 1)[1].split('\n}', 1)[0] + '\n}'
    script = f'''
set -euo pipefail
REPO_ROOT={shlex.quote(str(tmp_path))}
HOST_RUNTIME_ROOT="$REPO_ROOT/slots"
START_ID=7 START_IP=8 NETWORK_PREFIX=172.18.0
TEMPLATE_IMAGE=image:local DOCKER_NETWORK_NAME=drone-network DOCKER_RESTART_POLICY=unless-stopped
USE_HOST_STARTUP_SCRIPT=true ADD_ONLY={add_only} VERBOSE={verbose}
STARTUP_SCRIPT_IMAGE=/root/mavsdk_drone_show/multiple_sitl/startup_sitl.sh
STARTUP_SCRIPT_CONTAINER=/tmp/mds_startup_sitl.sh
RUNTIME_CONTAINER_DIR=/root/mavsdk_drone_show STARTUP_LOG_CONTAINER=/root/mavsdk_drone_show/logs/startup_sitl.log
CREATED_CONTAINERS=() DOCKER_ENV_ARGS=() DOCKER_SECRET_ARGS=() DOCKER_RESOURCE_ARGS=()
python3() {{ printf '%s\\0' "$@" > "$REPO_ROOT/argv"; }}
docker() {{ printf '%s\\n' "$*" >> "$REPO_ROOT/forbidden-docker"; return 1; }}
{function}
create_instance 1
test "${{CREATED_CONTAINERS[*]}}" = drone-7
'''
    result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=5,
                            env=dict(os.environ))
    assert result.returncode == 0, result.stdout + result.stderr
    arguments = (tmp_path / 'argv').read_bytes().decode().strip('\0').split('\0')
    assert arguments[0] == str(tmp_path / 'tools/create_sitl_instance.py')
    for key, value in [('--hw-id', '7'), ('--runtime-root', str(tmp_path / 'slots')),
                       ('--image', 'image:local'), ('--network', 'drone-network'), ('--ip', '172.18.0.8')]:
        assert arguments[arguments.index(key) + 1] == value
    assert ('--replace' in arguments) == (add_only == 'false')
    assert ('--verbose' in arguments) == (verbose == 'true')
    assert '--host-startup-script' in arguments
    assert not (tmp_path / 'forbidden-docker').exists()
