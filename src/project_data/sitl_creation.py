"""Prepare and create one Docker-backed simulator under its persistent host slot lock."""

from copy import deepcopy
import fcntl
import hashlib
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from docker.errors import APIError, NotFound
from docker.types import Mount

from src.project_data.container_host import launch_binding
from .contracts import canonical_bytes
from src.project_data.sitl_lifecycle import (
    _IDENTITY, _LAUNCH_MOUNT,
    _base_dir, _host_launch_file, _managed_labels, _worker, slot_maintenance_lock,
)
from src.project_data.sitl_slot import _directory, _read_slot, _sync, prepare_slot
from .sitl_lifecycle import managed_slot_action_locked
from .sitl_setup import _FULL_ID, _IMAGE_ID, _POLICIES, _SETUP, read_setup, write_json
from .sitl_spawn import spawn_record, validate_spawn


_LAUNCH_FILE = f'{_LAUNCH_MOUNT}/launch.json'
_NO_LOCAL_ENV = '/run/mds-managed-maintenance-no-local.env'
_HOST_OVERRIDES = {'MDS_SWARM_RUNTIME_ASSIGNMENT_PATH', 'MDS_PX4_PARAMETER_METADATA_CACHE_DIR'}


class ReplacementRequired(ValueError):
    """The caller must explicitly authorize this exact existing replacement scope."""

    def __init__(self, expected_id, message):
        super().__init__(message)
        self.expected_id = expected_id


def _find(client, container):
    try:
        return client.containers.get(container)
    except NotFound:
        return None


