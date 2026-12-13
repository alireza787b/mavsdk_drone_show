"""One host-owned simulator slot; container replacement does not replace identity."""
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile
from uuid import UUID, uuid4


def _directory(path):
    info = path.lstat()
    if path.resolve() != path or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise ValueError('Simulator storage must be a private directory owned by its host operator')


def _sync(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _read_slot(slot, hw_id):
    _directory(slot)
    data = slot / 'data'
    _directory(data)
    manifest = slot / 'node_identity.json'
    try:
        fd = os.open(manifest, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as entry:
            info = os.fstat(entry.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077 or info.st_size > 65536):
                raise ValueError('Simulator manifest ownership or size changed')
            identity = json.load(entry)
        if (not isinstance(identity, dict) or type(identity.get('hw_id')) is not int
                or identity['hw_id'] != hw_id or identity.get('runtime_mode') != 'sitl'
                or not isinstance(identity.get('node_uuid'), str)
                or str(UUID(identity['node_uuid'])) != identity['node_uuid']):
            raise ValueError('Simulator identity differs from its slot')
    except (OSError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError('Simulator identity is unavailable; recover the existing slot') from exc
    return {'identity': identity, 'identity_file': str(manifest), 'data_root': str(data)}


def prepare_slot(runtime_root, *, hw_id, code_root):
    if type(hw_id) is not int or hw_id <= 0:
        raise ValueError('Expected a positive integer simulator hardware slot')
    root, code = Path(runtime_root), Path(code_root).resolve()
    if (not root.is_absolute() or root.resolve() != root or root == Path(root.anchor)
            or root == Path.home() or root == code or root.is_relative_to(code) or code.is_relative_to(root)):
        raise ValueError('Simulator storage must be a dedicated absolute path outside software')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    _directory(root)
    lock = os.open(root / '.slots.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        slot = root / str(hw_id)
        if os.path.lexists(slot):
            return _read_slot(slot, hw_id)
        # Publish one complete initial slot; an incomplete existing slot needs recovery.
        with tempfile.TemporaryDirectory(prefix='.slot-', dir=root) as scratch:
            stage = Path(scratch) / str(hw_id)
            stage.mkdir(mode=0o700)
            (stage / 'data').mkdir(mode=0o700)
            manifest = stage / 'node_identity.json'
            with manifest.open('x') as output:
                manifest.chmod(0o600)
                json.dump({'node_uuid':str(uuid4()), 'hw_id':hw_id, 'runtime_mode':'sitl'}, output)
                output.flush(); os.fsync(output.fileno())
            _sync(stage / 'data'); _sync(stage)
            os.rename(stage, slot)
            _sync(root)
        return _read_slot(slot, hw_id)
    finally:
        os.close(lock)
