"""Classify and render one installed companion service owner."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import os
import pwd
import shlex
import stat
import subprocess
import sys
from uuid import UUID

from src.enrollment_endpoints import EndpointIdentity
from src.settings.env_files import env_assignments, read_env_text
from .companion_commands import _binding, RECEIPT
from .host_instance import host_binding_provider
from .paths import ProjectPaths


_MAINTENANCE_ROOT = Path('/run/mds-companion-maintenance')


@contextmanager
def _maintenance_lock(unit):
    from .systemd_boundary import _unit_group
    _unit_group(unit)
    directory = _MAINTENANCE_ROOT
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if (directory.resolve() != directory or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError('Invalid companion maintenance directory')
    fd = os.open(directory / unit, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_mode & 0o077):
            raise ValueError('Invalid companion maintenance lock')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('Companion maintenance is already running; wait for it to finish') from exc
        yield
    finally:
        os.close(fd)


def _env(path):
    return env_assignments(read_env_text(Path(path)))


def _converted_marker(environment_file, *, home, code):
    env = _env(environment_file)
    mode = env.get('MDS_MODE', 'sitl').strip().lower()
    env.setdefault('XDG_DATA_HOME', str(Path(home) / '.local/share'))
    paths = ProjectPaths.resolve(code_root=Path(code), mode=mode, environ=env)
    directory = paths.mode_root / 'node' / 'commands'
    marker = directory / RECEIPT
    if not os.path.lexists(marker):
        return None
    try:
        info = marker.lstat()
        if (directory.resolve() != directory or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1 or info.st_mode & 0o022):
            raise ValueError('converted companion binding is not a private regular file')
        identity = json.loads(Path(env.get('MDS_NODE_IDENTITY_FILE', '/etc/mds/node_identity.json')).read_text())
        identity = EndpointIdentity.model_validate(dict(node_uuid=identity.get('node_uuid'),
            hw_id=str(identity.get('hw_id')), runtime_mode=identity.get('runtime_mode'))).model_dump(mode='json')
        payload = json.loads(marker.read_text())
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise ValueError('converted companion binding is unreadable') from exc
    assignment, explicit = _binding(env, directory)
    fields = {'version', 'identity', 'assignment', 'explicit', 'override_raw', 'source', 'source_hashes', 'rows_sha256', 'claims'}
    if (not isinstance(payload, dict) or set(payload) != fields or type(payload['version']) is not int
            or payload['version'] != 1 or payload['identity'] != identity or identity['runtime_mode'] != mode
            or payload['assignment'] != str(assignment) or payload['explicit'] is not explicit):
        raise ValueError('converted companion binding does not match installed identity')
    return {'data_root': str(paths.root), 'mode': mode, 'identity': identity, 'marker': marker}


def render_unit(template, *, unit_user, home, code, environment_file, installed_unit=None):
    converted = _converted_marker(environment_file, home=home, code=code)
    if installed_unit is not None and Path(installed_unit).exists():
        current = Path(installed_unit).read_text()
        if ('tools/run_companion.py' in current or '--station-approved' in current) and converted is None:
            raise ValueError('installed converted service has no valid command binding')
    text = Path(template).read_text()
    text = text.replace('__MDS_USER__', str(unit_user)).replace('__MDS_HOME__', str(home)).replace('__MDS_INSTALL_DIR__', str(code))
    if converted is None:
        return text
    if Path(template).name == 'git_sync_mds.service':
        text = text.replace('EnvironmentFile=-/etc/mds/local.env',
                            f'EnvironmentFile=-{environment_file}')
        text = text.replace('[Service]\n',
                            f'[Service]\nEnvironment="MDS_LOCAL_ENV_FILE={environment_file}"\n')
        return text.replace(f'ExecStart={code}/tools/update_repo_ssh.sh',
                            f'ExecStart={code}/tools/update_repo_ssh.sh --station-approved')
    text = text.replace(f'{code}/coordinator.py', f'{code}/tools/run_companion.py')
    text = text.replace('Environment="PYTHONUNBUFFERED=1"',
                        'Environment="PYTHONUNBUFFERED=1"\n' + f'Environment="MDS_LOCAL_ENV_FILE={environment_file}"')
    binding = host_binding_provider()
    if binding and binding.provider == 'dmi-product-uuid':
        text = text.replace('Environment="PYTHONUNBUFFERED=1"', 'Environment="PYTHONUNBUFFERED=1"\nLoadCredential=mds-host-dmi-product-uuid:/sys/devices/virtual/dmi/id/product_uuid')
    return text


def _require_stopped_unit(unit):
    from .systemd_boundary import _require_stopped_unit as verify, _unit_group
    verify(unit, _unit_group(unit))


def restart_converted(unit, *, systemctl, as_service_user, configuration_operation=None):
    systemctl('stop', unit)
    _require_stopped_unit(unit)
    status = as_service_user('--native-run-status', '--stopped')
    run = status.get('run') if isinstance(status, dict) else None
    if not isinstance(run, dict) or run.get('state') not in {'clean', 'active'}:
        raise ValueError('converted service has no verified native custody status')
    if run.get('state') == 'active':
        generation = run.get('generation')
        if not isinstance(generation, str) or not generation:
            raise ValueError('converted service has no native generation to retire')
        receipt = as_service_user('--retire-native-run', generation, '--systemd-unit', unit, '--stopped')
        if not isinstance(receipt, dict) or receipt.get('status') != 'retired' or receipt.get('generation') != generation:
            raise ValueError('converted service did not confirm exact native retirement')
    _require_stopped_unit(unit)
    result = None
    if configuration_operation is not None:
        action, intent_id = configuration_operation
        try:
            result = as_service_user(action, intent_id, '--stopped')
        except (OSError, ValueError, subprocess.SubprocessError):
            # A failed review or transfer leaves a usable prior cache.
            _require_stopped_unit(unit)
            systemctl('start', unit)
            raise
        if not isinstance(result, dict) or result.get("status") not in {"rebound", "already_rebound", "restored"}:
            raise ValueError("Companion configuration operation returned no verified storage receipt")
        _require_stopped_unit(unit)
    systemctl('start', unit)
    return result


def maintain_installed_service(*, unit, unit_user, home, code, environment_file, configuration_operation=None):
    """Explicit outside maintenance; the boot updater must defer active work."""
    from .systemd_boundary import _service_user, _show_unit, _unit_group

    _unit_group(unit)
    uid = pwd.getpwnam(unit_user).pw_uid
    if uid <= 0 or _service_user(_show_unit(unit), unit) != uid:
        raise ValueError('Installed service does not match the requested runtime user')
    if _converted_marker(environment_file, home=home, code=code) is None:
        raise ValueError('Installed service requires a prepared companion binding')

    def manager(action, target):
        print(f'{action.capitalize()} {target}', file=sys.stderr, flush=True)
        subprocess.run(['/usr/bin/systemctl', action, target], check=True, timeout=330)

    def worker(*arguments):
        preparing = arguments[0] in {'--rebind-configuration', '--restore-configuration'}
        print('Verifying reviewed companion configuration' if preparing else
              'Checking command history' if arguments[0] == '--native-run-status' else
              'Verifying stopped generation', file=sys.stderr, flush=True)
        result = subprocess.run([
            '/usr/sbin/runuser', '-u', unit_user, '--', '/usr/bin/env', '-i',
            f'HOME={home}', 'PATH=/usr/local/bin:/usr/bin:/bin',
            f'MDS_LOCAL_ENV_FILE={environment_file}', str(Path(code) / 'venv/bin/python'),
            str(Path(code) / 'tools/mds_companion_data.py'), *arguments,
        ], check=True, capture_output=True, text=True, timeout=900 if preparing else 60)
        return json.loads(result.stdout)

    if os.geteuid() != 0:
        raise PermissionError('Run companion service maintenance with sudo')
    with _maintenance_lock(unit):
        return restart_converted(unit, systemctl=manager, as_service_user=worker,
                                 configuration_operation=configuration_operation)


def repair_installed_configuration(intent_id, *, restore=False):
    """Use the installed unit's own service account, checkout and environment."""
    if os.geteuid() != 0:
        raise PermissionError('Run companion service maintenance with sudo')
    intent_id = str(UUID(intent_id))
    # Coordinator is the canonical installed unit. Read fixed properties as
    # data and pass their validated values to the existing maintenance owner.
    unit = 'coordinator.service'
    result = subprocess.run(['/usr/bin/systemctl', '--system', '--no-pager', 'show',
        '--property=User', '--property=WorkingDirectory', '--property=Environment', '--', unit],
        check=True, capture_output=True, text=True, timeout=5)
    properties = dict(line.split('=', 1) for line in result.stdout.splitlines())
    code = Path(__file__).resolve().parents[2]
    installed_code = Path(properties.get('WorkingDirectory', ''))
    if not installed_code.is_absolute() or installed_code.resolve() != code:
        raise ValueError('Run this command from the installed companion checkout')
    unit_user = properties.get('User', '')
    try:
        account = pwd.getpwnam(unit_user)
    except KeyError:
        raise ValueError('The installed companion has no service account') from None
    environment = dict(item.split('=', 1) for item in shlex.split(properties.get('Environment', '')) if '=' in item)
    local_file = environment.get('MDS_LOCAL_ENV_FILE')
    if not local_file or not Path(local_file).is_absolute():
        raise ValueError('The installed companion has no prepared environment file')
    operation = '--restore-configuration' if restore else '--rebind-configuration'
    return maintain_installed_service(unit=unit, unit_user=unit_user, home=environment.get('HOME', account.pw_dir),
        code=code, environment_file=local_file, configuration_operation=(operation, intent_id))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Render or maintain the installed companion systemd unit')
    sub = parser.add_subparsers(dest='command', required=True)
    render = sub.add_parser('render')
    render.add_argument('--template', required=True)
    render.add_argument('--output', required=True)
    render.add_argument('--user', required=True)
    render.add_argument('--home', required=True)
    render.add_argument('--code', required=True)
    render.add_argument('--environment-file', required=True)
    render.add_argument('--installed-unit')
    restart = sub.add_parser('restart', help='Stop, verify exact native custody and start a converted service')
    restart.add_argument('--unit', required=True)
    restart.add_argument('--user', required=True)
    restart.add_argument('--home', required=True)
    restart.add_argument('--code', required=True)
    restart.add_argument('--environment-file', required=True)
    repair = sub.add_parser('repair-configuration', help='Install a reviewed configuration scope and start the companion')
    repair.add_argument('intent_id')
    repair.add_argument('--restore', action='store_true', help='Restore the previously verified scope retained for this intent')
    args = parser.parse_args(argv)
    try:
        if args.command == 'render':
            unit = render_unit(args.template, unit_user=args.user, home=args.home, code=args.code,
                               environment_file=args.environment_file, installed_unit=args.installed_unit)
            Path(args.output).write_text(unit)
            return 0
        if args.command == 'repair-configuration':
            result = repair_installed_configuration(args.intent_id, restore=args.restore)
            print(json.dumps(result))
            return 0
        if args.command == 'restart':
            maintain_installed_service(unit=args.unit, unit_user=args.user, home=args.home,
                                      code=args.code, environment_file=args.environment_file)
            print('Companion service started', file=sys.stderr, flush=True)
            return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else str(exc)
        print(f'Companion service {args.command} failed: {detail}', file=sys.stderr, flush=True)
        return 1
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
