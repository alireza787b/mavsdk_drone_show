"""Durable consumed command identities; restarting never replays an actuator request."""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import threading
from contextlib import closing

from mds_logging import get_logger
from src.command_installation import ensure_private_directory
from src.swarm_runtime_state import get_runtime_assignment_path
from src.project_data.storage_identity import FileIdentity


logger = get_logger("command_history")


def history_path(hw_id):
    return get_runtime_assignment_path().parent / f"node-command-{hw_id}.sqlite3"


SETTLED_COMMAND_PHASES = frozenset({'completed', 'failed', 'superseded', 'rejected',
                                    'superseded_cleanup_unconfirmed'})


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
        self._pending_lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._pending_settlements = {}
        self._settlement_errors = set()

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

    def get(self, command_id):
        """Read an existing consumed identity without creating a reservation."""
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM commands WHERE command_id=?", (command_id,)).fetchone()
        self._file_identity.require_current()
        return dict(row) if row is not None else None

    def save(self, command_id, phase, response):
        """Store the first receipt without regressing an authoritative result."""
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT phase, response FROM commands WHERE command_id=?", (command_id,)).fetchone()
            if previous is None:
                raise ValueError("Cannot save a receipt for an unreserved command identity")
            retained_phase = previous['phase'] if previous['phase'] in SETTLED_COMMAND_PHASES else phase
            receipt = previous['response'] if previous['response'] is not None else json.dumps(response, allow_nan=False)
            db.execute("UPDATE commands SET phase=?, response=? WHERE command_id=?",
                       (retained_phase, receipt, command_id))
        self._file_identity.require_current()

    def settle(self, command_id, phase, *, mission_type, trigger_time):
        """Record an exact consumed command's local outcome, never reserve it."""
        if phase not in SETTLED_COMMAND_PHASES:
            raise ValueError("Settlement requires an authoritative terminal phase")
        found = False
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT phase, response FROM commands WHERE command_id=?", (command_id,)).fetchone()
            if previous is None and self._require_existing:
                raise ValueError("An installed command reservation disappeared; restore command history")
            if previous is not None:
                found = True
                receipt = json.loads(previous['response']) if previous['response'] else {}
                for field, expected in (('mission_type', mission_type), ('trigger_time', trigger_time)):
                    if field in receipt and receipt[field] is not None and receipt[field] != expected:
                        raise ValueError("Scheduler settlement conflicts with original command metadata")
                if previous['phase'] in SETTLED_COMMAND_PHASES and previous['phase'] != phase:
                    raise ValueError("Conflicting terminal settlement; retained the first result")
                db.execute("UPDATE commands SET phase=? WHERE command_id=?", (phase, command_id))
        self._file_identity.require_current()
        return found


    @property
    def pending_settlement_count(self):
        with self._pending_lock:
            return len(self._pending_settlements)

    def queue_settlement(self, command_id, phase, *, mission_type, trigger_time):
        """Capture local evidence under a short lock; never perform storage I/O."""
        if not command_id:
            return True  # ID-less legacy work has no durable reservation.
        if phase not in SETTLED_COMMAND_PHASES:
            raise ValueError("Settlement requires an authoritative terminal phase")
        command_id = str(command_id).strip()
        observation = (phase, int(mission_type), int(trigger_time))
        with self._pending_lock:
            previous = self._pending_settlements.setdefault(command_id, observation)
            if previous != observation:
                raise ValueError("Conflicting pending settlement; retained the first observation")
        return True

    def observe_settlement(self, command_id, phase, *, mission_type, trigger_time):
        """Capture and persist from a worker; scheduler callers queue only."""
        self.queue_settlement(command_id, phase, mission_type=mission_type, trigger_time=trigger_time)
        return self.flush_pending_settlements()

    def flush_pending_settlements(self):
        """Retry storage only. Keep in-flight evidence owned until commit verifies."""
        if not self._flush_lock.acquire(blocking=False):
            return False
        try:
            with self._pending_lock:
                pending = tuple(self._pending_settlements.items())[:16]
            for command_id, observation in pending:
                phase, mission_type, trigger_time = observation
                try:
                    self.settle(command_id, phase, mission_type=mission_type, trigger_time=trigger_time)
                except (OSError, ValueError, sqlite3.Error):
                    with self._pending_lock:
                        first_error = command_id not in self._settlement_errors
                        self._settlement_errors.add(command_id)
                        # Give the next batch a turn even if this identity
                        # needs explicit storage recovery.
                        if self._pending_settlements.get(command_id) == observation:
                            self._pending_settlements.pop(command_id)
                            self._pending_settlements[command_id] = observation
                    if first_error:
                        logger.exception("Local command settlement retained for storage recovery: command_id=%r", command_id[:64])
                    continue
                with self._pending_lock:
                    if self._pending_settlements.get(command_id) == observation:
                        del self._pending_settlements[command_id]
                    recovered = command_id in self._settlement_errors
                    self._settlement_errors.discard(command_id)
                if recovered:
                    logger.info("Local command settlement persisted after recovery: command_id=%r", command_id[:64])
            return self.pending_settlement_count == 0
        finally:
            self._flush_lock.release()
