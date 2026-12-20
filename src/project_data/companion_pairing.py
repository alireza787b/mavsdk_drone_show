"""Stopped, reviewed replacement and recovery of a companion configuration ledger."""
from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
from uuid import UUID, uuid4

from .assets import AssetStore
from .companion_commands import locked_command_storage
from .companion_pull import CompanionConfigurationPull
from .native_run import RunCustody
from .node_cache import _CachePairing, inspect_node_schema, read_staged_projection
from .paths import ProjectPaths
from .station_files import sync_directory
from .storage_identity import FileIdentity


def _selected(path, store, identity):
    info = path.lstat()
    pin = FileIdentity(path, info.st_dev, info.st_ino)
    pin.require_current()
    if any(os.path.lexists(str(path) + suffix) for suffix in ("-journal", "-wal", "-shm")):
        raise ValueError("Finish SQLite recovery before changing the companion pairing")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        with db:
            db.execute("BEGIN")
            inspect_node_schema(db)
            row = db.execute("SELECT * FROM cache_context WHERE singleton=1").fetchone()
            if row is None:
                raise ValueError("Companion configuration scope is missing")
            scope = _CachePairing.model_validate({key: row[key] for key in _CachePairing.model_fields})
            if (scope.device_uuid, scope.hw_id, scope.runtime_mode) != (
                    identity["node_uuid"], int(identity["hw_id"]), identity["runtime_mode"]):
                raise ValueError("Companion configuration belongs to a different installed identity")
            revision = row["selected_revision"]
            if revision is None:
                raise ValueError("Companion has no verified selection to retain")
            projection = read_staged_projection(db, store, scope.model_dump(), revision)
            if projection.mission_assets is not None:
                projection.mission_assets.verify_objects(store)
            pin.require_current()
            return projection


def _scope(projection):
    return tuple(getattr(projection, key) for key in ("deployment_id", "project_id", "incarnation"))


def _copy_verified_objects(projection, staged, installed):
    with staged.open(projection.digest) as stream:
        installed.put(stream, expected_sha256=projection.digest)
    if projection.mission_assets is not None:
        for descriptor in projection.mission_assets.assets.values():
            with staged.open(descriptor.sha256, expected_size=descriptor.size_bytes) as stream:
                installed.put(stream, max_bytes=descriptor.size_bytes, expected_sha256=descriptor.sha256)


def _paths(paths, intent_id):
    node = paths.mode_root / "node"
    return node / "config-cache.sqlite3", node / f"config-cache-before-{str(UUID(intent_id))}.sqlite3"


def _require_stopped(binding):
    if RunCustody(binding.history).status()["state"] != "clean":
        raise ValueError("Verify and retire the prior native run before changing configuration scope")


async def rebind_configuration(paths, *, identity, code_root: Path, intent_id: str):
    """Promote one reviewed station intent while the prior native owner is stopped."""
    live, retained = _paths(paths, intent_id)
    with locked_command_storage(paths, identity=identity, code_root=code_root) as binding:
        _require_stopped(binding)
        installed = AssetStore(paths.assets, create=False)
        previous = _selected(live, installed, identity)
        with tempfile.TemporaryDirectory(prefix=".pairing-", dir=live.parent) as scratch:
            staged = ProjectPaths(Path(scratch), paths.mode)
            owner = await CompanionConfigurationPull.create(staged, identity=identity, process_boot_id=str(uuid4()))
            async with owner:
                first = await owner.refresh(expected_intent_id=intent_id)
                if first["state"] != "selected":
                    raise ValueError(f"Reviewed configuration could not be verified ({first['state']})")
                replacement = staged.mode_root / "node" / live.name
                staged_assets = AssetStore(staged.assets, create=False)
                next_projection = _selected(replacement, staged_assets, identity)
                if _scope(previous) == _scope(next_projection):
                    if retained.exists() and previous == next_projection:
                        return {"status": "already_rebound", "previous_cache": retained.name, "intent_id": intent_id}
                    raise ValueError("This configuration has the installed scope; restart the normal companion service")
                _copy_verified_objects(next_projection, staged_assets, installed)
                latest = await owner.refresh(expected_intent_id=intent_id)
                if latest["state"] != "unchanged":
                    raise ValueError(f"Reviewed configuration is no longer current ({latest['state']})")
            if os.path.lexists(retained):
                if not retained.is_file() or retained.is_symlink() or not retained.samefile(live):
                    raise ValueError("Previous cache receipt identifies a different stopped configuration")
            else:
                os.link(live, retained, follow_symlinks=False)
            sync_directory(live.parent)
            os.replace(replacement, live)
            sync_directory(live.parent)
    return {"status": "rebound", "previous_cache": retained.name, "intent_id": intent_id}


def restore_configuration(paths, *, identity, code_root: Path, intent_id: str):
    """Restore the reviewed predecessor without changing command history or object ownership."""
    live, retained = _paths(paths, intent_id)
    with locked_command_storage(paths, identity=identity, code_root=code_root) as binding:
        _require_stopped(binding)
        installed = AssetStore(paths.assets, create=False)
        previous = _selected(retained, installed, identity)
        _selected(live, installed, identity)
        with tempfile.TemporaryDirectory(prefix=".pairing-restore-", dir=live.parent) as scratch:
            replacement = Path(scratch) / live.name
            with (closing(sqlite3.connect(retained.as_uri() + "?mode=ro", uri=True)) as source,
                  closing(sqlite3.connect(replacement)) as target):
                source.backup(target)
            replacement.chmod(0o600)
            if _selected(replacement, installed, identity) != previous:
                raise ValueError("Recovered cache differs from the verified predecessor")
            with replacement.open("rb") as stream:
                os.fsync(stream.fileno())
            os.replace(replacement, live)
            sync_directory(live.parent)
    return {"status": "restored", "revision": previous.revision, "intent_id": intent_id}
