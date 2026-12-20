"""Mode-bound local storage for the station's active configuration."""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import threading
from uuid import uuid4

from .contracts import canonical_bytes
from .resources import native_origin_fields
from .storage_identity import FileIdentity


_DOMAINS = ("fleet", "swarm")
_APPLICATION_ID = 0x4D445341  # MDSA
_SCHEMA_V1 = (
    "CREATE TABLE station (mode TEXT NOT NULL CHECK(mode IN ('real','sitl')))",
    "CREATE TABLE configuration (domain TEXT PRIMARY KEY NOT NULL CHECK(domain IN ('fleet','swarm')), "
    "payload TEXT NOT NULL)",
    "CREATE TABLE replacement_receipts (id TEXT PRIMARY KEY NOT NULL, payload TEXT NOT NULL, "
    "pending INTEGER NOT NULL CHECK(pending IN (0,1)))",
)
_ORIGIN_TABLE = "CREATE TABLE origin (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT)"
_SCHEMA = (*_SCHEMA_V1, _ORIGIN_TABLE)


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON object field")
    return result


def decode_json(text, *, parse_float=float):
    return json.loads(text, object_pairs_hook=_unique_object, parse_float=parse_float)


def _validate_rows(domain, value):
    if domain not in _DOMAINS or not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise ValueError("Expected a fleet or swarm array of JSON objects")


def _rows(domain, value):
    _validate_rows(domain, value)
    return canonical_bytes(value).decode("utf-8")


def _origin_payload(origin: dict | None) -> str | None:
    if origin is None:
        return None
    encoded = canonical_bytes(origin).decode("utf-8")
    native_origin_fields(origin)
    return encoded


