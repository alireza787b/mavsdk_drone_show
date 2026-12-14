"""Stopped preparation and verified binding of installation-owned command history.

The legacy writer has no migration lock. Callers must stop it and its children
and inhibit restart before preparation; a consistent SQLite copy is not custody.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from uuid import UUID

from src.enrollment_endpoints import EndpointIdentity
from src.node_command_history import NodeCommandHistory
from .pull_owner_lock import inherited_pull_owner_fd, open_pull_owner
from .storage_identity import FileIdentity
from .native_run import RunCustody
from .runtime_migration import _copy_or_hash, _write
from .station_files import publish_directory, sync_directory

ENV_PATH = 'MDS_SWARM_RUNTIME_ASSIGNMENT_PATH'
ASSIGNMENT = 'smart_swarm_assignment.json'
PROGRESS = 'swarm_trajectory_execution.json'
RECEIPT = 'binding.json'


@dataclass(frozen=True)
class BoundCommandStorage:
    assignment: Path
    history: NodeCommandHistory


def _identity(identity, paths):
    value = EndpointIdentity.model_validate({'node_uuid': identity.get('node_uuid'),
        'hw_id': str(identity.get('hw_id')), 'runtime_mode': identity.get('runtime_mode')}).model_dump(mode='json')
    if value['runtime_mode'] != paths.mode:
        raise ValueError('Command storage identity belongs to another runtime mode')
    return value


def _canonical(path):
    path = Path(path)
    if not path.is_absolute() or path != path.resolve():
        raise ValueError('Command storage requires an absolute path without symlinks')
    return path


def _regular(path):
    path = _canonical(path)
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_nlink != 1 or info.st_mode & 0o022):
        raise ValueError(f'Command storage requires a non-shared service-owned regular file: {path.name}')
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _directory(path):
    path = _canonical(path)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError('Command storage directory must be service-owned and privately writable')


def _inventory(assignment, hw_id):
    _canonical(assignment)
    if assignment.name in {PROGRESS, RECEIPT, 'pull-owner.lock'} or assignment.name.startswith(('node-command-', 'config-cache.sqlite3')):
        raise ValueError('Assignment path collides with reserved command-storage files')
    parent = assignment.parent
    if not parent.exists():
        return {}
    _directory(parent)
    database = f'node-command-{hw_id}.sqlite3'
    expected = (database, database + '-wal', database + '-shm', database + '-journal', assignment.name, PROGRESS)
    if any(p.name not in expected for p in parent.glob('node-command-*.sqlite3*')):
        raise ValueError('Command history for another hardware identity requires reconciliation')
    found = {}
    for name in expected:
        path = parent / name
        if os.path.lexists(path):
            found[name] = _regular(path)
    if database not in found and any(database + suffix in found for suffix in ('-wal', '-shm', '-journal')):
        raise ValueError('Command history is missing alongside SQLite sidecars')
    return found


def _rows(connection):
    if connection.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
        raise ValueError('Command history failed SQLite integrity checks')
    columns = connection.execute('PRAGMA table_info(commands)').fetchall()
    expected = [('command_id', 'TEXT', 1), ('fingerprint', 'TEXT', 0), ('phase', 'TEXT', 0), ('response', 'TEXT', 0)]
    if [(row[1], row[2].upper(), row[5]) for row in columns] != expected:
        raise ValueError('Unsupported command history schema')
    rows = connection.execute('SELECT command_id, fingerprint, phase, response FROM commands ORDER BY command_id').fetchall()
    for command_id, fingerprint, phase, response in rows:
        if any(not isinstance(value, str) or not value for value in (command_id, fingerprint, phase)):
            raise ValueError('Invalid consumed command identity or phase')
        if response is not None and (not isinstance(response, str) or not isinstance(json.loads(response), dict)):
            raise ValueError('Invalid command history response')
    return rows


def _empty_database(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE commands (command_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, phase TEXT NOT NULL, response TEXT)')
    path.chmod(0o600)


def _database_binding(db, identity, directory, *, create=False):
    owner = json.dumps({'identity': identity, 'storage': str(directory)}, sort_keys=True)
    if create:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS mds_command_binding (singleton INTEGER PRIMARY KEY CHECK(singleton=1), owner TEXT NOT NULL)')
            db.execute('INSERT OR IGNORE INTO mds_command_binding VALUES (1, ?)', (owner,))
    row = db.execute('SELECT owner FROM mds_command_binding WHERE singleton=1').fetchone()
    if row != (owner,):
        raise ValueError('Command history is bound to another installation or mode')


def _recover_wal(db, path):
    # Inspect the envelope; SQLite validates/replays frames on this disposable copy.
    # https://www.sqlite.org/fileformat2.html#wal_format
    wal = path.with_name(path.name + '-wal')
    if not wal.exists() or not wal.stat().st_size:
        return
    size = wal.stat().st_size
    with wal.open('rb') as stream:
        header = stream.read(32)
    if len(header) != 32 or header[:4] not in (b'\x37\x7f\x06\x82', b'\x37\x7f\x06\x83'):
        raise ValueError('Command history WAL header is invalid; recover the original storage')
    page_size = int.from_bytes(header[8:12], 'big')
    if not 512 <= page_size <= 65536 or page_size & (page_size - 1) or (size - 32) % (24 + page_size):
        raise ValueError('Command history WAL frames are truncated or invalid')
    busy, frames, written = db.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone()
    if busy or frames != written or frames != (size - 32) // (24 + page_size):
        raise ValueError('Command history WAL cannot be completely verified; recover the original storage')


@contextmanager
def _owner(paths, *, inherited_fd=None):
    paths.initialize()
    node = paths.mode_root / 'node'
    _canonical(node)
    node.mkdir(mode=0o700, exist_ok=True)
    _directory(node)
    fd = os.dup(inherited_fd) if inherited_fd is not None else None
    try:
        try:
            fd, _ = open_pull_owner(node / 'pull-owner.lock', inherited_fd=fd)
        except BlockingIOError:
            raise ValueError('Command storage is busy; stop the installed owner before preparation') from None
        yield node / 'commands'
    finally:
        if fd is not None:
            os.close(fd)


def _binding(environ, directory):
    if ENV_PATH in environ:
        if not environ[ENV_PATH].strip():
            raise ValueError('Empty command storage override requires repair')
        raw = environ[ENV_PATH]
        if not Path(raw).is_absolute() and (directory / RECEIPT).is_file():
            previous = json.loads((directory / RECEIPT).read_bytes())
            if previous.get('override_raw') == raw:
                raw = previous['assignment']
        assignment = _canonical(Path(raw).absolute())
        explicit = assignment != directory / ASSIGNMENT
        if explicit and assignment.is_relative_to(directory):
            raise ValueError('Custom assignment paths cannot overlap the prepared storage directory')
        return assignment, explicit
    return directory / ASSIGNMENT, False


def _verify(directory, identity, assignment, explicit, code_root):
    _directory(directory)
    receipt_path = directory / RECEIPT
    _regular(receipt_path)
    receipt = json.loads(receipt_path.read_bytes())
    if (not isinstance(receipt, dict) or set(receipt) != {'version', 'identity', 'assignment', 'explicit', 'override_raw', 'source', 'source_hashes', 'rows_sha256', 'claims'}
            or receipt['version'] != 1 or receipt['identity'] != identity
            or receipt['assignment'] != str(assignment) or receipt['explicit'] is not explicit):
        raise ValueError('Prepared command storage identity or binding differs; restore the original binding')
    initial = _inventory(assignment, identity['hw_id'])
    database = assignment.with_name(f"node-command-{identity['hw_id']}.sqlite3")
    if database.name not in initial:
        raise ValueError('Prepared command history is missing; restore command storage')
    info = database.stat()
    pin = FileIdentity(database, info.st_dev, info.st_ino)
    pin.require_current()
    with closing(sqlite3.connect(database.as_uri() + '?mode=rw', uri=True)) as db:
        _recover_wal(db, database)
        rows = _rows(db)
    pin.require_current()
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as db:
        _database_binding(db, identity, directory)
    current = {row[0]: row[1] for row in rows}
    if not isinstance(receipt['claims'], dict) or any(current.get(key) != value for key, value in receipt['claims'].items()):
        raise ValueError('Prepared history lost or changed an imported consumed command')
    source = Path(receipt['source']) if receipt['source'] else None
    if source is not None and not explicit and source.parent.exists():
        source_files = _inventory(source, identity['hw_id'])
        hashes = {name: _copy_or_hash(source.parent / name) for name in source_files if not name.endswith('-shm')}
        if hashes != receipt['source_hashes'] or _inventory(source, identity['hw_id']) != source_files:
            raise ValueError('Legacy command source changed since conversion; refusing to merge histories')
    legacy = Path(code_root).resolve() / 'logs/runtime' / ASSIGNMENT
    if (source is None or legacy.parent != source.parent) and _inventory(legacy, identity['hw_id']):
        raise ValueError('Competing legacy command history appeared; reconcile the old writer')
    return BoundCommandStorage(assignment, NodeCommandHistory(identity['hw_id'], path=database, file_identity=pin))


def prepare_command_storage(paths, *, identity, code_root, environ=None,
                            source_assignment=None, fresh=False, stopped=False):
    """Publish a complete stopped conversion; never stop or infer legacy custody."""
    if not stopped:
        raise ValueError('Preparation requires the old service and child writers stopped with restart inhibited')
    env = os.environ if environ is None else environ
    identity = _identity(identity, paths)
    with _owner(paths) as directory:
        assignment, explicit = _binding(env, directory)
        default_source = Path(code_root).resolve() / 'logs/runtime' / ASSIGNMENT
        source = _canonical(source_assignment) if source_assignment is not None else (assignment if explicit else default_source)
        if explicit and source != assignment:
            raise ValueError('An explicit binding must be verified in place; clear the override to migrate it')
        if os.path.lexists(directory):
            result = _verify(directory, identity, assignment, explicit, code_root)
            receipt = json.loads((directory / RECEIPT).read_bytes())
            if receipt['source'] != (str(source) if not fresh else None):
                raise ValueError('Existing prepared source differs; refusing to replace command history')
            RunCustody(result.history).prepare_stopped()
            return result.assignment
        initial = _inventory(source, identity['hw_id'])
        legacy = _inventory(default_source, identity['hw_id']) if source != default_source else initial
        if source.parent != default_source.parent and legacy:
            raise ValueError('Competing checkout history requires explicit reconciliation')
        if fresh and explicit:
            raise ValueError('Fresh custom bindings require an existing history; use the default for a new installation')
        if explicit and f"node-command-{identity['hw_id']}.sqlite3" not in initial:
            raise ValueError('An existing explicit binding requires its original command history; restore it first')
        if fresh and initial:
            raise ValueError('Fresh preparation cannot discard existing command history or observations')
        if not fresh and not initial:
            raise ValueError('Legacy command source is empty; explicitly prepare a fresh installation')
        with tempfile.TemporaryDirectory(prefix='.commands-prepare-', dir=directory.parent) as scratch:
            stage = Path(scratch) / 'commands'
            stage.mkdir(mode=0o700)
            snapshot = Path(scratch) / 'source'
            snapshot.mkdir(mode=0o700)
            hashes = {}
            for name in initial:
                if not name.endswith('-shm'):
                    hashes[name] = _copy_or_hash(source.parent / name, snapshot / name)
            if _inventory(source, identity['hw_id']) != initial:
                raise ValueError('Legacy command source changed; stop its writers and retry')
            filename = f"node-command-{identity['hw_id']}.sqlite3"
            staged_db = stage / filename
            if filename in initial:
                with closing(sqlite3.connect(snapshot / filename)) as original:
                    _recover_wal(original, snapshot / filename)
                    rows = _rows(original)
                    with closing(sqlite3.connect(staged_db)) as copy:
                        original.backup(copy)
                        if _rows(copy) != rows:
                            raise ValueError('Copied command history differs from the original rows')
                staged_db.chmod(0o600)
            else:
                _empty_database(staged_db)
                rows = []
            for name in (source.name, PROGRESS):
                if name in initial:
                    _copy_or_hash(snapshot / name, stage / ('previous-' + name))
            # Recheck original bytes after SQLite recovered only the disposable copy.
            if (hashes != {name: _copy_or_hash(source.parent / name) for name in hashes}
                    or _inventory(source, identity['hw_id']) != initial):
                raise ValueError('Legacy command source changed during conversion')
            with closing(sqlite3.connect(staged_db)) as db:
                _database_binding(db, identity, directory, create=True)
            RunCustody(NodeCommandHistory(identity['hw_id'], path=staged_db, require_existing=True)).prepare_stopped()
            if explicit:
                with closing(sqlite3.connect(assignment.with_name(filename))) as db:
                    _database_binding(db, identity, directory, create=True)
                RunCustody(NodeCommandHistory(identity['hw_id'], path=assignment.with_name(filename),
                                             require_existing=True)).prepare_stopped()
                staged_db.unlink()
            receipt = dict(version=1, identity=identity, assignment=str(assignment), explicit=explicit,
                           override_raw=env.get(ENV_PATH) if explicit else None,
                           source=None if fresh else str(source), source_hashes=hashes,
                           rows_sha256=hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest(),
                           claims={row[0]: row[1] for row in rows})
            _write(stage / RECEIPT, json.dumps(receipt, sort_keys=True).encode())
            for path in stage.iterdir():
                with path.open('rb') as stream:
                    os.fsync(stream.fileno())
            sync_directory(stage)
            publish_directory(stage, directory)
        return _verify(directory, identity, assignment, explicit, code_root).assignment


@contextmanager
def locked_command_storage(paths, *, identity, code_root, environ=None, _startup_owner_fd=None):
    """Retain the same installation flock across verified maintenance operations."""
    env = os.environ if environ is None else environ
    identity = _identity(identity, paths)
    with _owner(paths, inherited_fd=_startup_owner_fd) as directory:
        if not directory.exists():
            raise ValueError('Installed command storage is not prepared; resume companion setup')
        assignment, explicit = _binding(env, directory)
        result = _verify(directory, identity, assignment, explicit, code_root)
        yield result


def bind_command_storage(paths, *, identity, code_root, environ=None):
    """Bind only verified prepared storage before native command admission."""
    inherited_fd = inherited_pull_owner_fd()
    env = os.environ if environ is None else environ
    with locked_command_storage(paths, identity=identity, code_root=code_root, environ=env,
                                _startup_owner_fd=inherited_fd) as result:
        env[ENV_PATH] = str(result.assignment)
        return result


def retire_command_storage(paths, *, identity, code_root, generation, systemd_unit=None, container_evidence=None,
                           stopped=False, environ=None):
    """Outside stopped maintenance, never an in-service reset or PID inference."""
    from .systemd_boundary import verify_stopped_systemd
    if not stopped:
        raise ValueError('Retirement requires a stopped service with restart inhibited')
    if (systemd_unit is None) == (container_evidence is None):
        raise ValueError('Supply exactly one stopped systemd or container boundary')
    generation = str(UUID(generation))
    with locked_command_storage(paths, identity=identity, code_root=code_root, environ=environ) as binding:
        custody = RunCustody(binding.history)
        previous = custody.status()
        if previous['generation'] != generation:
            raise ValueError('The expected native generation is no longer current')
        provenance = json.loads(previous['containment']) if previous['containment'] else None
        if not isinstance(provenance, dict):
            raise ValueError('The native run has no verified containment')
        if container_evidence is not None:
            from .container_boundary import read_container_host_file, verify_stopped_container
            if Path(container_evidence).resolve().is_relative_to(paths.root):
                raise ValueError('Stopped container proof must remain outside writable slot data')
            proof = read_container_host_file(container_evidence)
            if proof.get('generation') != generation:
                raise ValueError('Stopped container proof belongs to another native generation')
            method = verify_stopped_container(provenance.get('container'), proof, identity, paths.root)
        else:
            method = verify_stopped_systemd(provenance.get('systemd'), systemd_unit)
        custody.retire_stopped(generation, containment=previous['containment'])
        return {'status': 'retired', 'generation': generation, 'method': method,
                'assignment_path': str(binding.assignment)}
