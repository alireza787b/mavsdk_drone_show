"""Atomic import and migration contracts, using disposable local state only."""

from copy import deepcopy
import sqlite3

import pytest

from src.project_data.catalog import SCHEMA_VERSION, ProjectCatalog
from src.project_data.contracts import SchemaVersionError, content_digest


_TABLES = (
    "projects", "revisions", "current_revisions", "revision_assets", "audit_events",
    "notification_outbox", "project_provenance",
)

# Independent historical v1 fixture: no provenance or new import code involved.
_V1_SCHEMA = """
CREATE TABLE projects (project_id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE revisions (
    project_id TEXT NOT NULL REFERENCES projects(project_id), domain TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK(revision > 0), digest TEXT NOT NULL,
    payload TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL,
    PRIMARY KEY(project_id, domain, revision));
CREATE TABLE current_revisions (
    project_id TEXT NOT NULL, domain TEXT NOT NULL, revision INTEGER NOT NULL,
    PRIMARY KEY(project_id, domain),
    FOREIGN KEY(project_id, domain, revision) REFERENCES revisions(project_id, domain, revision));
CREATE TABLE revision_assets (
    project_id TEXT NOT NULL, domain TEXT NOT NULL, revision INTEGER NOT NULL,
    digest TEXT NOT NULL, PRIMARY KEY(project_id, domain, revision, digest),
    FOREIGN KEY(project_id, domain, revision) REFERENCES revisions(project_id, domain, revision));
CREATE TABLE audit_events (
    event_id INTEGER PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
    domain TEXT NOT NULL, revision INTEGER NOT NULL, action TEXT NOT NULL,
    actor TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE notification_outbox (
    event_id INTEGER PRIMARY KEY, project_id TEXT NOT NULL, domain TEXT NOT NULL,
    revision INTEGER NOT NULL, digest TEXT NOT NULL, created_at TEXT NOT NULL,
    acknowledged_at TEXT,
    FOREIGN KEY(project_id, domain, revision) REFERENCES revisions(project_id, domain, revision));
CREATE INDEX pending_notifications ON notification_outbox(acknowledged_at, event_id);
CREATE TRIGGER immutable_revision_update BEFORE UPDATE ON revisions
    BEGIN SELECT RAISE(ABORT, 'revisions are immutable'); END;
CREATE TRIGGER immutable_revision_delete BEFORE DELETE ON revisions
    BEGIN SELECT RAISE(ABORT, 'revisions are immutable'); END;
CREATE TRIGGER immutable_audit_update BEFORE UPDATE ON audit_events
    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
CREATE TRIGGER immutable_audit_delete BEFORE DELETE ON audit_events
    BEGIN SELECT RAISE(ABORT, 'audit is append-only'); END;
PRAGMA user_version=1;
"""


@pytest.fixture
def catalog(tmp_path):
    instance = ProjectCatalog(tmp_path / "projects.sqlite3")
    yield instance
    instance.close()


def _resources():
    return [
        {"domain": "fleet", "payload": {"schema_version": 1, "data": []},
         "assets": ["b" * 64, "a" * 64]},
        {"domain": "swarm", "payload": {"schema_version": 1, "data": []}},
    ]


def _rows(path, *, legacy_columns=False):
    with sqlite3.connect(path) as connection:
        existing = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        result = {}
        for table in _TABLES:
            if table in existing:
                columns = [row[1] for row in connection.execute(f"PRAGMA table_info({table})")
                           if not legacy_columns or row[1] != "resource_id"]
                result[table] = connection.execute(f"SELECT {', '.join(columns)} FROM {table} ORDER BY rowid").fetchall()
        return result


