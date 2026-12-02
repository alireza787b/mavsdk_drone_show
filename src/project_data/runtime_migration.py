"""Offline copy and readback of installation-owned enrollment and action history."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import time

from .runtime_paths import (ACTION_DB, ACTION_JOURNAL, ACTION_SHM, ACTION_WAL, EVENTS,
                            MIGRATION_RECEIPT, REGISTRY, migration_basis, runtime_inventory)



def _copy_or_hash(path, destination=None):
    digest = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as source:
        target = None
        try:
            if destination is not None:
                target = os.fdopen(os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
                if target is not None:
                    target.write(chunk)
            if target is not None:
                target.flush()
                os.fsync(target.fileno())
        finally:
            if target is not None:
                target.close()
    return digest.hexdigest()


def _write(path, content):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as target:
        target.write(content)
        target.flush()
        os.fsync(target.fileno())


def _check_enrollment(path):
    with (path / REGISTRY).open(encoding="utf-8") as handle:
        registry = json.load(handle)
    if not isinstance(registry, dict) or not isinstance(registry.get("candidates"), list):
        raise ValueError("Invalid enrollment registry")
    ids = set()
    for candidate in registry["candidates"]:
        key = candidate.get("candidate_id") if isinstance(candidate, dict) else None
        if not isinstance(key, str) or not key.strip() or key.strip() in ids:
            raise ValueError("Enrollment registry has a missing or duplicate identity")
        ids.add(key.strip())
    if ids and not (path / EVENTS).is_file():
        raise ValueError("Enrollment registry has candidates but its event journal is missing")


def _check_action_db(path, scratch):
    """Allow SQLite to rebuild its index and recover committed frames on a disposable copy."""
    if not (path / ACTION_DB).exists():
        return
    with tempfile.TemporaryDirectory(dir=scratch, prefix=".action-readback-") as directory:
        db = Path(directory) / ACTION_DB.name
        for rel in (ACTION_DB, ACTION_WAL, ACTION_JOURNAL):
            if (path / rel).exists():
                shutil.copyfile(path / rel, Path(directory) / rel.name)
        with closing(sqlite3.connect(db)) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"action_runs", "action_run_events"} <= tables:
                raise ValueError("Unsupported Simurgh action journal")
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or conn.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Simurgh action journal failed SQLite integrity checks")
            wal = path / ACTION_WAL
            if wal.exists() and wal.stat().st_size:
                with wal.open("rb") as source:
                    header = source.read(32)
                if len(header) != 32 or header[:4] not in (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83"):
                    raise ValueError("Invalid Simurgh action journal WAL header")
                busy, frames, written = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
                if busy or written != frames or frames < 0 or (wal.stat().st_size > 32 and frames == 0):
                    raise ValueError("Simurgh action journal WAL could not be replayed")


def _legacy_digest(source, initial, destination=None):
    result = {}
    if source is not None:
        for rel in sorted(initial):
            if rel != ACTION_SHM:  # Transient SQLite lock/index state, rebuilt from the WAL.
                result[str(rel)] = _copy_or_hash(source / rel, destination / rel if destination else None)
        if runtime_inventory(source, managed=False) != initial:
            raise ValueError("Legacy GCS runtime changed during preparation. Stop its writers and retry.")
    return result


def stage_runtime(destination, source, initial):
    (destination / ACTION_DB.parent).mkdir(mode=0o700)
    hashes = _legacy_digest(source, initial, destination)
    if REGISTRY not in initial:
        empty = {"version": 1, "updated_at": time.time_ns() // 1_000_000, "candidates": []}
        _write(destination / REGISTRY, (json.dumps(empty) + "\n").encode())
    _check_enrollment(destination)
    if EVENTS not in initial:
        _write(destination / EVENTS, b"")
    _check_action_db(destination, destination.parent)
    if any(_copy_or_hash(destination / rel) != checksum for rel, checksum in hashes.items()):
        raise ValueError("Staged GCS runtime bytes differ from the legacy source")
    _write(destination / MIGRATION_RECEIPT, json.dumps({"version": 1, "legacy_files": hashes}, sort_keys=True).encode())


def verify_runtime(root, source, initial):
    before = runtime_inventory(root, managed=True)
    _check_enrollment(root)
    _check_action_db(root, root.parent)
    if runtime_inventory(root, managed=True) != before:
        raise ValueError("GCS runtime changed during verification. Stop its writers and retry.")
    if source is None or not initial:
        return
    hashes = _legacy_digest(source, initial)
    if migration_basis(root) != hashes:
        raise ValueError("The legacy runtime differs from the prepared copy; refusing to merge stores")
    # Explicit migration can be retried before activation. Once the service
    # updates its files, keep the newer destination and report the divergence.
    if any(not (root / rel).is_file() or _copy_or_hash(root / rel) != value for rel, value in hashes.items()):
        raise ValueError("The destination runtime has changed since migration; its current files were preserved")
