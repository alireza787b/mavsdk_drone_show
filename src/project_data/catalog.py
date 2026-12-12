"""Transactional project revisions, audit and replayable data notifications.

No flight commands, credentials, active-runtime claims or network side effects.
DELETE/FULL avoids requiring WAL on linked runtimes whose fixed build has not
yet been established. All database work is bounded and local to this store.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import uuid

from .contracts import (RevisionConflict, SchemaVersionError, canonical_bytes,
                        content_digest, digest, identifier, label, normalize_references,
                        resource_identifier, revision_number)
from .catalog_migrations import RESOURCE_TABLES, migrate_v4
from .deployment_schema import DEPLOYMENT_SCHEMA, DEPLOYMENT_TABLES
from .delivery_schema import DELIVERY_TABLES, V5_DELIVERY_SCHEMA, V5_DELIVERY_TABLES, migrate_v6, migrate_v7
from .storage_identity import FileIdentity

from . import workspace

SCHEMA_VERSION = 15
_SCHEMA = (
    "CREATE TABLE projects (project_id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL)",
    """CREATE TABLE revisions (
        project_id TEXT NOT NULL REFERENCES projects(project_id), domain TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision > 0), digest TEXT NOT NULL,
        payload TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(project_id, domain, revision))""",
    """CREATE TABLE current_revisions (
        project_id TEXT NOT NULL, domain TEXT NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(project_id, domain),
        FOREIGN KEY(project_id, domain, revision) REFERENCES revisions(project_id, domain, revision))""",
    """CREATE TABLE revision_assets (
        project_id TEXT NOT NULL, domain TEXT NOT NULL, revision INTEGER NOT NULL,
        digest TEXT NOT NULL, PRIMARY KEY(project_id, domain, revision, digest),
        FOREIGN KEY(project_id, domain, revision) REFERENCES revisions(project_id, domain, revision))""",
    """CREATE TABLE audit_events (
        event_id INTEGER PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
        domain TEXT NOT NULL, revision INTEGER NOT NULL, action TEXT NOT NULL,
        actor TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE notification_outbox (
        event_id INTEGER PRIMARY KEY, project_id TEXT NOT NULL, domain TEXT NOT NULL,
        revision INTEGER NOT NULL, digest TEXT NOT NULL, created_at TEXT NOT NULL,
        acknowledged_at TEXT,
        FOREIGN KEY(project_id, domain, revision) REFERENCES revisions(project_id, domain, revision))""",
    "CREATE INDEX pending_notifications ON notification_outbox(acknowledged_at, event_id)",
    """CREATE TRIGGER immutable_revision_update BEFORE UPDATE ON revisions
        BEGIN SELECT RAISE(ABORT, 'revisions are immutable'); END""",
    """CREATE TRIGGER immutable_revision_delete BEFORE DELETE ON revisions
        BEGIN SELECT RAISE(ABORT, 'revisions are immutable'); END""",
    """CREATE TRIGGER immutable_audit_update BEFORE UPDATE ON audit_events
        BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END""",
    """CREATE TRIGGER immutable_audit_delete BEFORE DELETE ON audit_events
        BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END""",
)
_MIGRATE_V2 = """CREATE TABLE project_provenance (
    project_id TEXT PRIMARY KEY REFERENCES projects(project_id),
    source_project_id TEXT NOT NULL, source_snapshot_digest TEXT,
    imported_at TEXT NOT NULL, actor TEXT NOT NULL)"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def inspect_catalog_schema(connection: sqlite3.Connection) -> int:
    """Read the supported schema shape without creating or migrating anything.

    Version zero is accepted only for an empty database; the writable catalog
    constructor initializes that case, while inspection-only callers reject it.
    This is not a resource-content or database-integrity verification.
    """
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version not in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, SCHEMA_VERSION):
        raise SchemaVersionError(f"Unsupported project catalog schema {version}")
    existing = {row[0] for row in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    required = {"projects", "revisions", "current_revisions", "revision_assets",
                "audit_events", "notification_outbox"}
    if version >= 2:
        required.add("project_provenance")
    if version >= 3:
        required.update(DEPLOYMENT_TABLES)
    if version >= 4:
        required.update(RESOURCE_TABLES)
    if version == 5:
        required.update(V5_DELIVERY_TABLES)
    if version >= 6:
        required.update(DELIVERY_TABLES)
    if version >= 8:
        required.update({"project_workspace_history", "project_workspace_legacy"})
    if version >= 9:
        required.add("receiver_settings_presets")
    if version >= 10:
        required.add("station_custom_show")
    if version >= 11:
        required.add("station_skybrush_show")
    if version >= 13:
        required.add("station_hover")
    if version >= 14:
        required.update({"station_trajectory", "station_trajectory_sessions"})
    if (version == 0 and existing) or (version > 0 and not required <= existing):
        raise SchemaVersionError("Unrecognized database is not a supported catalog")
    if version >= 7 and "delivery_epoch" not in {
            row[1] for row in connection.execute("PRAGMA table_info(configuration_delivery_intents)")}:
        raise SchemaVersionError("Configuration delivery continuity schema is incomplete")
    if version >= 12:
        assignment_columns = {row[1] for row in connection.execute('PRAGMA table_info(configuration_assignments)')}
        if 'mission_source_digest' not in assignment_columns:
            raise SchemaVersionError('Configuration mission source schema is incomplete')
        if version >= 15 and 'effective_configuration_digest' not in assignment_columns:
            raise SchemaVersionError('Effective configuration assignment schema is incomplete')
    return version


def require_rollback_journal_header(descriptor: int) -> None:
    """Preflight read-only SQLite opens: a WAL reader could create sidecars."""
    header = os.pread(descriptor, 100, 0)
    if (len(header) != 100 or header[:16] != b"SQLite format 3\x00"
            or header[18:20] != b"\x01\x01"):
        raise ValueError("Project catalog requires an existing rollback-journal database")


@dataclass(frozen=True)
class _PreparedRevision:
    domain: str
    resource_id: str
    encoded: str
    actor: str
    assets: tuple[str, ...]
    digest: str
    references: tuple[dict, ...]


def _prepare_revision(domain: str, payload: dict | list, actor: str,
                      asset_digests: tuple[str, ...] | list[str], *,
                      resource_id: str = "default", references=()) -> _PreparedRevision:
    identifier(domain, domain=True)
    resource_identifier(resource_id)
    actor = label(actor, maximum=128)
    if not isinstance(payload, (dict, list)):
        raise ValueError("Revision payload must be an object or array")
    encoded = canonical_bytes(payload).decode("utf-8")
    if not isinstance(asset_digests, (tuple, list)) or len(asset_digests) > 10000:
        raise ValueError("Asset references must be a bounded sequence")
    assets = tuple(sorted({digest(value) for value in asset_digests}))
    if len(assets) != len(asset_digests):
        raise ValueError("Duplicate asset references are not permitted")
    # Hash the serialized snapshot, not caller objects that may mutate.
    references = tuple(normalize_references(references))
    revision_digest = content_digest(json.loads(encoded), assets, references)
    return _PreparedRevision(domain, resource_id, encoded, actor, assets, revision_digest, references)


def _prepare_project(name: str, project_id: str | None) -> dict:
    return {
        "project_id": identifier(project_id if project_id is not None else str(uuid.uuid4())),
        "name": label(name),
        "created_at": _now(),
    }


class ProjectCatalog:
    def __init__(self, db_path: Path, *, expected_identity: FileIdentity | None = None,
                 read_only: bool = False, compatible_read_versions: tuple[int, ...] = ()):
        """Open a pinned catalog; expected identity or read-only forbids migration.

        Path checks detect normal replacement, not privileged ABA swaps or
        attestation of SQLite's internal descriptor. Restore/replacement needs
        a stopped owner and a new explicitly verified catalog instance.
        """
        self.path = Path(db_path).absolute()
        if self.path.is_symlink() or self.path.parent.resolve() != self.path.parent:
            raise ValueError("Catalog path must not follow a symlink")
        if expected_identity is not None:
            if type(expected_identity) is not FileIdentity or expected_identity.path != self.path:
                raise ValueError("Expected catalog identity does not match this path")
            expected_identity.require_current()
        elif not read_only:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # Pin an owned no-follow handle before SQLite opens the pathname. A
        # missing file can be created only by the ordinary review constructor.
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        create = expected_identity is None and not read_only
        descriptor = os.open(self.path, flags | (os.O_CREAT if create else 0), 0o600)
        try:
            self._identity = FileIdentity.capture(self.path, descriptor=descriptor)
            if expected_identity is not None and self._identity != expected_identity:
                raise ValueError("Expected catalog identity changed before open")
            if read_only:
                require_rollback_journal_header(descriptor)
            mode = "ro" if read_only else "rw"
            self._db = sqlite3.connect(self.path.as_uri() + f"?mode={mode}", uri=True,
                                       timeout=5, isolation_level=None, check_same_thread=False)
        finally:
            os.close(descriptor)
        self._db.row_factory = sqlite3.Row
        try:
            self._identity.require_current()
            # Check before changing persistent journal settings on unknown schemas.
            version = inspect_catalog_schema(self._db)
            if read_only:
                if version != SCHEMA_VERSION and version not in compatible_read_versions:
                    raise SchemaVersionError("Read-only export/list requires the current catalog schema")
                self._db.execute("PRAGMA query_only=ON")
                self._identity.require_current()
                return
            if expected_identity is not None and version != SCHEMA_VERSION:
                raise SchemaVersionError("Bound catalog requires explicit stopped-owner schema migration")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._db.execute("PRAGMA synchronous=FULL")
            journal_pragma = "PRAGMA journal_mode" if expected_identity is not None else "PRAGMA journal_mode=DELETE"
            if self._db.execute(journal_pragma).fetchone()[0] != "delete":
                raise RuntimeError("Project catalog requires DELETE journal mode")
            with self._transaction():
                version = self._db.execute("PRAGMA user_version").fetchone()[0]
                if expected_identity is not None and version != SCHEMA_VERSION:
                    raise SchemaVersionError("Bound catalog requires explicit stopped-owner schema migration")
                if version == 0:
                    tables = self._db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                    if tables:
                        raise SchemaVersionError("Unrecognized database is not an empty catalog")
                    for statement in _SCHEMA:
                        self._db.execute(statement)
                    self._db.execute("PRAGMA user_version=1")
                    version = 1
                if version == 1:
                    self._db.execute(_MIGRATE_V2)
                    self._db.execute("PRAGMA user_version=2")
                    version = 2
                if version == 2:
                    for statement in DEPLOYMENT_SCHEMA:
                        self._db.execute(statement)
                    self._db.execute("PRAGMA user_version=3")
                    version = 3
                if version == 3:
                    migrate_v4(self._db)
                    version = 4
                if version == 4:
                    for statement in V5_DELIVERY_SCHEMA:
                        self._db.execute(statement)
                    self._db.execute("PRAGMA user_version=5")
                    version = 5
                if version == 5:
                    migrate_v6(self._db)
                    version = 6
                if version == 6:
                    migrate_v7(self._db)
                    version = 7
                if version == 7:
                    workspace.migrate_v8(self)
                    version = 8
                if version == 8:
                    self._db.execute("""CREATE TABLE receiver_settings_presets (
                        runtime_mode TEXT NOT NULL, hw_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
                        node_uuid TEXT NOT NULL, stage_id TEXT NOT NULL UNIQUE,
                        project_id TEXT NOT NULL, workspace_generation INTEGER NOT NULL
                            REFERENCES project_workspace_history(generation),
                        revision INTEGER NOT NULL, actor TEXT NOT NULL,
                        domain TEXT NOT NULL DEFAULT 'settings-preset' CHECK(domain='settings-preset'),
                        resource_id TEXT NOT NULL DEFAULT 'default' CHECK(resource_id='default'),
                        PRIMARY KEY(runtime_mode, hw_id, candidate_id, node_uuid),
                        FOREIGN KEY(project_id,domain,resource_id,revision)
                            REFERENCES revisions(project_id,domain,resource_id,revision))""")
                    self._db.execute("PRAGMA user_version=9")
                    version = 9
                for prior, table in ((9, "station_custom_show"), (10, "station_skybrush_show")):
                    if version != prior:
                        continue
                    self._db.execute(f"""CREATE TABLE {table} (
                        id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL CHECK(revision>=0),
                        current_package TEXT, previous_package TEXT, actor TEXT,
                        CHECK((revision=0 AND current_package IS NULL AND previous_package IS NULL)
                           OR (revision>0 AND current_package IS NOT NULL AND actor IS NOT NULL)))""")
                    self._db.execute(f"INSERT INTO {table}(id,revision) VALUES(1,0)")
                    version = prior + 1
                    self._db.execute(f"PRAGMA user_version={version}")
                if version == 11:
                    self._db.execute('''ALTER TABLE configuration_assignments ADD COLUMN mission_source_digest TEXT
                        CHECK(mission_source_digest IS NULL OR (length(mission_source_digest)=64
                            AND mission_source_digest NOT GLOB '*[^0-9a-f]*'))''')
                    version = 12
                    self._db.execute('PRAGMA user_version=12')
                for prior, table in ((12, "station_hover"), (13, "station_trajectory")):
                    if version != prior:
                        continue
                    self._db.execute(f"""CREATE TABLE {table} (
                        id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL CHECK(revision>=0),
                        current_package TEXT, previous_package TEXT, actor TEXT,
                        CHECK((revision=0 AND current_package IS NULL AND previous_package IS NULL)
                           OR (revision>0 AND current_package IS NOT NULL AND actor IS NOT NULL)))""")
                    self._db.execute(f"INSERT INTO {table}(id,revision) VALUES(1,0)")
                    if prior == 13:
                        self._db.execute("""CREATE TABLE station_trajectory_sessions (
                            session_id TEXT PRIMARY KEY NOT NULL, package_digest TEXT NOT NULL)""")
                    version = prior + 1
                    self._db.execute(f"PRAGMA user_version={version}")
                if version == 14:
                    self._db.execute('''ALTER TABLE configuration_assignments
                        ADD COLUMN effective_configuration_digest TEXT
                        CHECK(effective_configuration_digest IS NULL OR (length(effective_configuration_digest)=64
                            AND effective_configuration_digest NOT GLOB '*[^0-9a-f]*'))''')
                    version = 15
                    self._db.execute('PRAGMA user_version=15')
                if version != SCHEMA_VERSION:
                    raise SchemaVersionError(f"Unsupported project catalog schema {version}")
        except BaseException:
            self._db.close()
            raise

    def require_storage_current(self) -> None:
        with self._lock:
            self._identity.require_current()

    @contextmanager
    def _access(self):
        with self._lock:
            self._identity.require_current()
            yield
            # A failure after COMMIT is uncertain completion, not permission
            # to retry a mutation or claim a successful persistence receipt.
            self._identity.require_current()

    @contextmanager
    def _transaction(self, *, write: bool = True):
        with self._access():
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield
                self._identity.require_current()
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def create_project(self, name: str, *, project_id: str | None = None) -> dict:
        result = _prepare_project(name, project_id)
        with self._transaction():
            self._insert_project(result)
        return result

    def _insert_project(self, project: dict) -> None:
        self._db.execute("INSERT INTO projects VALUES (:project_id, :name, :created_at)", project)

    def import_project(self, name: str, resources: list[dict], *, actor: str,
                       project_id: str | None = None,
                       source_project_id: str | None = None,
                       source_snapshot_digest: str | None = None) -> dict:
        """Create a new project and all initial heads in one transaction.

        This is a storage primitive, not a domain-validation or adoption API.
        The application service owns typed validation and asset verification.
        Source identity records lineage only, never local installation authority.
        """
        project = _prepare_project(name, project_id)
        actor = label(actor, maximum=128)
        if source_project_id is not None:
            identifier(source_project_id)
        if source_snapshot_digest is not None:
            digest(source_snapshot_digest)
            if source_project_id is None:
                raise ValueError("Source snapshot digest requires source project identity")
        if not isinstance(resources, list) or not resources:
            raise ValueError("Import requires a nonempty resource list")
        prepared = []
        domains = set()
        for resource in resources:
            if (not isinstance(resource, dict)
                    or not {"domain", "payload"} <= resource.keys()
                    or resource.keys() - {"domain", "payload", "assets"}):
                raise ValueError("Import resource requires only domain, payload and optional assets")
            assets = resource.get("assets", [])
            if not isinstance(assets, list):
                raise ValueError("Imported asset references must be a list")
            revision = _prepare_revision(resource["domain"], resource["payload"], actor, assets)
            if revision.domain in domains:
                raise ValueError("Imported resource domains must be unique")
            domains.add(revision.domain)
            prepared.append(revision)
        with self._transaction():
            self._insert_project(project)
            if source_project_id is not None:
                self._db.execute("INSERT INTO project_provenance VALUES (?, ?, ?, ?, ?)",
                                 (project["project_id"], source_project_id, source_snapshot_digest,
                                  project["created_at"], actor))
            saved = [self._insert_revision(project["project_id"], revision, None) for revision in prepared]
        return {"project": project, "resources": saved}

    def snapshot(self, project_id: str) -> dict:
        """Read coherent current heads and lineage, without deployment authority."""
        with self._transaction(write=False):
            return self._snapshot_in_transaction(project_id)

    def _snapshot_in_transaction(self, project_id: str) -> dict:
        self._require_project(project_id)
        project = dict(self._db.execute(
            "SELECT * FROM projects WHERE project_id=?", (project_id,)).fetchone())
        rows = self._db.execute("""SELECT r.* FROM revisions r JOIN current_revisions c
            USING(project_id, domain, resource_id, revision)
            WHERE c.project_id=? ORDER BY r.domain, r.resource_id""", (project_id,)).fetchall()
        resources = [self._decode_revision(row) for row in rows]
        provenance = self._db.execute(
            "SELECT source_project_id, source_snapshot_digest FROM project_provenance WHERE project_id=?",
            (project_id,)).fetchone()
        return {"project": project, "resources": resources,
                "source_project_id": provenance[0] if provenance is not None else None,
                "source_snapshot_digest": provenance[1] if provenance is not None else None}

    def graph_snapshot(self, project_id: str) -> dict:
        """Current heads and exact pinned dependency closure in one read transaction."""
        from .catalog_graph import graph_snapshot
        return graph_snapshot(self, project_id)

    def import_graph(self, name: str, resources: list[dict], heads: list[dict], *, actor: str,
                     project_id: str | None = None, source_project_id: str | None = None,
                     source_snapshot_digest: str | None = None) -> dict:
        """Atomically import an inactive graph, preserving explicit revision numbers."""
        from .catalog_graph import import_graph
        return import_graph(self, name, resources, heads, actor=actor, project_id=project_id,
                            source_project_id=source_project_id, source_snapshot_digest=source_snapshot_digest)

    def list_projects(self) -> list[dict]:
        with self._access():
            return [dict(row) for row in self._db.execute(
                "SELECT * FROM projects ORDER BY created_at, project_id")]

    def bundle_import_receipt(self, project_id: str) -> dict | None:
        """Look up a saved bundle copy without reading its configuration."""
        identifier(project_id)
        with self._access():
            row = self._db.execute(
                """SELECT p.project_id, p.name, v.source_snapshot_digest
                FROM projects p JOIN project_provenance v USING (project_id)
                WHERE p.project_id=? AND v.source_snapshot_digest IS NOT NULL""", (project_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def _require_project(self, project_id: str) -> None:
        identifier(project_id)
        if self._db.execute("SELECT 1 FROM projects WHERE project_id=?", (project_id,)).fetchone() is None:
            raise LookupError("Project not found")

    def _decode_revision(self, row: sqlite3.Row) -> dict:
        result = dict(row)
        result["payload"] = json.loads(result["payload"])
        key = (result["project_id"], result["domain"], result["resource_id"], result["revision"])
        result["assets"] = [item[0] for item in self._db.execute(
            "SELECT digest FROM revision_assets WHERE project_id=? AND domain=? AND resource_id=? AND revision=? ORDER BY digest",
            key)]
        result["references"] = [dict(item) for item in self._db.execute(
            """SELECT ref_domain AS domain, ref_resource_id AS resource_id, ref_revision AS revision
            FROM revision_references WHERE project_id=? AND domain=? AND resource_id=? AND revision=?
            ORDER BY ref_domain, ref_resource_id, ref_revision""", key)]
        return result

    def get_current(self, project_id: str, domain: str, *, resource_id: str = "default") -> dict | None:
        identifier(domain, domain=True)
        resource_identifier(resource_id)
        with self._access():
            self._require_project(project_id)
            row = self._db.execute("""SELECT r.* FROM revisions r JOIN current_revisions c
                USING(project_id, domain, resource_id, revision)
                WHERE c.project_id=? AND c.domain=? AND c.resource_id=?""",
                                   (project_id, domain, resource_id)).fetchone()
            return self._decode_revision(row) if row is not None else None

    def get_revision(self, project_id: str, domain: str, revision: int, *,
                     resource_id: str = "default") -> dict | None:
        identifier(domain, domain=True)
        resource_identifier(resource_id)
        revision_number(revision)
        with self._access():
            self._require_project(project_id)
            row = self._db.execute("""SELECT * FROM revisions
                WHERE project_id=? AND domain=? AND resource_id=? AND revision=?""",
                                   (project_id, domain, resource_id, revision)).fetchone()
            return self._decode_revision(row) if row is not None else None

    def save_revision(self, project_id: str, domain: str, payload: dict | list, *,
                      expected_revision: int | None, actor: str,
                      asset_digests: tuple[str, ...] = (), resource_id: str = "default",
                      references=(), expected_workspace_generation: int | None = None,
                      check_saved_revision: Callable[[dict], None] | None = None) -> dict:
        identifier(project_id)
        if expected_revision is not None:
            revision_number(expected_revision)
        prepared = _prepare_revision(domain, payload, actor, asset_digests,
                                     resource_id=resource_id, references=references)
        with self._transaction():
            workspace.check_edit(self, project_id, expected_workspace_generation)
            saved = self._insert_revision(project_id, prepared, expected_revision)
            if check_saved_revision is not None:
                check_saved_revision(saved)
            return saved

    def _insert_revision(self, project_id: str, prepared: _PreparedRevision,
                         expected_revision: int | None) -> dict:
        """Insert a prepared snapshot; caller owns the surrounding transaction."""
        self._require_project(project_id)
        domain, resource_id = prepared.domain, prepared.resource_id
        current = self._db.execute(
            "SELECT revision FROM current_revisions WHERE project_id=? AND domain=? AND resource_id=?",
            (project_id, domain, resource_id)).fetchone()
        previous = current[0] if current is not None else None
        if previous != expected_revision:
            raise RevisionConflict(f"Reviewed revision {expected_revision!r} differs from current {previous!r}")
        maximum = self._db.execute(
            "SELECT MAX(revision) FROM revisions WHERE project_id=? AND domain=? AND resource_id=?",
            (project_id, domain, resource_id)).fetchone()[0]
        return self._insert_prepared_revision(project_id, prepared, (maximum or 0) + 1, set_head=True)

    def _insert_prepared_revision(self, project_id: str, prepared: _PreparedRevision,
                                  revision: int, *, set_head: bool) -> dict:
        """Insert explicit revision; caller validates graph/CAS and owns transaction."""
        revision_number(revision)
        domain, resource_id = prepared.domain, prepared.resource_id
        for reference in prepared.references:
            if self._db.execute("""SELECT 1 FROM revisions
                WHERE project_id=? AND domain=? AND resource_id=? AND revision=?""",
                (project_id, reference["domain"], reference["resource_id"], reference["revision"])).fetchone() is None:
                raise ValueError("Referenced revision does not exist in this project")
        created = _now()
        self._db.execute("INSERT INTO resources VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                         (project_id, domain, resource_id, created))
        self._db.execute("INSERT INTO revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (project_id, domain, resource_id, revision, prepared.digest, prepared.encoded, prepared.actor, created))
        self._db.executemany("INSERT INTO revision_assets VALUES (?, ?, ?, ?, ?)",
                             [(project_id, domain, resource_id, revision, asset) for asset in prepared.assets])
        self._db.executemany("INSERT INTO revision_references VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(project_id, domain, resource_id, revision, ref["domain"], ref["resource_id"], ref["revision"])
             for ref in prepared.references])
        if set_head:
            self._db.execute("""INSERT INTO current_revisions VALUES (?, ?, ?, ?)
                ON CONFLICT(project_id, domain, resource_id) DO UPDATE SET revision=excluded.revision""",
                             (project_id, domain, resource_id, revision))
        self._db.execute("INSERT INTO audit_events VALUES (NULL, ?, ?, ?, ?, 'save_revision', ?, ?)",
                         (project_id, domain, resource_id, revision, prepared.actor, created))
        self._db.execute("INSERT INTO notification_outbox VALUES (NULL, ?, ?, ?, ?, ?, ?, NULL)",
                         (project_id, domain, resource_id, revision, prepared.digest, created))
        row = self._db.execute(
            "SELECT * FROM revisions WHERE project_id=? AND domain=? AND resource_id=? AND revision=?",
            (project_id, domain, resource_id, revision)).fetchone()
        return self._decode_revision(row)

    def list_revisions(self, project_id: str, domain: str, *, resource_id: str = "default") -> list[dict]:
        identifier(domain, domain=True)
        resource_identifier(resource_id)
        with self._access():
            self._require_project(project_id)
            rows = self._db.execute(
                "SELECT * FROM revisions WHERE project_id=? AND domain=? AND resource_id=? ORDER BY revision",
                (project_id, domain, resource_id)).fetchall()
            return [self._decode_revision(row) for row in rows]

    def audit(self, project_id: str) -> list[dict]:
        with self._access():
            self._require_project(project_id)
            return [dict(row) for row in self._db.execute(
                "SELECT * FROM audit_events WHERE project_id=? ORDER BY event_id", (project_id,))]

    def pending_events(self, limit: int = 100) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Event limit must be between 1 and 1000")
        with self._access():
            return [dict(row) for row in self._db.execute(
                "SELECT * FROM notification_outbox WHERE acknowledged_at IS NULL ORDER BY event_id LIMIT ?",
                (limit,))]

    def ack_event(self, event_id: int) -> None:
        if type(event_id) is not int or event_id < 1:
            raise ValueError("Expected a positive event ID")
        with self._transaction():
            self._db.execute("""UPDATE notification_outbox SET acknowledged_at=?
                WHERE event_id=? AND acknowledged_at IS NULL""", (_now(), event_id))

    @contextmanager
    def backup_asset_pins(self) -> Iterator[Iterator[str]]:
        """Stream distinct pins from one checked snapshot, including history.

        For offline backup verification only. Keep the read transaction open
        through consumption so the catalog check and pin set cannot diverge.
        """
        with self._transaction(write=False):
            self._require_backup_integrity()
            cursor = self._db.execute("""SELECT digest FROM revision_assets
                UNION SELECT projection_asset_digest FROM configuration_delivery_intents""")
            try:
                yield (digest(row[0]) for row in cursor)
            finally:
                cursor.close()

    def _require_backup_integrity(self) -> None:
        """Check the caller's existing offline read transaction."""
        if self._db.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok":
            raise ValueError("Catalog backup failed SQLite integrity verification")
        if self._db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise ValueError("Catalog backup contains invalid foreign keys")

    def backup(self, destination: Path) -> None:
        """Publish a consistent no-clobber catalog snapshot, not a full project export."""
        self.require_storage_current()
        target = Path(destination).absolute()
        if target == self.path or target.is_symlink() or target.exists():
            raise ValueError("Backup destination must be a new file")
        if target.parent.resolve() != target.parent:
            raise ValueError("Backup destination must not follow symlinks")
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".catalog-backup-", dir=target.parent)
        os.close(descriptor)
        try:
            with self._access():
                output = sqlite3.connect(temporary)
                try:
                    self._db.backup(output)
                    if output.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise RuntimeError("Catalog backup failed integrity verification")
                finally:
                    output.close()
            with open(temporary, "rb") as stream:
                os.fsync(stream.fileno())
            self.require_storage_current()
            os.link(temporary, target)
            parent_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
            # Failure after publication is uncertain completion, never a
            # successful backup receipt for a replaced source catalog.
            self.require_storage_current()
        finally:
            os.unlink(temporary)