def test_import_creates_new_project_with_initial_heads_and_lineage(catalog):
    resources = _resources()
    original = deepcopy(resources)
    result = catalog.import_project(
        "Imported", resources, actor="operator-a", project_id="new-project",
        source_project_id="source-project", source_snapshot_digest="c" * 64,
    )
    assert resources == original
    assert result["project"]["project_id"] == "new-project"
    assert result["project"]["name"] == "Imported"
    assert [row["domain"] for row in result["resources"]] == ["fleet", "swarm"]
    assert all(row["revision"] == 1 for row in result["resources"])
    for revision in result["resources"]:
        assert revision == catalog.get_current("new-project", revision["domain"])
        assert revision["actor"] == "operator-a"
        assert revision["digest"] == content_digest(revision["payload"], tuple(revision["assets"]))
    assert result["resources"][0]["assets"] == ["a" * 64, "b" * 64]
    assert len(catalog.audit("new-project")) == 2
    assert len(catalog.pending_events()) == 2
    with sqlite3.connect(catalog.path) as connection:
        provenance = connection.execute("SELECT * FROM project_provenance").fetchone()
    assert provenance == (
        "new-project", "source-project", "c" * 64, result["project"]["created_at"], "operator-a"
    )


def test_import_without_lineage_generates_fresh_identity_and_no_provenance(catalog):
    result = catalog.import_project("Imported", _resources(), actor="operator-a")
    assert result["project"]["project_id"]
    assert result["project"]["project_id"] != "source-project"
    assert _rows(catalog.path)["project_provenance"] == []
    snapshot = catalog.snapshot(result["project"]["project_id"])
    assert snapshot["source_project_id"] is None
    assert snapshot["source_snapshot_digest"] is None


def test_source_project_without_snapshot_digest_is_supported(catalog):
    imported = catalog.import_project(
        "Imported", _resources(), actor="operator-a", source_project_id="source-project"
    )
    snapshot = catalog.snapshot(imported["project"]["project_id"])
    assert snapshot["source_project_id"] == "source-project"
    assert snapshot["source_snapshot_digest"] is None