def _schema_version(db, mode):
    version, = db.execute("PRAGMA user_version").fetchone()
    schema = {sql for (sql,) in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")}
    if (db.execute("PRAGMA application_id").fetchone() != (_APPLICATION_ID,)
            or version not in (1, 2) or schema != set(_SCHEMA_V1 if version == 1 else _SCHEMA)):
        raise ValueError("Unrecognized active station database schema")
    if db.execute("SELECT mode FROM station").fetchall() != [(mode,)]:
        raise ValueError("Active station database mode mismatch")
    return version


def build_staged_database(path: Path, mode: str, fleet: list, swarm: list, *, origin=None) -> None:
    """Initialize an exclusively-owned, empty staging file. Never initialize an active path."""
    if mode not in ("real", "sitl") or path.stat().st_size != 0:
        raise ValueError("Expected explicit station mode and empty staging file")
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        if db.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
            raise ValueError("Active station requires a rollback journal")
        db.execute("BEGIN IMMEDIATE")
        for statement in _SCHEMA:
            db.execute(statement)
        db.execute(f"PRAGMA application_id={_APPLICATION_ID}")
        db.execute("PRAGMA user_version=2")
        db.execute("INSERT INTO station VALUES (?)", (mode,))
        db.execute("INSERT INTO origin VALUES (1,?)", (_origin_payload(origin),))
        db.executemany("INSERT INTO configuration VALUES (?,?)",
                       [(domain, _rows(domain, rows)) for domain, rows in zip(_DOMAINS, (fleet, swarm))])


class ActiveStationStore:
    """Open an existing prepared database. Each outer scope owns one SQLite connection."""

    def __init__(self, path: Path, mode: str, *, read_only: bool = False, _allow_upgrade: bool = False):
        self.path = Path(path).absolute()
        self.mode = mode
        self.read_only = read_only
        self._local = threading.local()
        if mode not in ("sitl", "real"):
            raise ValueError("Expected an explicit station mode")
        # Do not open/close the DB inode outside SQLite: on POSIX this can drop
        # another connection's process-owned advisory locks.
        info = self.path.lstat()
        self._identity = FileIdentity(self.path, info.st_dev, info.st_ino)
        with self._scope(write=False) as db:
            version = _schema_version(db, mode)
            if version == 1 and not _allow_upgrade:
                raise ValueError("Active station schema 1 requires a stopped upgrade. "
                                 "Run tools/mds_station_data.py upgrade with --mode, --data-root and --station-root.")
            if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("Active station database failed integrity check")
            for domain, rows in zip(_DOMAINS, self.read_pair()):
                _rows(domain, rows)
            if version == 2:
                self.read_origin()

    @classmethod
    def upgrade_from_v1(cls, path: Path, mode: str, read_legacy_origin) -> None:
        """Adopt the stopped station's override once, preserving configuration and receipts."""
        store = cls(path, mode, _allow_upgrade=True)
        with store._scope(write=True) as db:
            if _schema_version(db, mode) == 2:
                return
            encoded = _origin_payload(read_legacy_origin())
            db.execute(_ORIGIN_TABLE)
            db.execute("INSERT INTO origin VALUES (1,?)", (encoded,))
            db.execute("PRAGMA user_version=2")
            if _origin_payload(store.read_origin()) != encoded:
                raise ValueError("Upgraded station origin verification failed")

    @contextmanager
    def _scope(self, *, write):
        if write and self.read_only:
            raise ValueError("Active station is open read-only")
        db = getattr(self._local, "db", None)
        if db is not None:
            if write and not self._local.writable:
                raise ValueError("Active station snapshot is read-only")
            yield db
            return
        self._identity.require_current()
        mode = "ro" if self.read_only else "rw"
        with closing(sqlite3.connect(self.path.as_uri() + f"?mode={mode}", uri=True,
                                     timeout=10, isolation_level=None)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                raise ValueError("Active station requires DELETE journal mode")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            self._local.writable = write
            self._local.db = db
            try:
                self._identity.require_current()
                yield db
                self._identity.require_current()
                db.commit()
            finally:
                del self._local.db, self._local.writable
            self._identity.require_current()

    @contextmanager
    def snapshot(self):
        """Read multiple station records and receipts from one SQLite snapshot."""
        with self._scope(write=False):
            yield self

    @contextmanager
    def transaction(self):
        """Serialize a read/modify/write operation and isolate nested explicit scopes."""
        nested = getattr(self._local, "db", None) is not None
        with self._scope(write=True) as db:
            if not nested:
                yield self
                return
            db.execute("SAVEPOINT station_nested")
            try:
                yield self
            except BaseException:
                db.execute("ROLLBACK TO station_nested")
                raise
            finally:
                db.execute("RELEASE station_nested")

    def read(self, domain: str) -> list:
        if domain not in _DOMAINS:
            raise ValueError("Unknown active station domain")
        with self._scope(write=False) as db:
            record = db.execute("SELECT payload FROM configuration WHERE domain=?", (domain,)).fetchone()
            if record is None:
                raise ValueError("Missing active station configuration")
            rows = decode_json(record[0])
            _validate_rows(domain, rows)
            return rows

    def read_pair(self) -> tuple[list, list]:
        with self._scope(write=False):
            return self.read("fleet"), self.read("swarm")

    def read_origin(self) -> dict | None:
        with self._scope(write=False) as db:
            row = db.execute("SELECT payload FROM origin WHERE id=1").fetchone()
            if row is None:
                raise ValueError("Missing active station origin record")
            if row[0] is None:
                return None
            if not isinstance(row[0], str):
                raise ValueError("Invalid active station origin record")
            origin = decode_json(row[0])
            if origin is None:
                raise ValueError("Invalid active station origin record")
            _origin_payload(origin)
            return origin

    def write_origin(self, origin: dict) -> None:
        encoded = _origin_payload(origin)
        if encoded is None:
            raise ValueError("A station origin edit requires an explicit override")
        with self._scope(write=True) as db:
            if db.execute("UPDATE origin SET payload=? WHERE id=1", (encoded,)).rowcount != 1:
                raise ValueError("Missing active station origin record")

    def write(self, domain: str, rows: list) -> None:
        payload = _rows(domain, rows)
        with self._scope(write=True) as db:
            if domain == "fleet":
                self._retire_changed_connections(db, self.read("fleet"), rows)
            if db.execute("UPDATE configuration SET payload=? WHERE domain=?", (payload, domain)).rowcount != 1:
                raise ValueError("Missing active station configuration")

    def _retire_changed_connections(self, db, previous, current):
        # A later import can restore the same hint. That must never revive an old approval.
        for row in previous:
            if not row.get("backup_ip"):
                continue
            hw_id = str(row.get("hw_id"))
            matches = [item for item in current if str(item.get("hw_id")) == hw_id]
            if (len(matches) == 1 and (row.get("ip"), row["backup_ip"]) ==
                    (matches[0].get("ip"), matches[0].get("backup_ip"))):
                continue
            stored = db.execute("""SELECT payload FROM replacement_receipts
                WHERE json_extract(payload,'$.connection_hw_id')=? ORDER BY rowid DESC LIMIT 1""", (hw_id,)).fetchone()
            receipt = decode_json(stored[0]) if stored else {}
            if receipt.get("enabled"):
                key = f"connection:{uuid4()}"
                self.record_receipt(key, {**receipt, "enabled": False, "review_id": key,
                                          "reason": "Station fleet address binding changed"})
                self.finish_receipt(key)

    def record_receipt(self, receipt_id: str, payload: dict) -> None:
        if not isinstance(receipt_id, str) or not receipt_id or not isinstance(payload, dict):
            raise ValueError("Expected a decision receipt ID and JSON object")
        encoded = canonical_bytes(payload).decode("utf-8")
        with self._scope(write=True) as db:
            previous = db.execute("SELECT payload FROM replacement_receipts WHERE id=?", (receipt_id,)).fetchone()
            if previous is None:
                db.execute("INSERT INTO replacement_receipts VALUES (?,?,1)", (receipt_id, encoded))
            elif previous != (encoded,):
                raise ValueError("Enrollment receipt ID already identifies a different operation")

    def read_receipt(self, receipt_id: str) -> dict | None:
        with self._scope(write=False) as db:
            row = db.execute("SELECT payload FROM replacement_receipts WHERE id=?", (receipt_id,)).fetchone()
            return None if row is None else decode_json(row[0])

    def latest_enrollment_decision(self, candidate_id: str) -> dict | None:
        """Read the committed decision, including its original machine principal."""
        with self._scope(write=False) as db:
            row = db.execute("""SELECT payload FROM replacement_receipts
                WHERE json_extract(payload, '$.event.candidate_id')=?
                ORDER BY rowid DESC LIMIT 1""", (candidate_id,)).fetchone()
        return decode_json(row[0])["event"] if row is not None else None

    def enrollment_scope_review(self, candidate_id: str, project_id: str, generation: int) -> dict | None:
        """Find the existing enrollment decision authorizing this exact workspace."""
        with self._scope(write=False) as db:
            row = db.execute("""SELECT payload FROM replacement_receipts
                WHERE json_extract(payload, '$.event.candidate_id')=?
                    AND json_extract(payload, '$.event.project_scope.project_id')=?
                    AND json_extract(payload, '$.event.project_scope.workspace_generation')=?
                ORDER BY rowid DESC LIMIT 1""", (candidate_id, project_id, generation)).fetchone()
        return decode_json(row[0])["event"] if row is not None else None

    def connection_review_basis(self, candidate_id: str) -> tuple[str | None, dict | None, dict | None]:
        """Read the latest enrollment incarnation and installation-local review receipt."""
        with self._scope(write=False) as db:
            # A project-only recovery leaves the physical connection approval in scope.
            enrollment = db.execute("""SELECT id,json_extract(payload,'$.event.payload') FROM replacement_receipts
                WHERE json_extract(payload,'$.event.candidate_id')=?
                  AND (json_extract(payload,'$.configuration_review') IS NULL
                    OR json_extract(payload,'$.previous_candidate.machine_token_id')
                         IS NOT json_extract(payload,'$.event.payload.machine_token_id'))
                ORDER BY rowid DESC LIMIT 1""", (candidate_id,)).fetchone()
            review = db.execute("""SELECT payload FROM replacement_receipts
                WHERE json_extract(payload,'$.connection_candidate_id')=? ORDER BY rowid DESC LIMIT 1""",
                (candidate_id,)).fetchone()
        return (enrollment[0] if enrollment else None, decode_json(enrollment[1]) if enrollment else None,
                decode_json(review[0]) if review else None)

    def has_decision_history(self) -> bool:
        with self._scope(write=False) as db:
            return db.execute("SELECT 1 FROM replacement_receipts LIMIT 1").fetchone() is not None

    # Kept for older station bootstrap callers. The table now stores every
    # durable enrollment decision, while its original name remains part of the
    # on-disk schema and therefore cannot be renamed during a live upgrade.
    def has_replacement_history(self) -> bool:
        return self.has_decision_history()

    def pending_receipts(self) -> dict[str, dict]:
        with self._scope(write=False) as db:
            return {key: decode_json(payload) for key, payload in
                    db.execute("SELECT id,payload FROM replacement_receipts WHERE pending=1 ORDER BY rowid")}

    def finish_receipt(self, receipt_id: str) -> None:
        with self._scope(write=True) as db:
            if db.execute("UPDATE replacement_receipts SET pending=0 WHERE id=?", (receipt_id,)).rowcount != 1:
                raise ValueError("Unknown replacement receipt")