def _prepare_new_slot(root, hw_id, code_root, existing, engine, name):
    """Publish fresh authority with the new identity and empty data directory."""
    if (type(hw_id) is not int or hw_id <= 0 or not root.is_absolute() or root.resolve() != root
            or root in (Path(root.anchor), Path.home()) or root.is_relative_to(code_root)
            or code_root.is_relative_to(root)):
        raise ValueError('Expected a dedicated absolute simulator runtime root and positive hardware ID')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _directory(root)
    slot_dir = root / str(hw_id)
    lock = os.open(root / '.slots.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.path.lexists(slot_dir):
            return
        if existing is not None:
            raise ValueError('The existing simulator requires stopped conversion')
        with TemporaryDirectory(prefix='.managed-slot-', dir=root) as scratch:
            staged_slot = prepare_slot(scratch, hw_id=hw_id, code_root=code_root)
            staged_dir = Path(scratch) / str(hw_id)
            write_json(staged_dir / _SETUP, dict(version=1, node_uuid=staged_slot['identity']['node_uuid'],
                        engine_id=engine, name=name, state='pending', launch=None))
            os.rename(staged_dir, slot_dir)
            _sync(root)
    finally:
        os.close(lock)


def _options(create_kwargs, hw_id, readonly_sources):
    options = deepcopy(create_kwargs)
    if 'image' in options:
        raise ValueError('Specify the managed simulator image once')
    policy = options.get('restart_policy') or {'Name': 'no'}
    if policy.get('Name') not in _POLICIES or policy.get('MaximumRetryCount', 0) != 0:
        raise ValueError('Unsupported managed simulator restart policy')
    if (any(options.get(key) for key in ('volumes', 'volumes_from', 'privileged', 'devices', 'device_requests', 'cap_add'))
            or options.get('pid_mode') not in (None, '', 'private')
            or any(str(options.get(key, '')).startswith(('host', 'container:'))
                   for key in ('ipc_mode', 'network_mode', 'uts_mode', 'userns_mode', 'cgroupns'))):
        raise ValueError('Managed simulator creation requires private namespaces and explicit bind mounts')
    mounts = options.pop('mounts', []) or []
    if any(mount.get('Type') != 'bind' or mount.get('ReadOnly') is not True
           or mount.get('Source') not in readonly_sources
           or mount.get('Target') in (_IDENTITY, _LAUNCH_MOUNT) for mount in mounts):
        raise ValueError('Managed simulator has an unexpected host mount')
    environment = options.pop('environment', {}) or {}
    if isinstance(environment, (list, tuple)):
        environment = dict((item.partition('=')[0], item.partition('=')[2] if '=' in item else None)
                           for item in environment)
    environment = {key: value for key, value in environment.items() if key not in _HOST_OVERRIDES}
    environment.update(MDS_MODE='sitl', MDS_HW_ID=str(hw_id), MDS_NODE_IDENTITY_FILE=_IDENTITY,
                       MDS_CONTAINER_LAUNCH_FILE=_LAUNCH_FILE, MDS_LOCAL_ENV_FILE=_NO_LOCAL_ENV)
    labels = dict(options.pop('labels', {}) or {})
    labels.update({'io.mds.sitl.slot-version': '1', 'io.mds.sitl.hw-id': str(hw_id),
                   'io.mds.sitl.restart-policy': policy['Name']})
    options.update(user='0:0', privileged=False, auto_remove=False, labels=labels, environment=environment,
                   restart_policy={'Name': policy['Name']})
    return options, mounts, policy['Name']


def _observed_launch(client, target, setup, slot, slot_dir, readonly_sources):
    attempt = setup['launch']
    folder = slot_dir / attempt['folder']
    _directory(folder)
    if (client.info().get('ID') != setup['engine_id'] or target.attrs.get('Image') != attempt['image']
            or target.attrs.get('Name') != '/' + setup['name']
            or _managed_labels(target.attrs) != (slot['identity']['hw_id'], attempt['policy'])
            or target.attrs.get('HostConfig', {}).get('AutoRemove') is not False):
        raise ValueError('The Docker container does not match the recorded managed creation')
    environment = dict(item.split('=', 1) for item in target.attrs['Config'].get('Env', []) if '=' in item)
    expected_env = dict(MDS_CONTAINER_LAUNCH_FILE=_LAUNCH_FILE, MDS_NODE_IDENTITY_FILE=_IDENTITY,
                        MDS_DATA_ROOT=slot['data_root'], MDS_MODE='sitl', MDS_HW_ID=str(slot['identity']['hw_id']),
                        MDS_LOCAL_ENV_FILE=_NO_LOCAL_ENV)
    if any(environment.get(key) != value for key, value in expected_env.items()) or _HOST_OVERRIDES & environment.keys():
        raise ValueError('The Docker container does not use the installed managed entry binding')
    binding = launch_binding(target.attrs, setup['engine_id'], slot, readonly_sources=readonly_sources,
                             readonly_mounts=attempt.get('readonly_mounts'))
    mount = next(row for row in target.attrs['Mounts'] if row['Destination'] == _LAUNCH_MOUNT)
    if (binding['container_id'] != target.id or mount['Source'] != str(folder)
            or attempt.get('container_id') not in (None, target.id)):
        raise ValueError('The Docker container does not match the recorded managed creation')
    return folder, binding


def _finish_creation(client, target, setup, slot, slot_dir, readonly_sources, report_progress):
    attempt = setup['launch']
    folder, binding = _observed_launch(client, target, setup, slot, slot_dir, readonly_sources)
    spawn = spawn_record(attempt['spawn'], binding, slot['identity']) if 'spawn' in attempt else None
    if attempt['phase'] == 'creating':
        if target.attrs['State']['Status'] != 'created':
            raise ValueError('The outcome of managed simulator creation remains unresolved')
        if os.path.lexists(folder / 'launch.json'):
            if _host_launch_file(folder) != binding:
                raise ValueError('The saved launch proof differs from the exact Docker container')
        else:
            write_json(folder / 'launch.json', binding)
        if spawn is not None and not os.path.lexists(folder / 'spawn.json'):
            write_json(folder / 'spawn.json', spawn)
        attempt.update(phase='bound', container_id=target.id)
        write_json(slot_dir / _SETUP, setup)
    if _host_launch_file(folder) != binding:
        raise ValueError('The saved launch proof differs from the exact Docker container')
    if spawn is not None and _host_launch_file(folder, 'spawn.json') != spawn:
        raise ValueError('The saved spawn proof differs from the exact Docker container')
    if attempt['phase'] == 'bound':
        if target.attrs['State']['Status'] != 'created':
            raise ValueError('The outcome of managed simulator startup remains unresolved')
        attempt['phase'] = 'starting'
        write_json(slot_dir / _SETUP, setup)
        report_progress('Starting')
        target.start()
        target = client.containers.get(target.id)
        _observed_launch(client, target, setup, slot, slot_dir, readonly_sources)
    if target.attrs['State'].get('Status') != 'running' or target.attrs['State'].get('Running') is not True:
        raise ValueError('The outcome of managed simulator startup remains unresolved')
    attempt['phase'] = 'started'
    write_json(slot_dir / _SETUP, setup)
    report_progress('Running')
    return target


def _prepare_spawn(setup, slot_dir, placement, *, request, replace_id, predecessor_present):
    pending = setup.get('pending_spawn')
    if pending is not None and pending['request_sha256'] != request:
        if replace_id is None and pending['replace_id'] is not None and not predecessor_present:
            raise ReplacementRequired(pending['replace_id'], 'Resume the reviewed simulator replacement')
        raise ValueError('The pending simulator spawn has different inputs; review the original attempt')
    if pending is not None and not predecessor_present:
        return pending
    if placement is None:
        if pending is not None:
            raise ValueError('Recheck the reviewed simulator spawn before replacing it')
        return None
    new_review = pending is None
    try:
        with placement() as review:
            if pending is not None:
                if pending['pin'] != review['pin']:
                    setup.pop('pending_spawn')
                    write_json(slot_dir / _SETUP, setup)
                    raise ValueError('Station placement changed before replacement; review the current placement and retry')
            else:
                pending = dict(review, request_sha256=request, replace_id=replace_id)
                validate_spawn(pending['pose'])
                setup['pending_spawn'] = pending
                write_json(slot_dir / _SETUP, setup)
    except Exception:
        if new_review and 'pending_spawn' in setup:
            setup.pop('pending_spawn')
            write_json(slot_dir / _SETUP, setup)
        raise
    return pending


def create_managed_slot(client, *, runtime_root, hw_id, code_root, image, create_kwargs,
                        replace_id=None, readonly_sources=(), progress=None, placement=None):
    """Create and start one prepared slot. Only the exact prior ID can be replaced."""
    root, code = Path(runtime_root), Path(code_root).resolve()
    report_progress = progress or (lambda _stage: None)
    options, mounts, policy = _options(create_kwargs, hw_id, readonly_sources)
    name = options.get('name')
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]+', name):
        raise ValueError('Managed simulator creation requires an explicit Docker name')
    if replace_id is not None and (not isinstance(replace_id, str) or not _FULL_ID.fullmatch(replace_id)):
        raise ValueError('Replacement requires the exact prior managed simulator ID')
    engine = client.info()['ID']
    pinned = client.images.get(image).id
    if not isinstance(pinned, str) or not _IMAGE_ID.fullmatch(pinned):
        raise ValueError('Managed simulator creation requires a pinned local image')
    existing = _find(client, name)
    if existing is not None and _managed_labels(existing.attrs) is None:
        raise ValueError('The existing simulator requires stopped conversion')
    if replace_id is not None and not (root / str(hw_id)).is_dir():
        raise ValueError('Replacement requires the exact prior prepared simulator slot')
    _prepare_new_slot(root, hw_id, code, existing, engine, name)

    with slot_maintenance_lock(root, hw_id) as slot_dir:
        slot = _read_slot(slot_dir, hw_id)
        expected = dict(version=1, node_uuid=slot['identity']['node_uuid'], engine_id=engine, name=name)
        setup = read_setup(slot_dir, expected)
        readonly_mounts = [[mount['Source'], mount['Target']] for mount in mounts]
        env = options['environment']
        env['MDS_DATA_ROOT'] = slot['data_root']
        mounts.extend([Mount(_IDENTITY, slot['identity_file'], type='bind', read_only=True),
                       Mount(slot['data_root'], slot['data_root'], type='bind')])
        request_sha256 = hashlib.sha256(canonical_bytes(dict(image=pinned, options=options,
                                                             mounts=mounts, replace_id=replace_id))).hexdigest()
        base = _base_dir({'Config': {'Env': [f'{key}={value}' for key, value in env.items()]}})
        existing = _find(client, name)
        attempt = setup['launch']
        replacing_bound = (attempt is not None and replace_id is not None and attempt['container_id'] == replace_id
                           and existing is not None and existing.id == replace_id)
        if attempt is not None and attempt['phase'] not in ('started', 'retired') and not replacing_bound:
            if existing is None or attempt['image'] != pinned or attempt['policy'] != policy:
                raise ValueError('The outcome of managed simulator creation remains unresolved')
            if replace_id != attempt.get('replace_id'):
                if replace_id is None:
                    raise ReplacementRequired(attempt['replace_id'],
                                              'Resolve the pending managed simulator creation before replacing it')
                raise ValueError('Resolve the pending managed simulator creation before replacing it')
            if attempt['request_sha256'] != request_sha256:
                raise ValueError('The pending simulator creation has different inputs; review the original attempt')
            if placement is not None and 'spawn' not in attempt:
                raise ValueError('The pending simulator creation has no saved placement; verify and remove it first')
            if attempt.get('container_id') is not None:
                candidate = _find(client, attempt['container_id'])
                if candidate is None or candidate.id != existing.id:
                    raise ValueError('The outcome of managed simulator creation remains unresolved')
                existing = candidate
            return _finish_creation(client, existing, setup, slot, slot_dir, readonly_sources, report_progress)

        if existing is not None:
            if _managed_labels(existing.attrs) is None or attempt is None:
                raise ValueError('The existing simulator requires stopped conversion')
            if existing.id != attempt['container_id']:
                raise ValueError('Replacement requires the exact prior managed simulator ID')
            if replace_id is None:
                raise ReplacementRequired(existing.id, 'A simulator already exists at this slot')
            if existing.id != replace_id:
                raise ValueError('Replacement requires the exact prior managed simulator ID')
        elif replace_id is not None and (attempt is None or attempt['container_id'] != replace_id):
            raise ValueError('Replacement requires the exact prior managed simulator ID')
        pending = _prepare_spawn(setup, slot_dir, placement, request=request_sha256, replace_id=replace_id,
                                 predecessor_present=existing is not None)
        if existing is not None:
            report_progress('Replacing')
            managed_slot_action_locked(client, existing, 'remove', slot=slot, slot_dir=slot_dir,
                                       readonly_sources=readonly_sources)
            setup = read_setup(slot_dir, expected)
            attempt = setup['launch']
        if attempt is not None and _find(client, attempt['container_id']) is not None:
            raise ValueError('The exact prior managed simulator still exists')

        if setup['state'] == 'pending':
            report_progress('Preparing')
            report = _worker(client, pinned, base, slot, ['--fresh'], mounts)
            if not isinstance(report, dict) or report.get('status') != 'prepared':
                raise ValueError('The new managed simulator storage was not prepared')
            setup['state'] = 'prepared'
            write_json(slot_dir / _SETUP, setup)
        else:
            report_progress('Checking saved state for')
            report = _worker(client, pinned, base, slot, ['--native-run-status'], mounts)
            run = report.get('run') if isinstance(report, dict) and report.get('status') == 'native_run' else None
            if not isinstance(run, dict) or run.get('state') != 'clean':
                raise ValueError('Missing or active native custody requires recovery before managed simulator creation')

        folder = slot_dir / ('launch-' + uuid4().hex)
        folder.mkdir(mode=0o700)
        setup['launch'] = dict(folder=folder.name, image=pinned, policy=policy, phase='creating',
                               container_id=None, replace_id=replace_id, request_sha256=request_sha256,
                               readonly_mounts=readonly_mounts)
        setup.pop('pending_spawn', None)
        if pending is not None:
            setup['launch']['spawn'] = pending['pose']
        write_json(slot_dir / _SETUP, setup)
        report_progress('Creating')
        try:
            target = client.containers.create(image=pinned, **options,
                        mounts=[*mounts, Mount(_LAUNCH_MOUNT, str(folder), type='bind', read_only=True)])
        except APIError as exc:
            if (getattr(exc.response, 'status_code', None) == 400 and _find(client, name) is None
                    and client.info().get('ID') == engine):
                setup['launch'] = attempt
                write_json(slot_dir / _SETUP, setup)
            raise
        return _finish_creation(client, target, setup, slot, slot_dir, readonly_sources, report_progress)
