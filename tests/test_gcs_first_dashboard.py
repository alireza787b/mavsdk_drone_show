"""First-dashboard regressions, with all system operations confined to fixtures."""
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def shell(body):
    lines = body.lstrip().splitlines()
    prefix = lines.pop(0) if lines[0].startswith('GCS_CONFIG_FILE=') else ''
    script = f"set -euo pipefail\n{prefix}\nGCS_LOG_FILE=/dev/null\nsource '{ROOT}/tools/mds_gcs_init.sh'\n" + '\n'.join(lines)
    return subprocess.run(['bash', '-c', script], capture_output=True, text=True, cwd=ROOT)


@pytest.mark.parametrize('existing,password_file,interactive', [
    (False, False, True), (True, False, True), (True, True, True),
    (False, True, False), (False, False, False),
])
def test_first_password_and_existing_account_preservation(tmp_path, existing, password_file, interactive):
    (tmp_path / 'tools').mkdir()
    (tmp_path / 'tools/mds_auth_admin.py').touch()
    password = tmp_path / 'password'
    password.write_text('fixture-password\n')
    calls = tmp_path / 'calls'
    result = shell(f"""
GCS_CONFIG_FILE='{tmp_path}/gcs.env'
touch "$GCS_CONFIG_FILE"
NON_INTERACTIVE={'false' if interactive else 'true'}
can_prompt() {{ {'return 0' if interactive else 'return 1'}; }}
prompt_input() {{ echo prompt >> '{calls}'; printf -v "$3" '%s' 'fixture-password'; }}
run_as_gcs_dashboard_user() {{
    case " $* " in
      *' prepare-storage '*) return 0 ;;
      *' status '*) printf '%s\\n' '{json.dumps({'setup_required': not existing})}' ;;
      *' add-user '*) read -r secret; [[ "$secret" == fixture-password ]]; echo create >> '{calls}' ;;
    esac
}}
configure_gcs_initial_admin_user true '{tmp_path}' admin '{password if password_file else ''}' '' false
""")
    expected_failure = not existing and not password_file and not interactive
    assert result.returncode == (1 if expected_failure else 0), result.stdout + result.stderr
    actual = calls.read_text().splitlines() if calls.exists() else []
    assert actual == ([] if existing or expected_failure else ['create'] if password_file else ['prompt', 'create'])
    assert 'fixture-password' not in result.stdout + result.stderr


def test_run_now_uses_disabled_systemd_service(tmp_path):
    calls = tmp_path / 'calls'
    result = shell(f"""
systemctl() {{
  case "$1" in
    show) echo loaded ;;
    is-active) return 1 ;;
    *) echo "$*" >> '{calls}' ;;
  esac
}}
start_gcs_now
""")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls.read_text().splitlines() == ['start mds-gcs.service']


@pytest.mark.parametrize('active,http', [('inactive', False), ('active', False), ('active', True), ('activating', True)])
def test_completion_reports_configured_ports_and_actual_readiness(tmp_path, active, http):
    config = tmp_path / 'gcs.env'
    config.write_text('MDS_DASHBOARD_PORT=3131\nMDS_GCS_API_PORT=5131\nMDS_AUTH_ENABLED=true\n')
    result = shell(f"""
GCS_CONFIG_FILE='{config}'
systemctl() {{
  case "$1" in
    is-active) {'return 0' if active == 'active' else 'return 1'} ;;
    is-enabled) return 1 ;;
    show) echo {active} ;;
  esac
}}
curl() {{ {'return 0' if http else 'return 7'}; }}
sleep() {{ SECONDS=$((SECONDS + 30)); }}
hostname() {{ echo 192.0.2.12; }}
print_next_steps
""")
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'http://192.0.2.12:3131' in result.stdout
    assert '5131' in result.stdout
    assert ('Dashboard ready' in result.stdout) == (active != 'inactive' and http)
    assert 'systemctl status mds-gcs.service' in result.stdout
    assert 'journalctl -u mds-gcs.service' in result.stdout


def test_http_readiness_waits_through_normal_service_startup(tmp_path):
    calls = tmp_path / 'probes'
    result = shell(f"""
attempts=0
curl() {{
    attempts=$((attempts + 1))
    echo probe >> '{calls}'
    (( attempts > 2 ))
}}
sleep() {{ :; }}
wait_for_gcs_http 3030 5030
""")
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls.read_text().splitlines() == ['probe'] * 4
    assert result.stdout == '..'


