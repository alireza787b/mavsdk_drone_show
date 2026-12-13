"""Private host receipt shared by simulator creation and retirement."""

import json
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile

from .contracts import digest
from .sitl_slot import _sync
from .sitl_spawn import validate_spawn


_SETUP = 'setup.json'
_POLICIES = {'no', 'always', 'unless-stopped', 'on-failure'}
_FULL_ID = re.compile(r'[a-f0-9]{64}')
_IMAGE_ID = re.compile(r'sha256:[a-f0-9]{64}')
_LAUNCH_FOLDER = re.compile(r'launch-[0-9a-f]{32}')


def write_json(path, value):
    payload = json.dumps(value, separators=(',', ':'))
    if len(payload) > 4096:
        raise ValueError('The simulator receipt exceeds the host record limit')
    with NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as staged:
        try:
            staged.write(payload)
            staged.flush()
            os.fsync(staged.fileno())
            os.replace(staged.name, path)
            _sync(path.parent)
        finally:
            Path(staged.name).unlink(missing_ok=True)


def read_setup(slot_dir, expected, *, allow_missing=False):
    try:
        fd = os.open(slot_dir / _SETUP, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_nlink != 1 or info.st_mode & 0o077):
                raise ValueError('Untrusted host setup receipt')
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError('Host setup receipt is too large')
        setup = json.loads(raw)
    except (OSError, ValueError, RecursionError) as exc:
        if allow_missing and isinstance(exc, FileNotFoundError):
            return None
        raise ValueError('The existing simulator slot requires stopped conversion') from exc
    if (not isinstance(setup, dict) or type(setup.get('version')) is not int
            or any(setup.get(key) != value for key, value in expected.items())
            or not isinstance(setup.get('name'), str) or not setup['name']
            or setup.get('state') not in ('pending', 'prepared') or 'launch' not in setup):
        raise ValueError('The existing simulator slot requires stopped conversion')
    launch = setup['launch']
    if 'pending_spawn' in setup:
        pending = setup['pending_spawn']
        if (not isinstance(pending, dict) or set(pending) != {'request_sha256', 'replace_id', 'pin', 'pose'}
                or (pending['replace_id'] is not None and not _FULL_ID.fullmatch(str(pending['replace_id'])))):
            raise ValueError('Invalid pending simulator spawn receipt')
        digest(pending['request_sha256'])
        digest(pending['pin'])
        validate_spawn(pending['pose'])
    if launch is not None:
        if (setup['state'] != 'prepared' or not isinstance(launch, dict)
                or launch.get('phase') not in ('creating', 'bound', 'starting', 'started', 'retired')
                or not _LAUNCH_FOLDER.fullmatch(str(launch.get('folder')))
                or not _IMAGE_ID.fullmatch(str(launch.get('image'))) or launch.get('policy') not in _POLICIES
                or (launch.get('replace_id') is not None and not _FULL_ID.fullmatch(str(launch['replace_id'])))):
            raise ValueError('Invalid managed simulator creation receipt')
        if launch['phase'] == 'creating':
            if launch.get('container_id') is not None:
                raise ValueError('Invalid managed simulator creation receipt')
        elif not _FULL_ID.fullmatch(str(launch.get('container_id'))):
            raise ValueError('Invalid managed simulator creation receipt')
        if 'request_sha256' in launch:
            digest(launch['request_sha256'])
        elif launch['phase'] not in ('started', 'retired'):
            raise ValueError('The pending simulator creation has no verified request inputs')
        if 'readonly_mounts' in launch:
            mounts = launch['readonly_mounts']
            if (not isinstance(mounts, list) or any(not isinstance(pair, list) or len(pair) != 2
                    or any(not isinstance(path, str) or not path.startswith('/') for path in pair) for pair in mounts)
                    or len({pair[1] for pair in mounts}) != len(mounts)):
                raise ValueError('Invalid read-only mounts in managed simulator creation receipt')
        if 'spawn' in launch:
            validate_spawn(launch['spawn'])
    return setup
