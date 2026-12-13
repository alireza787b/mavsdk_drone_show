"""Bind native custody to one host-managed Docker container and private PID namespace."""

from datetime import datetime
import json
import os
from pathlib import Path
import re
import stat
from uuid import UUID

from . import host_instance


_LIMIT = 4096
_KIND = 'docker-private-pid'
_FULL_ID = re.compile(r'[0-9a-f]{64}')
_ENGINE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9:.-]{0,127}')
_FINISHED_AT = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})')


def _read_proc(path):
    return Path(path).read_text()


def _pid_namespace(pid):
    info = os.stat(f'/proc/{pid}/ns/pid')
    return info.st_dev, info.st_ino


def _uuid(value):
    try:
        parsed = UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError('Missing or malformed container custody UUID') from exc
    if not parsed.int or str(parsed) != value:
        raise ValueError('Missing or malformed container custody UUID')
    return value


def _data_root(value):
    path = Path(value)
    if (not path.is_absolute() or path == Path(path.anchor) or path != path.resolve()
            or not path.is_dir()):
        raise ValueError('Container custody requires the canonical slot data directory')
    return str(path)


def read_container_host_file(path) -> dict:
    """Read a bounded JSON object from the host's read-only directory bind."""
    path = Path(path)
    if not path.is_absolute():
        raise ValueError('Container binding requires an absolute host file path')
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if not os.fstatvfs(parent).f_flag & os.ST_RDONLY:
            raise ValueError('Container binding directory must be mounted read-only')
        fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode) or not os.fstatvfs(fd).f_flag & os.ST_RDONLY:
                raise ValueError('Container binding must be a regular read-only host file')
            content = stream.read(_LIMIT + 1)
    finally:
        os.close(parent)
    if len(content) > _LIMIT:
        raise ValueError('Container binding exceeds the host file size limit')
    try:
        data = json.loads(content.decode('utf-8'))
    except (ValueError, RecursionError) as exc:
        raise ValueError('Container binding is not valid JSON') from exc
    if not isinstance(data, dict):
        raise ValueError('Container binding must contain a JSON object')
    return data


def _binding(record, identity, root):
    if not isinstance(record, dict) or type(record.get('version')) is not int or record['version'] != 1:
        raise ValueError('Container binding format is missing or unsupported')
    node_uuid = _uuid(identity.get('node_uuid'))
    if (identity.get('runtime_mode') != 'sitl' or record.get('node_uuid') != node_uuid
            or record.get('data_root') != root):
        raise ValueError('Container binding belongs to a different SITL installation')
    engine, container = record.get('engine_id'), record.get('container_id')
    if not isinstance(engine, str) or not _ENGINE_ID.fullmatch(engine):
        raise ValueError('Container binding has no valid local Docker engine identity')
    if not isinstance(container, str) or not _FULL_ID.fullmatch(container) or container == '0' * 64:
        raise ValueError('Container binding requires the full Docker container ID')
    binding = dict(version=1, engine_id=engine, container_id=container, node_uuid=node_uuid, data_root=root)
    if 'host_identity_provider' in record:
        provider = record['host_identity_provider']
        if not isinstance(provider, str) or provider not in host_instance._KERNEL_FILES:
            raise ValueError('Unknown simulator host identity provider')
        binding['host_identity_provider'] = provider
    return binding


def _boot_id():
    return _uuid(_read_proc('/proc/sys/kernel/random/boot_id').strip())


def _init_start_ticks():
    comm, _, fields = _read_proc('/proc/1/stat').rpartition(') ')
    fields = fields.split()
    # The first token after comm is field 3. The start time is field 22.
    if not comm.startswith('1 (') or len(fields) <= 19 or not fields[19].isascii() or not fields[19].isdigit():
        raise ValueError('Cannot read the start time of namespace PID 1')
    ticks = int(fields[19])
    if ticks <= 0:
        raise ValueError('Cannot read the start time of namespace PID 1')
    return ticks


def capture_container_boundary(identity, data_root, launch_file=None) -> dict | None:
    """Capture the host binding before a managed SITL entry admits native work."""
    if launch_file is None:
        launch_file = os.environ.get('MDS_CONTAINER_LAUNCH_FILE')
    if launch_file is None:
        return None
    root = _data_root(data_root)
    if Path(launch_file).resolve().is_relative_to(root):
        raise ValueError('Container launch proof must be outside the slot data directory')
    binding = _binding(read_container_host_file(launch_file), identity, root)
    device, inode = _pid_namespace('self')
    if device <= 0 or inode <= 0 or (device, inode) != _pid_namespace('1'):
        raise ValueError('The entry and PID 1 do not share the expected PID namespace')
    boundary = dict(binding, kind=_KIND, boot_id=_boot_id(), pid_ns_dev=device, pid_ns_ino=inode,
                    init_start_ticks=_init_start_ticks())
    if instance := host_instance.read_container_instance(binding.get('host_identity_provider')):
        boundary['host_instance'] = instance
    return boundary


def _require_exited(state):
    if (not isinstance(state, dict) or state.get('Status') != 'exited'
            or type(state.get('Pid')) is not int or state['Pid'] != 0
            or any(state.get(key) is not False for key in ('Running', 'Restarting', 'Paused'))):
        raise ValueError('The exact Docker container has not exited')
    value = state.get('FinishedAt')
    if not isinstance(value, str) or not _FINISHED_AT.fullmatch(value):
        raise ValueError('The Docker container has no valid completion time')
    finished = datetime.fromisoformat(value)
    if finished.year == 1:
        raise ValueError('The Docker container has no valid completion time')


def verify_stopped_container(boundary, evidence, identity, data_root) -> str:
    """Verify trusted host proof under the slot lock before the caller's generation CAS."""
    root = _data_root(data_root)
    binding = _binding(boundary, identity, root)
    if boundary.get('kind') != _KIND or boundary.get('boot_id') != _boot_id():
        raise ValueError('No verified Docker containment from this kernel boot')
    for key in ('pid_ns_dev', 'pid_ns_ino', 'init_start_ticks'):
        if type(boundary.get(key)) is not int or boundary[key] <= 0:
            raise ValueError('Malformed recorded Docker PID namespace')
    if _binding(evidence, identity, root) != binding:
        raise ValueError('The stopped Docker engine or container does not match the recorded binding')
    _uuid(evidence.get('generation'))
    if evidence.get('pid_mode') not in ('', 'private') or evidence.get('privileged') is not False:
        raise ValueError('The stopped Docker container did not use an isolated PID namespace')
    mount = evidence.get('mount')
    if (not isinstance(mount, dict) or mount.get('Type') != 'bind' or mount.get('Source') != root
            or mount.get('Destination') != root or mount.get('RW') is not True):
        raise ValueError('The stopped Docker container did not own the expected slot data bind')
    _require_exited(evidence.get('state'))
    return 'docker-private-pid-exited'
