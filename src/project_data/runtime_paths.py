"""Installation-scoped GCS runtime state, shared across REAL and SITL."""

import json
import os
import re
from pathlib import Path
import stat


REGISTRY = Path("fleet_candidates.json")
EVENTS = Path("fleet_candidate_events.jsonl")
ACTION_DB = Path("simurgh/action_runs.sqlite3")
ACTION_WAL = Path(f"{ACTION_DB}-wal")
ACTION_SHM = Path(f"{ACTION_DB}-shm")
ACTION_JOURNAL = Path(f"{ACTION_DB}-journal")
MIGRATION_RECEIPT = ".mds-runtime-migration.json"
RUNTIME_FILES = (REGISTRY, EVENTS, ACTION_DB, ACTION_WAL, ACTION_SHM, ACTION_JOURNAL)


def require_external_runtime_path(path, code_root):
    path = Path(path)
    code = Path(code_root).resolve()
    if (not path.is_absolute() or path != path.resolve() or path == Path.home().resolve()
            or path == Path(path.anchor) or path.is_relative_to(code) or code.is_relative_to(path)):
        raise ValueError("GCS runtime storage must be a dedicated absolute path outside the software checkout without symlinks")
    return path


def require_owned_directory(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022
            or info.st_mode & 0o700 != 0o700):
        raise ValueError(f"GCS runtime directory must be service-owned and privately writable: {path}")


def migration_basis(path):
    receipt = path / MIGRATION_RECEIPT
    if not os.path.lexists(receipt):
        return None
    info = receipt.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o022 or info.st_nlink != 1 or info.st_size > 4096):
        raise ValueError("Invalid GCS runtime migration receipt")
    payload = json.loads(receipt.read_bytes())
    allowed = {str(rel) for rel in RUNTIME_FILES if rel != ACTION_SHM}
    if (not isinstance(payload, dict) or set(payload) != {"version", "legacy_files"} or payload["version"] != 1
            or not isinstance(payload["legacy_files"], dict)
            or any(key not in allowed or not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value)
                   for key, value in payload["legacy_files"].items())):
        raise ValueError("Invalid GCS runtime migration receipt")
    return payload["legacy_files"]


def runtime_inventory(path, *, managed):
    """Inspect known groups without opening SQLite or creating files."""
    path = Path(path)
    if path != path.resolve() or not path.is_dir():
        raise ValueError(f"GCS runtime source must be an existing directory without symlinks: {path}")
    if managed:
        require_owned_directory(path)
    parent = path / ACTION_DB.parent
    if os.path.lexists(parent):
        if not stat.S_ISDIR(parent.lstat().st_mode):
            raise ValueError("Simurgh runtime directory must not redirect through a link")
        if managed:
            require_owned_directory(parent)
    found = {}
    for rel in RUNTIME_FILES:
        file = path / rel
        try:
            info = file.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"GCS runtime state requires a regular file: {rel}")
        if managed and (info.st_uid != os.geteuid() or info.st_mode & 0o022 or info.st_nlink != 1):
            raise ValueError(f"GCS runtime file must be service-owned, non-shared and privately writable: {rel}")
        found[rel] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if REGISTRY not in found and (managed or EVENTS in found):
        raise ValueError("Fleet candidate registry is missing. Restore the installation registry.")
    if ACTION_DB not in found and any(rel in found for rel in (ACTION_WAL, ACTION_SHM, ACTION_JOURNAL)):
        raise ValueError("Simurgh action database is missing alongside SQLite sidecars")
    if managed:
        if EVENTS not in found:
            raise ValueError("Fleet candidate event journal is missing. Restore the installation journal.")
        basis = migration_basis(path)
        if basis is not None and str(ACTION_DB) in basis and ACTION_DB not in found:
            raise ValueError("Migrated Simurgh action database is missing. Restore the installation journal.")
    return found


def resolve_gcs_runtime_dir(*, code_root, environ=None):
    env = os.environ if environ is None else environ
    if "MDS_GCS_RUNTIME_DIR" not in env:
        return Path(code_root).resolve() / "runtime_data"
    path = require_external_runtime_path(env["MDS_GCS_RUNTIME_DIR"], code_root)
    runtime_inventory(path, managed=True)
    return path
