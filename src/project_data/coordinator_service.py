"""Classify and render one installed companion service owner."""
from __future__ import annotations

import json
import argparse
from pathlib import Path
import os
import re

from .host_instance import host_binding_provider


def _env(path):
    values = {}
    try:
        for raw in Path(path).read_text().splitlines():
            if '=' in raw and not raw.lstrip().startswith('#'):
                key, value = raw.split('=', 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return values


def _converted_marker(environment_file, *, home=None):
    env = _env(environment_file)
    mode = env.get('MDS_MODE', 'real')
    data_root = Path(env.get('MDS_DATA_ROOT', Path(home or Path(environment_file).parent) / '.local/share/mds' / mode))
    node_uuid = None
    identity_file = env.get('MDS_NODE_IDENTITY_FILE')
    if identity_file:
        try:
            identity = json.loads(Path(identity_file).read_text())
            node_uuid = identity.get('node_uuid')
            hw_id = str(identity.get('hw_id'))
            if identity.get('runtime_mode') != mode:
                raise ValueError('converted identity mode differs from service mode')
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError('converted companion identity is unreadable') from exc
    else:
        node_uuid = None
        hw_id = None
    marker = data_root / 'node' / 'commands' / 'binding.json'
    if not marker.exists():
        return None
    try:
        payload = json.loads(marker.read_text())
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError('converted companion binding is unreadable') from exc
    if payload.get('version') != 1 or payload.get('identity', {}).get('node_uuid') != node_uuid \
            or str(payload.get('identity', {}).get('hw_id')) != hw_id \
            or payload.get('identity', {}).get('runtime_mode') != mode:
        raise ValueError('converted companion binding does not match installed identity')
    assignment = payload.get('assignment')
    if not isinstance(assignment, str) or Path(assignment).resolve().parent != marker.parent.resolve():
        raise ValueError('converted companion assignment is outside its command store')
    return {'data_root': str(data_root), 'mode': mode, 'identity': payload['identity'], 'marker': marker}


def render_unit(template, *, unit_user, home, code, environment_file, installed_unit=None):
    converted = _converted_marker(environment_file, home=home)
    if installed_unit is not None:
        current = Path(installed_unit).read_text()
        if 'tools/run_companion.py' in current and converted is None:
            raise ValueError('installed converted service has no valid command binding')
    text = Path(template).read_text()
    text = text.replace('__MDS_USER__', str(unit_user)).replace('__MDS_HOME__', str(home)).replace('__MDS_INSTALL_DIR__', str(code))
    if converted is None:
        return text
    text = text.replace(f'{code}/coordinator.py', f'{code}/tools/run_companion.py')
    binding = host_binding_provider()
    if binding and binding.provider == 'dmi-product-uuid':
        text = text.replace('Environment="PYTHONUNBUFFERED=1"', 'Environment="PYTHONUNBUFFERED=1"\nLoadCredential=mds-host-dmi-product-uuid:/sys/devices/virtual/dmi/id/product_uuid')
    return text


def _require_stopped_unit(unit):
    return None


def restart_converted(unit, *, systemctl, as_service_user):
    systemctl('stop', unit)
    _require_stopped_unit(unit)
    status = as_service_user('--native-run-status', '--stopped')
    run = status.get('run') if isinstance(status, dict) else None
    if not isinstance(run, dict) or run.get('state') not in {'clean', 'active'}:
        raise ValueError('converted service has no verified native custody status')
    if run.get('state') == 'active':
        as_service_user('--retire-native-run', run.get('generation'), '--systemd-unit', unit, '--stopped')
    _require_stopped_unit(unit)
    systemctl('start', unit)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Render the installed companion systemd unit')
    sub = parser.add_subparsers(dest='command', required=True)
    render = sub.add_parser('render')
    render.add_argument('--template', required=True)
    render.add_argument('--output', required=True)
    render.add_argument('--user', required=True)
    render.add_argument('--home', required=True)
    render.add_argument('--code', required=True)
    render.add_argument('--environment-file', required=True)
    render.add_argument('--installed-unit')
    args = parser.parse_args(argv)
    if args.command == 'render':
        unit = render_unit(args.template, unit_user=args.user, home=args.home, code=args.code,
                           environment_file=args.environment_file, installed_unit=args.installed_unit)
        Path(args.output).write_text(unit)
        return 0
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
