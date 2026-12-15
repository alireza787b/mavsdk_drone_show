"""Persist the reviewed station update across worker and service restarts."""

from contextlib import closing, contextmanager
import hashlib
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from schemas import GCSRunningSoftware, GCSUpdateReceipt
from src.project_data.runtime_paths import resolve_gcs_runtime_dir


class StationUpdatePending(Exception):
    """A previous review is still waiting for its worker or relaunch."""


class StationSoftwareUpdates:
    def __init__(self, state_dir, code_root):
        state_dir = (resolve_gcs_runtime_dir(code_root=code_root)
                     if "MDS_GCS_RUNTIME_DIR" in os.environ else Path(state_dir))
        if not state_dir.is_absolute():
            raise ValueError("Station update state directory must be absolute")
        key = hashlib.sha256(os.fsencode(Path(code_root).resolve())).hexdigest()[:16]
        self.path = state_dir / f"station-software-{key}.sqlite3"

    @contextmanager
    def _write(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600))
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS update_receipt (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
            yield db

    @staticmethod
    def _read(db):
        row = db.execute("SELECT payload FROM update_receipt WHERE id = 1").fetchone()
        return GCSUpdateReceipt.model_validate_json(row[0]) if row else None

    @staticmethod
    def _save(db, receipt):
        db.execute("INSERT OR REPLACE INTO update_receipt (id, payload) VALUES (1, ?)",
                   (receipt.model_dump_json(),))
        return receipt

    def read(self):
        if not self.path.exists():
            return None
        with closing(sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            return self._read(db)

    def begin(self, before: GCSRunningSoftware, target_commit: str):
        with self._write() as db:
            previous = self._read(db)
            if previous and previous.phase == "pending":
                raise StationUpdatePending
            return self._save(db, GCSUpdateReceipt(
                operation_id=uuid4(), phase="pending", previous=before, target_commit=target_commit,
                last_verified=previous.last_verified if previous else before,
            ))

    def observe_startup(self, running: GCSRunningSoftware):
        current = self.read()
        if not current or current.phase != "pending" or running.launch_id == current.previous.launch_id:
            return current
        with self._write() as db:
            latest = self._read(db)
            if latest != current:
                return latest
            matches = (
                running.commit == current.target_commit
                and running.branch == current.previous.branch
                and running.tracked_changes is False
            )
            updated = current.model_copy(update={
                "phase": "verified" if matches else "unconfirmed",
                "last_verified": running if matches else current.last_verified,
            })
            return self._save(db, updated)

    def mark_worker_failed(self, operation_id):
        with self._write() as db:
            current = self._read(db)
            if current and current.operation_id == operation_id and current.phase == "pending":
                self._save(db, current.model_copy(update={"phase": "unconfirmed"}))