def test_piped_first_install_password_logs_in_and_rerun_preserves_account(tmp_path, monkeypatch):
    """Use a controlling TTY while stdin is a pipe, like curl | sudo bash."""
    import os
    import pty
    import select
    import shlex
    import sys
    import time

    from src.security.auth import AuthService, AuthSettings

    config = tmp_path / 'gcs.env'
    users = tmp_path / 'users.json'
    settings = {
        'MDS_AUTH_USERS_FILE': str(users),
        'MDS_API_TOKENS_FILE': str(tmp_path / 'tokens.json'),
        'MDS_AUTH_SESSION_SECRET_FILE': str(tmp_path / 'session'),
        'MDS_AUTH_CSRF_SECRET_FILE': str(tmp_path / 'csrf'),
    }
    setup = '\n'.join(f'{key}={shlex.quote(value)}' for key, value in settings.items())
    script = f"""
set -euo pipefail
GCS_CONFIG_FILE='{config}'
GCS_LOG_FILE=/dev/null
source '{ROOT}/tools/mds_gcs_init.sh'
GCS_INSTALL_DIR='{ROOT}'
{setup}
gcs_auth_python_bin() {{ echo '{sys.executable}'; }}
run_as_gcs_dashboard_user() {{ "$@"; }}
gcs_state_get_value() {{ echo "$2"; }}
backup_file() {{ :; }}
# stdin is intentionally not a terminal; password must come from /dev/tty.
[[ ! -t 0 ]]
enable_non_interactive_without_tty
[[ "$NON_INTERACTIVE" == false ]]
configure_gcs_env
cp '{users}' '{tmp_path}/before-rerun.json'
AUTH_ADMIN_PASSWORD_FILE='{tmp_path}/new-password'
printf 'do-not-reset-existing-account\\n' > "$AUTH_ADMIN_PASSWORD_FILE"
NON_INTERACTIVE=true
configure_gcs_env
cmp '{users}' '{tmp_path}/before-rerun.json'
"""
    script_path = tmp_path / 'pipeline-fixture.sh'
    script_path.write_text(script)
    pid, master = pty.fork()
    if pid == 0:
        os.execlp('bash', 'bash', '-c', f"printf '' | bash {shlex.quote(str(script_path))}")
    output = b''
    deadline = time.monotonic() + 15
    status = None
    prompts = 0
    try:
        while time.monotonic() < deadline:
            readable, _, _ = select.select([master], [], [], 0.1)
            if readable:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                output += chunk
                if b'Choose dashboard password' in output and prompts == 0:
                    os.write(master, b'fixture-tty-password\n')
                    prompts += 1
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
        else:
            os.kill(pid, 9)
            raise AssertionError('Installer fixture timed out: ' + output.decode(errors='replace'))
    finally:
        os.close(master)
        if status is None or status == 0:
            try:
                _, status = os.waitpid(pid, 0)
            except ChildProcessError:
                pass
    assert status == 0, output.decode(errors='replace')
    assert output.count(b'Choose dashboard password') == 1
    assert b'fixture-tty-password' not in output
    assert 'MDS_AUTH_ENABLED=true' in config.read_text()
    assert 'MDS_API_AUTH_ENABLED=false' in config.read_text()
    for key, value in {**settings, 'MDS_AUTH_ENABLED': 'true'}.items():
        monkeypatch.setenv(key, value)
    service = AuthService(AuthSettings.from_env())
    assert service.store.authenticate_user('admin', 'fixture-tty-password')
    assert service.store.authenticate_user('admin', 'do-not-reset-existing-account') is None


def test_missing_required_gcs_imports_cannot_pass_verification(tmp_path):
    binary = tmp_path / 'bin/python'
    binary.parent.mkdir()
    binary.write_text('#!/bin/bash\nif [[ "$1" == --version ]]; then echo "Python 3.13.1"; else exit 1; fi\n')
    binary.chmod(0o755)
    result = shell(f"""
get_venv_path() {{ echo '{tmp_path}'; }}
verify_python_env
""")
    assert result.returncode == 1, result.stdout + result.stderr
    assert 'Missing:' in result.stdout
    assert 'Python environment verified' not in result.stdout
