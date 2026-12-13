"""Decide whether a verified host reboot released a native process generation."""

from pathlib import PurePosixPath
import re
from uuid import UUID

from .container_boundary import _ENGINE_ID, _FULL_ID
from .host_instance import _KERNEL_FILES
from .systemd_boundary import _unit_group


def _valid_uuid(value, *, compact=False):
    if not isinstance(value, str):
        return False
    try:
        identity = UUID(value)
    except ValueError:
        return False
    return 0 < identity.int < 2**128 - 1 and value == (identity.hex if compact else str(identity))


def can_retire_previous_boot(previous_provenance, current_provenance) -> bool:
    """Compare a recorded boundary with the current independently verified boundary."""
    records = (previous_provenance, current_provenance)
    if any(not isinstance(record, dict) or type(record.get('version')) is not int
           or record['version'] != 1 for record in records):
        return False
    previous, current = records
    old_boot, new_boot = previous.get('boot_id'), current.get('boot_id')
    if old_boot == new_boot or not _valid_uuid(old_boot) or not _valid_uuid(new_boot):
        return False
    instance = current.get('host_instance')
    if not isinstance(instance, dict) or instance != previous.get('host_instance'):
        return False
    provider, digest = instance.get('provider'), instance.get('sha256')
    if (not isinstance(provider, str) or provider not in _KERNEL_FILES or not isinstance(digest, str)
            or not re.fullmatch(r'[0-9a-f]{64}', digest)):
        return False

    kind = current.get('kind')
    if kind != previous.get('kind'):
        return False
    if kind == 'systemd-cgroup2':
        fields = ('machine_id', 'unit', 'cgroup')
        try:
            group = _unit_group(current.get('unit'))
        except ValueError:
            return False
        if not _valid_uuid(current.get('machine_id'), compact=True) or current.get('cgroup') != group:
            return False
    elif kind == 'docker-private-pid':
        fields = ('engine_id', 'container_id', 'node_uuid', 'data_root')
        engine, container, root = (current.get(key) for key in ('engine_id', 'container_id', 'data_root'))
        if (not isinstance(engine, str) or not _ENGINE_ID.fullmatch(engine)
                or not isinstance(container, str) or not _FULL_ID.fullmatch(container) or container == '0' * 64
                or not _valid_uuid(current.get('node_uuid')) or not isinstance(root, str)):
            return False
        path = PurePosixPath(root)
        if path.anchor != '/' or path == PurePosixPath('/') or str(path) != root or '..' in path.parts:
            return False
    else:
        return False
    return all(current.get(field) == previous.get(field) for field in fields)