def test_second_resource_failure_rolls_back_project_every_record_and_lineage(catalog):
    before = _rows(catalog.path)
    with sqlite3.connect(catalog.path) as connection:
        connection.execute(
            "CREATE TRIGGER reject_second_import BEFORE INSERT ON notification_outbox "
            "WHEN NEW.domain='swarm' BEGIN SELECT RAISE(ABORT, 'second resource failed'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="second resource failed"):
        catalog.import_project(
            "Imported", _resources(), actor="operator-a", project_id="new-project",
            source_project_id="source-project", source_snapshot_digest="c" * 64,
        )
    assert _rows(catalog.path) == before
    assert all(not rows for rows in before.values())
    with sqlite3.connect(catalog.path) as connection:
        connection.execute("DROP TRIGGER reject_second_import")
    # The failed transaction released its write lock and consumed no identities.
    assert catalog.import_project(
        "Retry", _resources(), actor="operator-a", project_id="new-project"
    )["project"]["project_id"] == "new-project"


def test_duplicate_import_identity_preserves_existing_project_and_history(catalog):
    catalog.import_project(
        "Original", _resources(), actor="original-actor", project_id="existing",
        source_project_id="original-source",
    )
    before = _rows(catalog.path)
    with pytest.raises(sqlite3.IntegrityError):
        catalog.import_project(
            "Replacement", _resources(), actor="new-actor", project_id="existing",
            source_project_id="new-source",
        )
    assert _rows(catalog.path) == before


@pytest.mark.parametrize("resources", [
    [], None, {}, (), [None], [{}], [{"domain": "fleet"}], [{"payload": {}}],
    [{"domain": "fleet", "payload": {}, "active": True}],
    [{"domain": "fleet", "payload": None}],
    [{"domain": "../escape", "payload": {}}],
    [{"domain": "fleet", "payload": {}, "assets": ()}],
    [{"domain": "fleet", "payload": {}, "assets": ["invalid"]}],
    [{"domain": "fleet", "payload": {}, "assets": ["a" * 64, "a" * 64]}],
    [{"domain": "fleet", "payload": {}}, {"domain": "fleet", "payload": []}],
    [{"domain": "fleet", "payload": {}}, {"domain": "swarm", "payload": {"bad": float("nan")}}],
    [{"domain": "fleet", "payload": {}}, {"domain": "swarm", "payload": {"large": "x" * (2 * 1024 * 1024)}}],
])
def test_invalid_import_resources_reject_before_any_mutation(catalog, resources):
    before = _rows(catalog.path)
    with pytest.raises(ValueError):
        catalog.import_project("Imported", resources, actor="operator-a", project_id="new-project")
    assert _rows(catalog.path) == before


@pytest.mark.parametrize("metadata", [
    {"name": ""}, {"actor": ""}, {"project_id": "../escape"},
    {"source_project_id": "../escape"}, {"source_snapshot_digest": "invalid"},
    {"source_snapshot_digest": "a" * 64},
])
def test_invalid_import_metadata_rejects_without_any_mutation(catalog, metadata):
    arguments = {"name": "Imported", "actor": "operator-a", "project_id": "new-project"} | metadata
    before = _rows(catalog.path)
    with pytest.raises(ValueError):
        catalog.import_project(resources=_resources(), **arguments)
    assert _rows(catalog.path) == before


def test_all_resources_prepared_before_write_transaction(catalog):
    begin = []
    catalog._db.set_trace_callback(begin.append)
    resources = _resources()
    resources[1]["payload"] = {"unsupported": object()}
    with pytest.raises(ValueError):
        catalog.import_project("Imported", resources, actor="operator-a")
    assert not any(statement.upper().startswith("BEGIN") for statement in begin)


def test_snapshot_is_project_scoped_current_only_and_detached(catalog):
    result = catalog.import_project(
        "Imported", _resources(), actor="operator-a", project_id="project-a",
        source_project_id="source-project", source_snapshot_digest="c" * 64,
    )
    catalog.create_project("Other", project_id="project-b")
    catalog.save_revision("project-b", "fleet", {"private": True}, expected_revision=None, actor="operator-b")
    current = catalog.save_revision(
        "project-a", "fleet", {"data": [1]}, expected_revision=1,
        actor="operator-a", asset_digests=("d" * 64,),
    )
    snapshot = catalog.snapshot("project-a")
    assert set(snapshot) == {"project", "resources", "source_project_id", "source_snapshot_digest"}
    assert snapshot["project"] == result["project"]
    assert snapshot["source_project_id"] == "source-project"
    assert snapshot["source_snapshot_digest"] == "c" * 64
    assert [row["domain"] for row in snapshot["resources"]] == ["fleet", "swarm"]
    assert snapshot["resources"][0] == current
    assert all(row["project_id"] == "project-a" for row in snapshot["resources"])
    snapshot["resources"][0]["payload"]["data"].append(2)
    snapshot["resources"][0]["assets"].clear()
    assert catalog.get_current("project-a", "fleet") == current


def test_snapshot_uses_one_short_read_transaction_and_no_mutation(catalog):
    imported = catalog.import_project("Imported", _resources(), actor="operator-a")
    before = _rows(catalog.path)
    statements = []
    catalog._db.set_trace_callback(statements.append)
    catalog.snapshot(imported["project"]["project_id"])
    assert statements[0] == "BEGIN"
    assert statements[-1] == "COMMIT"
    assert sum(statement == "BEGIN" for statement in statements) == 1
    assert any("revision_assets" in statement for statement in statements[1:-1])
    assert any("project_provenance" in statement for statement in statements[1:-1])
    assert _rows(catalog.path) == before
    assert not catalog._db.in_transaction


def test_snapshot_unknown_project_raises_and_releases_transaction(catalog):
    with pytest.raises(LookupError):
        catalog.snapshot("missing-project")
    assert not catalog._db.in_transaction
    project = catalog.create_project("After failed read")
    assert catalog.snapshot(project["project_id"])["resources"] == []


def test_v1_migration_preserves_history_heads_assets_audit_and_outbox(tmp_path):
    path = tmp_path / "v1.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.executescript(_V1_SCHEMA)
        connection.execute("INSERT INTO projects VALUES ('legacy-project', 'Legacy', 'before-migration')")
        for revision in (1, 2):
            revision_digest = content_digest({"value": revision}, ("a" * 64,))
            connection.execute("INSERT INTO revisions VALUES (?, ?, ?, ?, ?, ?, ?)", (
                "legacy-project", "fleet", revision, revision_digest,
                '{"value":' + str(revision) + '}', "legacy-actor", "before-migration",
            ))
            connection.execute("INSERT INTO revision_assets VALUES (?, ?, ?, ?)",
                               ("legacy-project", "fleet", revision, "a" * 64))
            connection.execute("INSERT INTO audit_events VALUES (?, ?, ?, ?, ?, ?, ?)", (
                revision, "legacy-project", "fleet", revision, "save_revision", "legacy-actor", "before-migration",
            ))
            connection.execute("INSERT INTO notification_outbox VALUES (?, ?, ?, ?, ?, ?, ?)", (
                revision, "legacy-project", "fleet", revision, revision_digest, "before-migration",
                "acknowledged" if revision == 1 else None,
            ))
        connection.execute("INSERT INTO current_revisions VALUES ('legacy-project', 'fleet', 2)")
        old_schema = connection.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
    before = _rows(path)
    migrated = ProjectCatalog(path)
    try:
        assert {table: rows for table, rows in _rows(path, legacy_columns=True).items()
                if table != "project_provenance"} == before
        assert _rows(path)["project_provenance"] == []
        assert migrated.get_current("legacy-project", "fleet")["revision"] == 2
        assert len(migrated.list_revisions("legacy-project", "fleet")) == 2
        assert [event["event_id"] for event in migrated.pending_events()] == [2]
        assert migrated.snapshot("legacy-project")["source_project_id"] is None
        with sqlite3.connect(path) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
            new_schema = connection.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
            assert {name for name, _ in old_schema} <= {name for name, _ in new_schema}
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        migrated.import_project("New after migration", _resources(), actor="operator-a")
    finally:
        migrated.close()
    reopened = ProjectCatalog(path)
    try:
        assert reopened.get_current("legacy-project", "fleet")["revision"] == 2
    finally:
        reopened.close()


def test_v1_migration_failure_rolls_back_table_creation_and_schema_version(tmp_path, monkeypatch):
    from src.project_data import catalog as catalog_module

    path = tmp_path / "v1.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.executescript(_V1_SCHEMA)
        connection.execute("INSERT INTO projects VALUES ('legacy-project', 'Legacy', 'before-migration')")
    before = _rows(path)
    connect = sqlite3.connect

    def deny_version_change(action, first, second, _database, _source):
        if action == sqlite3.SQLITE_PRAGMA and first == "user_version" and second == str(SCHEMA_VERSION):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def guarded_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_authorizer(deny_version_change)
        return connection

    with monkeypatch.context() as context:
        context.setattr(catalog_module.sqlite3, "connect", guarded_connect)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            ProjectCatalog(path)
    assert _rows(path) == before
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (1,)
    # The failed migration is recoverable once its external failure is removed.
    recovered = ProjectCatalog(path)
    try:
        assert recovered.snapshot("legacy-project")["resources"] == []
    finally:
        recovered.close()


def test_future_schema_is_rejected_without_file_changes(tmp_path):
    path = tmp_path / "future.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE future_state (value TEXT)")
        connection.execute("INSERT INTO future_state VALUES ('untouched')")
        connection.execute("PRAGMA user_version=999")
    before = path.read_bytes()
    with pytest.raises(SchemaVersionError):
        ProjectCatalog(path)
    assert path.read_bytes() == before
