"""Durable consumed command identities; restarting never replays an actuator request."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import threading
from contextlib import closing

from src.command_installation import ensure_private_directory
from src.swarm_runtime_state import get_runtime_assignment_path
from src.project_data.storage_identity import FileIdentity


def history_path(hw_id):
    return get_runtime_assignment_path().parent / f"node-command-{hw_id}.sqlite3"


class NodeCommandHistory:
    def __init__(self, hw_id, *, require_existing=False, path=None, file_identity=None):
        self.hw_id = int(hw_id)
        self.path = (history_path(hw_id) if path is None else path).absolute()
        self._require_existing = require_existing or file_identity is not None
        self._file_identity = file_identity
        if file_identity is not None:
            if file_identity.path != self.path:
                raise ValueError("Command history pin belongs to another path")
            file_identity.require_current()
        self._open_lock = threading.Lock()

    def _connect(self):
        with self._open_lock:
            if self._require_existing:
                info = self.path.parent.stat()
                if (self.path.parent.resolve() != self.path.parent or not stat.S_ISDIR(info.st_mode)
                        or info.st_uid != os.geteuid() or info.st_mode & 0o022):
                    raise ValueError("Node command history directory must be service-owned and privately writable")
            else:
                ensure_private_directory(self.path.parent)
            if self._file_identity is not None:
                self._file_identity.require_current()
            flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
            if self._file_identity is None and not self._require_existing:
                flags |= os.O_CREAT
            fd = os.open(self.path, flags, 0o600)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                    raise ValueError("Node command history must be a service-owned regular file")
                if self._file_identity is not None:
                    self._file_identity.require_descriptor(fd)
                else:
                    self._file_identity = FileIdentity.capture(self.path, descriptor=fd)
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
            db = sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True, timeout=1)
            try:
                self._file_identity.require_current()
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA synchronous=FULL")
                if self._require_existing:
                    db.execute("SELECT command_id, fingerprint, phase, response FROM commands LIMIT 0")
                else:
                    db.execute("CREATE TABLE IF NOT EXISTS commands (command_id TEXT PRIMARY KEY, "
                               "fingerprint TEXT NOT NULL, phase TEXT NOT NULL, response TEXT)")
                return db
            except BaseException:
                db.close()
                raise

    def reserve(self, command_id, fingerprint):
        """Consume before mutation; return an older claim without renewing authority."""
        with closing(self._connect()) as db:
            with db:
                inserted = db.execute("INSERT OR IGNORE INTO commands VALUES (?, ?, 'processing', NULL)",
                                      (command_id, fingerprint)).rowcount
                previous = None if inserted else dict(db.execute(
                    "SELECT * FROM commands WHERE command_id=?", (command_id,)).fetchone())
            self._file_identity.require_current()
            return previous

    def save(self, command_id, phase, response):
        with closing(self._connect()) as db, db:
            db.execute("UPDATE commands SET phase=?, response=? WHERE command_id=?",
                       (phase, json.dumps(response, allow_nan=False), command_id))
        self._file_identity.require_current()
