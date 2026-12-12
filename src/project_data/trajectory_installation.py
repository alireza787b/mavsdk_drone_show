"""Station-local storage of reviewed generated trajectory packages."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .contracts import RevisionConflict, canonical_bytes, digest, revision_number
from .mission_assets import MissionAsset
from .show_artifacts import open_regular
from .station_files import open_directory, publish_directory, station_storage_lease, sync_directory
from .station_show_selection import StationSelection
from .swarm_trajectory_schema import MAX_TRAJECTORY_ASSETS, MAX_TRAJECTORY_ASSET_BYTES, MAX_TRAJECTORY_TOTAL_BYTES
from src.swarm_trajectory_csv import iter_global_trajectory


_TABLE = 'station_trajectory'
_FILE = re.compile(r'Drone ([1-9][0-9]{0,18})\.csv\Z')


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _validate(package):
    if type(package) is not dict:
        raise ValueError('Invalid installed trajectory package')
    if not package:  # An explicit cleared selection carries its own station revision.
        return package
    if (set(package) != {'session_id', 'files'} or type(package['session_id']) is not str
            or re.fullmatch('[a-f0-9]{32}', package['session_id']) is None
            or type(package['files']) is not dict or not 1 <= len(package['files']) <= MAX_TRAJECTORY_ASSETS):
        raise ValueError('Invalid installed trajectory session or inventory')
    total = 0
    for hw, obj in package['files'].items():
        if (type(hw) is not str or str(revision_number(int(hw))) != hw or type(obj) is not dict
                or set(obj) != {'sha256', 'size_bytes'} or type(obj['size_bytes']) is not int
                or not 0 < obj['size_bytes'] <= MAX_TRAJECTORY_ASSET_BYTES):
            raise ValueError('Invalid installed trajectory file')
        digest(obj['sha256'])
        total += obj['size_bytes']
    if total > MAX_TRAJECTORY_TOTAL_BYTES:
        raise ValueError('Trajectory package exceeds the supported total size')
    return package


def _decode(encoded):
    if encoded is None:
        return None
    package = _validate(json.loads(encoded))
    if canonical_bytes(package).decode() != encoded:
        raise ValueError('Expected canonical trajectory package metadata')
    return package


def selection(catalog):
    def checked_package(encoded):
        package = _decode(encoded)
        if package:
            row = catalog._db.execute('SELECT package_digest FROM station_trajectory_sessions WHERE session_id=?',
                                      (package['session_id'],)).fetchone()
            if row is None or row[0] != hashlib.sha256(encoded.encode()).hexdigest():
                raise ValueError('Installed trajectory differs from its retained session identity')
        return package
    with catalog._access():
        return StationSelection.load(catalog, _TABLE, checked_package, ValueError('Missing trajectory selection'))


def _workspace(service, manager):
    expected = service.assets.root.parent / 'swarm_trajectory'
    if (Path(manager.folders['base']) != expected or Path(manager.folders['processed']) != expected / 'processed'
            or Path(manager.session_file) != expected / '.trajectory_session.json' or expected.resolve() != expected):
        raise ValueError('Generated package belongs to a different station workspace')
    return expected


@contextmanager
def workspace_writer(service, base):
    """Serialize managed workspace changes across threads and station processes."""
    guard = nullcontext()
    if service is not None:
        root = service.assets.root.parent / 'swarm_trajectory'
        if Path(base) != root or root.resolve() != root or not root.is_dir():
            raise ValueError('Trajectory workspace differs from the selected station mode')
        guard = station_storage_lease(root, maintenance=True)
    with guard:
        yield


def _check_session(manager, session):
    basis = manager.input_identity()
    if manager.get_current_session() != session or any(getattr(session, key) != value for key, value in basis.items()):
        raise RevisionConflict('Processing session or inputs changed before station publication')


def install_processed(service, manager, session, *, expected_token):
    """Publish verified objects first, then compare the workspace and catalog bases."""
    workspace = _workspace(service, manager)
    with service.catalog._access():
        if service.catalog._db.in_transaction:
            raise RuntimeError('Stage trajectory objects outside the catalog transaction')
    _check_session(manager, session)
    members = {str(revision_number(int(row['hw_id']))) for row in manager.formation()}
    files, versions, local = {}, {}, {}
    total = 0
    with open_directory(workspace / 'processed') as parent:
        names = sorted(os.listdir(parent))
        if (not 0 < len(names) <= MAX_TRAJECTORY_ASSETS or len(names) != session.total_drones
                or set(names) != {f'Drone {hw}.csv' for hw in members}):
            raise ValueError('Generated package has an incomplete file inventory')
        for name in names:
            match = _FILE.fullmatch(name)
            if match is None:
                raise ValueError('Unexpected file in processed trajectory package')
            hw = str(revision_number(int(match[1])))
            with open_regular(name, dir_fd=parent) as (source, size):
                total += size
                if not 0 < size <= MAX_TRAJECTORY_ASSET_BYTES or total > MAX_TRAJECTORY_TOTAL_BYTES:
                    raise ValueError('Generated trajectory exceeds its supported size')
                local[name] = _version(os.fstat(source.fileno()))
                text = io.TextIOWrapper(source, encoding='utf-8-sig', newline='')
                try:
                    for _ in iter_global_trajectory(text, require_runtime=True):
                        pass
                finally:
                    text.detach()
                    source.seek(0)
                checksum = hashlib.file_digest(source, 'sha256').hexdigest()
            files[hw] = {'sha256': checksum, 'size_bytes': size}
    records = [(name, files[_FILE.fullmatch(name)[1]]['sha256']) for name in names]
    if hashlib.sha256(json.dumps(records).encode()).hexdigest() != session.processed_outputs_hash:
        raise RevisionConflict('Processed output differs from the saved session')
    # Verify the complete session before any permanent object can be published.
    with open_directory(workspace / 'processed') as parent:
        for name in names:
            obj = files[_FILE.fullmatch(name)[1]]
            with open_regular(name, dir_fd=parent) as (source, size):
                if _version(os.fstat(source.fileno())) != local[name]:
                    raise RevisionConflict('Processed output changed before object import')
                try:
                    with service.assets.open(obj['sha256'], expected_size=obj['size_bytes']) as stream:
                        versions[obj['sha256']] = _version(os.fstat(stream.fileno()))
                        continue
                except FileNotFoundError:
                    service.assets.put(source, max_bytes=size, expected_sha256=obj['sha256'])
            with service.assets.open(obj['sha256'], expected_size=obj['size_bytes']) as stream:
                versions[obj['sha256']] = _version(os.fstat(stream.fileno()))
    package = _validate({'session_id': session.session_id, 'files': files})
    session_stat = _version(Path(manager.session_file).lstat())
    _check_session(manager, session)
    with service.catalog._transaction():
        current = selection(service.catalog)
        with open_directory(workspace / 'processed') as parent:
            if (set(os.listdir(parent)) != set(names) or any(
                    _version(os.stat(name, dir_fd=parent, follow_symlinks=False)) != version
                    for name, version in local.items())):
                raise RevisionConflict('Processed output changed before commit')
        if (_version(Path(manager.session_file).lstat()) != session_stat or any(
                _version(service.assets.stat(key)) != version for key, version in versions.items())):
            raise RevisionConflict('Trajectory session or staged object changed before commit')
        checksum = hashlib.sha256(canonical_bytes(package)).hexdigest()
        history = service.catalog._db.execute(
            'SELECT package_digest FROM station_trajectory_sessions WHERE session_id=?', (session.session_id,)).fetchone()
        if history is not None and history[0] != checksum:
            raise RevisionConflict('The processing session already identifies different files')
        if current.current == package:
            return current
        if current.token() != expected_token:
            raise RevisionConflict('Installed trajectory changed before publication')
        if history is None:
            service.catalog._db.execute('INSERT INTO station_trajectory_sessions VALUES (?,?)', (session.session_id, checksum))
        return current.commit(service.catalog, _TABLE, package, current.current, 'trajectory-process')


def clear_selection(service, *, expected_token):
    with service.catalog._transaction():
        current = selection(service.catalog)
        if current.token() != expected_token:
            raise RevisionConflict('Installed trajectory changed before clearing')
        if not current.current:
            return current
        return current.commit(service.catalog, _TABLE, {}, current.current, 'trajectory-clear')


def verified_descriptor(service, station, hw_id):
    hw = str(revision_number(hw_id))
    current = selection(service.catalog)
    if current.token() != station.token():
        raise RevisionConflict('Installed trajectory changed before verification')
    if not current.current or hw not in current.current['files']:
        return None
    workspace = service.assets.root.parent / 'swarm_trajectory'
    with station_storage_lease(workspace):
        if any(workspace.glob('.trajectory-stage-*')):
            raise RevisionConflict('Finish or recover trajectory publication before verifying the package')
        obj = current.current['files'][hw]
        with service.assets.open(obj['sha256'], expected_size=obj['size_bytes']) as stream:
            version = _version(os.fstat(stream.fileno()))
        with service.catalog._transaction(write=False):
            if (selection(service.catalog).token() != current.token()
                    or _version(service.assets.stat(obj['sha256'])) != version):
                raise RevisionConflict('Installed trajectory changed before verification')
        return MissionAsset(**obj, source_revision=current.current['session_id'], source_generation=current.revision,
                            selector=hw_id), version


def _copy_workspace(source, destination=None):
    """Inventory a stopped tree and optionally copy it. Reject redirected or changing files."""
    result = {}
    total = 0
    def visit(relative):
        nonlocal total
        with open_directory(source / relative) as parent:
            initial = _version(os.fstat(parent))
            for name in sorted(os.listdir(parent)):
                if name.startswith('.trajectory-stage-'):
                    raise ValueError('Recover the interrupted trajectory publication before migration')
                child = relative / name
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if len(result) >= MAX_TRAJECTORY_ASSETS or len(child.parts) > 32:
                    raise ValueError('Trajectory workspace exceeds supported inventory limits')
                if stat.S_ISDIR(info.st_mode):
                    result[str(child)] = None
                    if destination is not None:
                        (destination / child).mkdir(mode=0o700)
                    visit(child)
                    continue
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError('Trajectory workspace contains a link or unsupported file')
                total += info.st_size
                if total > MAX_TRAJECTORY_TOTAL_BYTES or info.st_size > MAX_TRAJECTORY_ASSET_BYTES:
                    raise ValueError('Trajectory workspace exceeds supported migration size')
                checksum = hashlib.sha256()
                with open_regular(name, dir_fd=parent) as (stream, size):
                    if _version(os.fstat(stream.fileno())) != _version(info):
                        raise RevisionConflict('Trajectory source changed during capture')
                    target = (destination / child).open('xb') if destination is not None else None
                    try:
                        remaining = size
                        while remaining:
                            chunk = stream.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise RevisionConflict('Incomplete trajectory source')
                            checksum.update(chunk)
                            if target is not None:
                                target.write(chunk)
                            remaining -= len(chunk)
                        if target is not None:
                            target.flush()
                            os.fsync(target.fileno())
                    finally:
                        if target is not None:
                            target.close()
                result[str(child)] = checksum.hexdigest()
            if _version(os.fstat(parent)) != initial:
                raise RevisionConflict('Trajectory source directory changed during capture')
        if destination is not None:
            sync_directory(destination / relative)
    visit(Path('.'))
    return result


def review_workspace(source):
    source = Path(source)
    if not source.is_absolute() or source.resolve() != source:
        raise ValueError('Use the absolute unredirected legacy trajectory workspace')
    return _copy_workspace(source)


def review_digest(paths, source, inventory):
    return hashlib.sha256(canonical_bytes([paths.mode, str(paths.root), str(source), inventory])).hexdigest()


def prepare_workspace(paths, *, source=None, expected_digest=None):
    """Initialize a fresh mode or publish a verified stopped legacy copy exclusively."""
    target = paths.mode_root / 'swarm_trajectory'
    if paths.mode_root.resolve() != paths.mode_root:
        raise ValueError('Station mode storage changed')
    if source is not None:
        source = Path(source)
        if target.is_relative_to(source) or source.is_relative_to(target):
            raise ValueError('Legacy workspace and managed destination must be separate')
        reviewed = review_workspace(source)
        if expected_digest is not None and review_digest(paths, source, reviewed) != expected_digest:
            raise RevisionConflict('Legacy trajectory workspace changed since review')
    if os.path.lexists(target):
        if not target.is_dir() or target.resolve() != target:
            raise ValueError('Managed workspace is not an unredirected directory')
        if source is None or _copy_workspace(target) == reviewed:
            return target
        if any(target.iterdir()):
            raise RevisionConflict('Existing trajectory workspace differs from the captured source')
    with tempfile.TemporaryDirectory(dir=paths.mode_root, prefix='.trajectory-import-') as tmp:
        stage = Path(tmp) / 'workspace'
        stage.mkdir(mode=0o700)
        if source is not None and (_copy_workspace(source, stage) != reviewed or _copy_workspace(stage) != reviewed):
            raise RevisionConflict('Legacy trajectory workspace changed during capture')
        sync_directory(stage)
        if target.is_dir() and source is not None:
            # POSIX can replace only an empty directory. Any simultaneous write wins
            # without being overwritten; established nonempty workspaces stay intact.
            os.replace(stage, target)
            sync_directory(target.parent)
        else:
            publish_directory(stage, target)
    return target
