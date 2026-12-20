#!/usr/bin/env python3
"""Maintain prepared companion data while the native service is stopped."""
import argparse
import asyncio
import json
from pathlib import Path
import sys

CODE_ROOT = Path(__file__).resolve().parents[1]
if str(CODE_ROOT) not in sys.path:
    sys.path.insert(0, str(CODE_ROOT))

from src.companion_service import _installed_paths
from src.project_data.companion_commands import locked_command_storage, prepare_command_storage, retire_command_storage
from src.project_data.native_run import RunCustody
from src.settings.identity import load_node_identity, require_installed_identity
from src.enrollment_endpoints import EndpointIdentity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--fresh', action='store_true', help='Prepare a new installation with no previous command state')
    source.add_argument('--source-assignment', type=Path, help='Old effective assignment path; preserves sibling command history')
    source.add_argument('--retire-native-run', metavar='GENERATION', help='Verify and retire this exact stopped native run')
    source.add_argument('--native-run-status', action='store_true', help='Read verified native custody without changing history')
    source.add_argument('--rebind-configuration', metavar='INTENT', help='Install one exact reviewed station configuration scope')
    source.add_argument('--restore-configuration', metavar='INTENT', help='Restore the verified cache retained before this intent')
    boundary = parser.add_mutually_exclusive_group()
    boundary.add_argument('--systemd-unit', help='Canonical installed service name for stopped retirement')
    boundary.add_argument('--container-evidence', help='Read-only exact-container stop proof from the host')
    parser.add_argument('--stopped', action='store_true', required=True,
                        help='Confirm the old service and children are stopped and restart is inhibited')
    arguments = parser.parse_args()
    retiring = arguments.retire_native_run is not None
    target = arguments.systemd_unit if arguments.systemd_unit is not None else arguments.container_evidence
    if retiring != (target is not None):
        parser.error('--retire-native-run requires one --systemd-unit or --container-evidence')
    if retiring and (not arguments.retire_native_run.strip() or not target.strip()):
        parser.error('Retirement generation and boundary cannot be empty')
    try:
        identity = load_node_identity()
        if identity is None:
            raise ValueError('Installed node identity is missing; resume companion setup')
        require_installed_identity(EndpointIdentity.model_validate({'node_uuid': identity.get('node_uuid'),
            'hw_id': str(identity.get('hw_id')), 'runtime_mode': identity.get('runtime_mode')}))
        if retiring:
            print('Checking stopped native run', file=sys.stderr)
            result = retire_command_storage(_installed_paths(), identity=identity, code_root=CODE_ROOT,
                generation=arguments.retire_native_run, systemd_unit=arguments.systemd_unit,
                container_evidence=arguments.container_evidence, stopped=arguments.stopped)
        elif arguments.rebind_configuration or arguments.restore_configuration:
            from src.project_data.companion_pairing import rebind_configuration, restore_configuration

            paths = _installed_paths()
            if arguments.rebind_configuration:
                result = asyncio.run(rebind_configuration(paths, identity=identity, code_root=CODE_ROOT,
                                                          intent_id=arguments.rebind_configuration))
            else:
                result = restore_configuration(paths, identity=identity, code_root=CODE_ROOT,
                                               intent_id=arguments.restore_configuration)
        elif arguments.native_run_status:
            with locked_command_storage(_installed_paths(), identity=identity, code_root=CODE_ROOT) as binding:
                result = {'status': 'native_run', 'run': RunCustody(binding.history).status()}
        else:
            target = prepare_command_storage(_installed_paths(), identity=identity, code_root=CODE_ROOT,
                fresh=arguments.fresh, source_assignment=arguments.source_assignment, stopped=arguments.stopped)
            result = {'status': 'prepared', 'assignment_path': str(target)}
        print(json.dumps(result))
        return 0
    except Exception as exc:
        print(f'Companion data maintenance failed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
