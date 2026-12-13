"""Stop and verify one managed simulator before completing a host lifecycle action."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory

from docker.types import Mount

from src.project_data.container_boundary import _require_exited
from src.project_data.container_host import launch_binding, stopped_evidence
from src.project_data.sitl_setup import _FULL_ID, _IMAGE_ID, _POLICIES, _SETUP, read_setup, write_json
from src.project_data.sitl_slot import _directory, prepare_slot


_VERSION = 'io.mds.sitl.slot-version'
_HW_ID = 'io.mds.sitl.hw-id'
_RESTART = 'io.mds.sitl.restart-policy'
_LAUNCH_MOUNT = '/run/mds-container'
_PROOF_MOUNT = '/run/mds-proof'
_IDENTITY = '/etc/mds/node_identity.json'
_NO_POLICY = {'Name': 'no'}
_ZERO_TIME = '0001-01-01T00:00:00Z'


def _managed_labels(attrs):
    labels = (attrs.get('Config') or {}).get('Labels') or {}
    if not any(key in labels for key in (_VERSION, _HW_ID, _RESTART)):
        return None
    hw_id, policy = labels.get(_HW_ID), labels.get(_RESTART)
    if (labels.get(_VERSION) != '1' or not isinstance(hw_id, str)
            or not re.fullmatch(r'[1-9][0-9]*', hw_id) or not isinstance(policy, str) or policy not in _POLICIES):
        raise ValueError('Invalid managed SITL slot or restart policy label')
    return int(hw_id), policy


@contextmanager
def slot_maintenance_lock(runtime_root, hw_id):
    """Use one host-only flock alongside the prepared, persistent slot manifest."""
    if type(hw_id) is not int or hw_id <= 0:
        raise ValueError('Expected a positive managed SITL slot')
    slot_dir = Path(runtime_root) / str(hw_id)
    try:
        _directory(slot_dir)
    except FileNotFoundError as exc:
        raise ValueError('The managed SITL slot is not prepared') from exc
    fd = os.open(slot_dir / '.lifecycle.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_mode & 0o077:
            raise ValueError('Invalid host lifecycle lock for the managed SITL slot')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('The managed SITL slot is busy with another host operation') from exc
        yield slot_dir
    finally:
        os.close(fd)


def _host_launch_file(directory, name='launch.json'):
    try:
        parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            parent_info = os.fstat(parent)
            if parent_info.st_uid != os.geteuid() or parent_info.st_mode & 0o022:
                raise ValueError('Untrusted launch directory')
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(fd)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or info.st_nlink != 1 or info.st_mode & 0o022):
                    raise ValueError('Untrusted launch file')
                content = stream.read(4097)
        finally:
            os.close(parent)
        if len(content) > 4096:
            raise ValueError('Launch binding is too large')
        return json.loads(content)
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError('Cannot read the host launch binding for this managed simulator') from exc


def _verify_target(target, cid, labels, engine, slot, readonly_sources, readonly_mounts):
    attrs = target.attrs
    if target.id != cid or attrs.get('Id') != cid or _managed_labels(attrs) != labels:
        raise ValueError('The exact managed simulator or slot labels changed')
    if attrs.get('HostConfig', {}).get('AutoRemove') is not False:
        raise ValueError('Managed simulators require auto-removal disabled')
    binding = launch_binding(attrs, engine, slot, readonly_sources=readonly_sources, readonly_mounts=readonly_mounts)
    launch = next(mount for mount in attrs['Mounts'] if mount['Destination'] == _LAUNCH_MOUNT)
    record = _host_launch_file(launch['Source'])
    if not isinstance(record, dict) or type(record.get('version')) is not int or record != binding:
        raise ValueError('The stored host launch binding does not match the exact managed simulator')


def _target_setup(target, engine, slot, slot_dir, policy):
    setup = read_setup(slot_dir, dict(version=1, node_uuid=slot['identity']['node_uuid'], engine_id=engine),
                       allow_missing=True)
    if setup is not None:
        launch = setup['launch']
        attrs = target.attrs
        folder = next((row.get('Source') for row in attrs.get('Mounts') or []
                       if row.get('Destination') == _LAUNCH_MOUNT), None)
        if (launch is None or launch.get('container_id') != target.id or attrs.get('Name') != f"/{setup['name']}"
                or launch['policy'] != policy or attrs.get('Image') != launch['image']
                or folder != str(slot_dir / launch['folder'])):
            raise ValueError('The host setup receipt does not match the exact managed simulator')
    return setup


def _require_stopped(state, never_started):
    if not never_started:
        _require_exited(state)
    elif (state.get('Status') != 'created' or type(state.get('Pid')) is not int or state['Pid'] != 0
          or any(state.get(key) is not False for key in ('Running', 'Restarting', 'Paused', 'Dead'))
          or any(state.get(key) != _ZERO_TIME for key in ('StartedAt', 'FinishedAt'))):
        raise ValueError('Docker could not confirm the exact simulator never started')


def _base_dir(attrs):
    entries = attrs.get('Config', {}).get('Env') or []
    configured = [entry.partition('=')[2] for entry in entries if entry.startswith('MDS_BASE_DIR=')]
    if len(configured) > 1:
        raise ValueError('The managed simulator has ambiguous installed software paths')
    value = configured[0] if configured else '/root/mavsdk_drone_show'
    path = Path(value)
    if not path.is_absolute() or path == Path(path.anchor) or str(path) != value or '..' in path.parts:
        raise ValueError('The managed simulator has an invalid installed software path')
    return path


def _worker(client, image, base, slot, args, mounts, proof_dir=None):
    mounts = [mount for mount in mounts if mount['Target'] in (_IDENTITY, slot['data_root'], str(base))]
    if proof_dir is not None:
        mounts = [*mounts, Mount(_PROOF_MOUNT, str(proof_dir), type='bind', read_only=True)]
    worker = client.containers.create(
        image=image, entrypoint=str(base / 'venv/bin/python'),
        command=[str(base / 'tools/mds_companion_data.py'), *args, '--stopped'],
        environment={'MDS_MODE': 'sitl', 'MDS_HW_ID': str(slot['identity']['hw_id']),
                     'MDS_DATA_ROOT': slot['data_root'], 'MDS_NODE_IDENTITY_FILE': _IDENTITY,
                     'MDS_LOCAL_ENV_FILE': '/run/mds-managed-maintenance-no-local.env'},
        user='0:0', network_mode='none', mem_limit='256m', pids_limit=48, mounts=mounts,
    )
    try:
        worker.start()
        report = worker.wait(timeout=25)
        if report.get('Error') or report.get('StatusCode') != 0:
            detail = worker.logs(stdout=False, stderr=True, tail=20).decode(errors='replace').strip()
            raise ValueError(f'Managed SITL data maintenance failed: {detail or report}')
        try:
            return json.loads(worker.logs(stdout=True, stderr=False))
        except (ValueError, RecursionError) as exc:
            raise ValueError('Managed SITL data maintenance returned invalid JSON') from exc
    finally:
        worker.remove(force=True)


def managed_slot_action(client, container, action, *, runtime_root, code_root, readonly_sources=(), progress=None):
    """Return False for legacy containers so the existing caller retains its lifecycle."""
    labels = _managed_labels(container.attrs)
    if labels is None:
        return False
    if action not in ('restart', 'stop', 'remove'):
        raise ValueError('Unsupported managed SITL lifecycle action')
    cid = container.id
    if not isinstance(cid, str) or not _FULL_ID.fullmatch(cid):
        raise ValueError('Managed SITL operations require the full Docker container ID')
    hw_id, policy = labels
    with slot_maintenance_lock(runtime_root, hw_id) as slot_dir:
        slot = prepare_slot(runtime_root, hw_id=hw_id, code_root=code_root)
        return managed_slot_action_locked(client, container, action, slot=slot, slot_dir=slot_dir,
                                          readonly_sources=readonly_sources, progress=progress)


def managed_slot_action_locked(client, container, action, *, slot, slot_dir, readonly_sources=(), progress=None):
    """Run the inspected lifecycle under the slot flock already held by the caller."""
    labels = _managed_labels(container.attrs)
    if labels is None or labels[0] != slot['identity']['hw_id']:
        raise ValueError('The exact managed simulator no longer belongs to this slot')
    if action not in ('restart', 'stop', 'remove'):
        raise ValueError('Unsupported managed SITL lifecycle action')
    cid = container.id
    if not isinstance(cid, str) or not _FULL_ID.fullmatch(cid):
        raise ValueError('Managed SITL operations require the full Docker container ID')
    _, policy = labels
    report = progress or (lambda _stage: None)
    target = client.containers.get(cid)
    engine = client.info()['ID']
    setup = _target_setup(target, engine, slot, slot_dir, policy)
    launch = setup['launch'] if setup is not None else None
    readonly_mounts = launch.get('readonly_mounts') if launch is not None else None
    _verify_target(target, cid, labels, engine, slot, readonly_sources, readonly_mounts)
    image = target.attrs.get('Image')
    if not isinstance(image, str) or not _IMAGE_ID.fullmatch(image):
        raise ValueError('The managed simulator has no pinned maintenance image')
    base = _base_dir(target.attrs)
    mounts = [Mount(row['Destination'], row['Source'], type='bind', read_only=not row['RW'])
              for row in target.attrs['Mounts'] if row['Destination'] != _LAUNCH_MOUNT]
    report('Stopping')
    target.update(restart_policy=_NO_POLICY.copy())
    state = target.attrs.get('State') or {}
    if state.get('Running') or state.get('Restarting'):
        target.stop(timeout=10)
    if target.wait(condition='not-running', timeout=20).get('Error'):
        raise ValueError('Docker could not confirm the managed simulator stopped')
    target.reload()
    _verify_target(target, cid, labels, client.info()['ID'], slot, readonly_sources, readonly_mounts)
    state = target.attrs.get('State') or {}
    never_started = (action == 'remove' and launch is not None and launch['phase'] in ('bound', 'starting', 'retired')
                     and state.get('Status') == 'created')
    _require_stopped(state, never_started)
    finished_at = state['FinishedAt']
    policy_after_stop = target.attrs['HostConfig'].get('RestartPolicy') or {}
    if policy_after_stop.get('Name') not in ('', 'no'):
        raise ValueError('Managed SITL automatic restart is still enabled')

    report('Checking saved state for')
    response = _worker(client, image, base, slot, ['--native-run-status'], mounts)
    run = response.get('run') if isinstance(response, dict) and response.get('status') == 'native_run' else None
    if not isinstance(run, dict) or run.get('state') not in ('active', 'clean'):
        raise ValueError('The stopped simulator returned no native run status')
    if run['state'] == 'active':
        if never_started:
            raise ValueError('A simulator that never started cannot retire an active native generation')
        report('Releasing previous run for')
        generation = run.get('generation')
        proof = stopped_evidence(target.attrs, engine, slot, generation, readonly_sources=readonly_sources,
                                 readonly_mounts=readonly_mounts)
        with TemporaryDirectory(prefix='.stop-proof-', dir=slot_dir) as temporary:
            proof_dir = Path(temporary)
            (proof_dir / 'stopped.json').write_text(json.dumps(proof))
            reply = _worker(client, image, base, slot, ['--retire-native-run', generation, '--container-evidence',
                                                        _PROOF_MOUNT + '/stopped.json'], mounts, proof_dir)
        if (not isinstance(reply, dict) or reply.get('status') != 'retired'
                or reply.get('generation') != generation or reply.get('method') != 'docker-private-pid-exited'):
            raise ValueError('The exact stopped simulator generation was not retired')

    target.reload()
    _verify_target(target, cid, labels, client.info()['ID'], slot, readonly_sources, readonly_mounts)
    state = target.attrs.get('State') or {}
    _require_stopped(state, never_started)
    final_restart = target.attrs['HostConfig'].get('RestartPolicy') or {}
    if state['FinishedAt'] != finished_at or final_restart.get('Name') not in ('', 'no'):
        raise ValueError('The managed simulator changed after stopped verification')
    if action == 'restart':
        report('Starting')
        target.update(restart_policy={'Name': policy})
        target.start()
    elif action == 'remove':
        if launch is not None:
            launch['phase'] = 'retired'
            write_json(slot_dir / _SETUP, setup)
        report('Removing')
        target.remove(force=False)
    return True
