"""Read one installed selection in a standalone child, without claiming native ownership.

This process-bound entry is not used by the coordinator or its in-process
readers. Those receive the current owner's already-pinned context instead.
"""
from contextlib import closing
import os
import sqlite3
from uuid import uuid4

from src.enrollment_endpoints import EndpointIdentity
from src.settings.identity import load_node_identity, require_installed_identity
from src.settings.runtime import resolve_runtime_mode
from .assets import AssetStore
from .catalog import require_rollback_journal_header
from .native_context import SelectedNativeContext
from .node_cache import _CachePairing, inspect_node_schema, read_staged_projection, require_empty_unpaired_assets
from .paths import ProjectPaths
from .storage_identity import FileIdentity


def load_standalone_inputs(code_root, *, companion_start=False, allow_unselected=False):
    mode = resolve_runtime_mode().mode
    paths = ProjectPaths.resolve(code_root=code_root, mode=mode)
    path = paths.mode_root / 'node/config-cache.sqlite3'
    if path.is_symlink() or path.parent.resolve() != path.parent:
        raise ValueError('Installed node cache cannot redirect through symlinks')
    try:
        info = path.lstat()
    except FileNotFoundError:
        if load_node_identity() is not None or os.path.lexists(path.parent):
            require_empty_unpaired_assets(paths)
        if os.path.lexists(path.parent) and not allow_unselected:
            raise LookupError('Managed companion is awaiting installed configuration')
        other = paths.root / ('real' if mode == 'sitl' else 'sitl') / 'node'
        if os.path.lexists(other):
            raise ValueError('Installed companion configuration belongs to a different runtime mode')
        return None
    installed = load_node_identity() or {}
    identity = EndpointIdentity.model_validate({'node_uuid': installed.get('node_uuid'),
        'hw_id': str(installed.get('hw_id')), 'runtime_mode': installed.get('runtime_mode')})
    require_installed_identity(identity)
    pin = FileIdentity(path, info.st_dev, info.st_ino)
    pin.require_current()
    # This runs in the standalone process, never alongside its writable owner.
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        pin.require_descriptor(descriptor)
        require_rollback_journal_header(descriptor)
    finally:
        os.close(descriptor)
    assets = AssetStore(paths.assets, create=False)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, isolation_level=None, timeout=5)) as db:
        pin.require_current()
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        inspect_node_schema(db)
        row = db.execute('SELECT * FROM cache_context WHERE singleton=1').fetchone()
        if row is None or row['selected_revision'] is None:
            if allow_unselected:
                return None
            raise LookupError('Managed companion is awaiting installed configuration')
        pairing = _CachePairing.model_validate({key: row[key] for key in _CachePairing.model_fields})
        if (pairing.device_uuid, pairing.hw_id, pairing.runtime_mode) != (
                identity.node_uuid, int(identity.hw_id), identity.runtime_mode):
            raise ValueError('Installed selection belongs to a different companion identity')
        revision = row['selected_revision']
        if companion_start and '_MDS_HANDOVER_RECEIPT' not in os.environ:
            attempt = db.execute('''SELECT attempt.* FROM cache_receipts attempt
                JOIN staged_plans desired ON desired.revision=? AND desired.digest=attempt.digest
                WHERE attempt.phase='handover' AND attempt.receipt_id > COALESCE(
                    (SELECT MAX(receipt_id) FROM cache_receipts WHERE phase='running' AND digest=attempt.digest),0)
                ORDER BY attempt.receipt_id DESC LIMIT 1''', (revision,)).fetchone()
            if attempt is not None:
                working = db.execute("SELECT * FROM cache_receipts WHERE phase='running' ORDER BY receipt_id DESC LIMIT 1").fetchone()
                if working is None or working['digest'] == attempt['digest']:
                    raise ValueError('Incomplete activation has no verified recovery configuration')
                revision = working['revision']
        selected = read_staged_projection(db, assets, pairing.model_dump(), revision)
        pin.require_current()
    if selected.mission_assets is not None:
        selected.mission_assets.verify_objects(assets)
    pin.require_current()
    require_installed_identity(identity)
    return SelectedNativeContext.from_projection(selected, process_boot_id=str(uuid4()),
                                                  hw_id=pairing.hw_id, mode=mode)
