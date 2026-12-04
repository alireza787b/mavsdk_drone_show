"""Durable consumed command identities; restarting never replays an actuator request."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
from contextlib import closing

from src.command_installation import ensure_private_directory
from src.swarm_runtime_state import get_runtime_assignment_path


def history_path(hw_id):
    return get_runtime_assignment_path().parent / f"node-command-{hw_id}.sqlite3"


class NodeCommandHistory:
    def __init__(self, hw_id):
        self.path = history_path(hw_id)

    def _connect(self):
        ensure_private_directory(self.path.parent)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                raise ValueError("Node command history must be a service-owned regular file")
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)
        db = sqlite3.connect(self.path, timeout=1)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS commands (command_id TEXT PRIMARY KEY, "
                   "fingerprint TEXT NOT NULL, phase TEXT NOT NULL, response TEXT)")
        return db

    def reserve(self, command_id, fingerprint):
        """Consume before mutation; return an older claim without renewing authority."""
        with closing(self._connect()) as db, db:
            inserted = db.execute("INSERT OR IGNORE INTO commands VALUES (?, ?, 'processing', NULL)",
                                  (command_id, fingerprint)).rowcount
            if inserted:
                return None
            return dict(db.execute("SELECT * FROM commands WHERE command_id=?", (command_id,)).fetchone())

    def save(self, command_id, phase, response):
        with closing(self._connect()) as db, db:
            db.execute("UPDATE commands SET phase=?, response=? WHERE command_id=?",
                       (phase, json.dumps(response, allow_nan=False), command_id))
