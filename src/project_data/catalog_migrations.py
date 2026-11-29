"""Transactional v3 → v4 resource identity migration.

The caller owns one write transaction with foreign keys enabled. Historical
tables are renamed, copied byte-for-byte and dropped child-first; no connection
PRAGMA disables foreign keys and no executescript commits the migration early.
"""
from .deployment_schema import RESOURCE_ASSIGNMENT_SCHEMA

RESOURCE_TABLES = frozenset({"resources", "revision_references"})

RESOURCE_SCHEMA = (
    """CREATE TABLE resources (
        project_id TEXT NOT NULL REFERENCES projects(project_id), domain TEXT NOT NULL,
        resource_id TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(project_id, domain, resource_id))""",
    """CREATE TABLE revisions (
        project_id TEXT NOT NULL, domain TEXT NOT NULL, resource_id TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision > 0), digest TEXT NOT NULL,
        payload TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(project_id, domain, resource_id, revision),
        FOREIGN KEY(project_id, domain, resource_id) REFERENCES resources(project_id, domain, resource_id))""",
    """CREATE TABLE current_revisions (
        project_id TEXT NOT NULL, domain TEXT NOT NULL, resource_id TEXT NOT NULL, revision INTEGER NOT NULL,
        PRIMARY KEY(project_id, domain, resource_id),
        FOREIGN KEY(project_id, domain, resource_id, revision)
            REFERENCES revisions(project_id, domain, resource_id, revision))""",
    """CREATE TABLE revision_assets (
        project_id TEXT NOT NULL, domain TEXT NOT NULL, resource_id TEXT NOT NULL, revision INTEGER NOT NULL,
        digest TEXT NOT NULL, PRIMARY KEY(project_id, domain, resource_id, revision, digest),
        FOREIGN KEY(project_id, domain, resource_id, revision)
            REFERENCES revisions(project_id, domain, resource_id, revision))""",
    """CREATE TABLE revision_references (
        project_id TEXT NOT NULL, domain TEXT NOT NULL, resource_id TEXT NOT NULL, revision INTEGER NOT NULL,
        ref_domain TEXT NOT NULL, ref_resource_id TEXT NOT NULL, ref_revision INTEGER NOT NULL,
        PRIMARY KEY(project_id, domain, resource_id, revision, ref_domain, ref_resource_id, ref_revision),
        FOREIGN KEY(project_id, domain, resource_id, revision)
            REFERENCES revisions(project_id, domain, resource_id, revision),
        FOREIGN KEY(project_id, ref_domain, ref_resource_id, ref_revision)
            REFERENCES revisions(project_id, domain, resource_id, revision))""",
    """CREATE TABLE audit_events (
        event_id INTEGER PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
        domain TEXT NOT NULL, resource_id TEXT NOT NULL, revision INTEGER NOT NULL, action TEXT NOT NULL,
        actor TEXT NOT NULL, created_at TEXT NOT NULL)""",
    """CREATE TABLE notification_outbox (
        event_id INTEGER PRIMARY KEY, project_id TEXT NOT NULL, domain TEXT NOT NULL, resource_id TEXT NOT NULL,
        revision INTEGER NOT NULL, digest TEXT NOT NULL, created_at TEXT NOT NULL, acknowledged_at TEXT,
        FOREIGN KEY(project_id, domain, resource_id, revision)
            REFERENCES revisions(project_id, domain, resource_id, revision))""",
    "CREATE INDEX pending_notifications ON notification_outbox(acknowledged_at, event_id)",
)


def _immutable(db, table, prefix, message):
    for action in ("UPDATE", "DELETE"):
        db.execute(f"CREATE TRIGGER {prefix}_{action.lower()} BEFORE {action} ON {table} "
                   f"BEGIN SELECT RAISE(ABORT, '{message}'); END")


def migrate_v4(db):
    """Preserve legacy values, event IDs, heads and pinned assignments exactly."""
    tables = ("revisions", "current_revisions", "revision_assets", "audit_events",
              "notification_outbox", "configuration_assignments", "configuration_assignment_head")
    for prefix in ("immutable_revision", "immutable_audit", "immutable_assignment"):
        for action in ("update", "delete"):
            db.execute(f"DROP TRIGGER IF EXISTS {prefix}_{action}")
    db.execute("DROP INDEX pending_notifications")
    for table in tables:
        db.execute(f"ALTER TABLE {table} RENAME TO _v3_{table}")
    for statement in RESOURCE_SCHEMA + RESOURCE_ASSIGNMENT_SCHEMA:
        db.execute(statement)
    db.execute("""INSERT INTO resources SELECT project_id, domain, 'default', MIN(created_at)
        FROM _v3_revisions GROUP BY project_id, domain""")
    db.execute("""INSERT INTO revisions SELECT project_id, domain, 'default', revision, digest,
        payload, actor, created_at FROM _v3_revisions""")
    db.execute("""INSERT INTO current_revisions SELECT project_id, domain, 'default', revision
        FROM _v3_current_revisions""")
    db.execute("""INSERT INTO revision_assets SELECT project_id, domain, 'default', revision, digest
        FROM _v3_revision_assets""")
    db.execute("""INSERT INTO audit_events SELECT event_id, project_id, domain, 'default', revision,
        action, actor, created_at FROM _v3_audit_events""")
    db.execute("""INSERT INTO notification_outbox SELECT event_id, project_id, domain, 'default', revision,
        digest, created_at, acknowledged_at FROM _v3_notification_outbox""")
    db.execute("""INSERT INTO configuration_assignments SELECT deployment_id, generation, project_id,
        domain, 'default', resource_revision, actor, created_at FROM _v3_configuration_assignments""")
    db.execute("INSERT INTO configuration_assignment_head SELECT * FROM _v3_configuration_assignment_head")
    for table in ("configuration_assignment_head", "configuration_assignments", "notification_outbox",
                  "revision_assets", "current_revisions", "audit_events", "revisions"):
        db.execute(f"DROP TABLE _v3_{table}")
    _immutable(db, "revisions", "immutable_revision", "revisions are immutable")
    _immutable(db, "audit_events", "immutable_audit", "audit is append-only")
    _immutable(db, "resources", "immutable_resource", "resource identities are immutable")
    _immutable(db, "revision_references", "immutable_reference", "revision references are immutable")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Catalog resource migration found invalid foreign keys")
    db.execute("PRAGMA user_version=4")
