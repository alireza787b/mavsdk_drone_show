"""Disposable SQLite contract tests; no fleet discovery or runtime mutation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from src.project_data.catalog import SCHEMA_VERSION, ProjectCatalog
from src.project_data.contracts import RevisionConflict


@pytest.fixture
def catalog(tmp_path):
    instance = ProjectCatalog(tmp_path / "projects.sqlite3")
    yield instance
    instance.close()


def _project(catalog, project_id="project-a"):
    return catalog.create_project("Test project", project_id=project_id)["project_id"]


def _save(catalog, project_id, payload, *, expected_revision=None, **kwargs):
    return catalog.save_revision(
        project_id,
        "formation",
        payload,
        expected_revision=expected_revision,
        actor="operator-a",
        **kwargs,
    )


def _snapshot(catalog, project_id):
    return (
        catalog.get_current(project_id, "formation"),
        catalog.list_revisions(project_id, "formation"),
        catalog.audit(project_id),
        catalog.pending_events(),
    )


def test_create_project_and_reopen_preserves_identity(tmp_path):
    path = tmp_path / "projects.sqlite3"
    first = ProjectCatalog(path)
    try:
        generated = first.create_project("Generated identity")
        explicit = first.create_project("Named identity", project_id="project-a")
        assert generated["project_id"]
        assert generated["project_id"] != explicit["project_id"]
        assert explicit["project_id"] == "project-a"
        assert explicit["name"] == "Named identity"
        assert {item["project_id"] for item in first.list_projects()} == {
            generated["project_id"], "project-a"
        }
        assert first.get_current("project-a", "formation") is None
    finally:
        first.close()

    reopened = ProjectCatalog(path)
    try:
        assert {item["project_id"]: item["name"] for item in reopened.list_projects()} == {
            generated["project_id"]: "Generated identity", "project-a": "Named identity"
        }
    finally:
        reopened.close()


def test_read_only_catalog_cannot_change_projects(tmp_path):
    path = tmp_path / "projects.sqlite3"
    writer = ProjectCatalog(path)
    try:
        _project(writer)
    finally:
        writer.close()
    before = path.read_bytes()
    reader = ProjectCatalog(path, read_only=True)
    try:
        assert reader.list_projects()[0]["project_id"] == "project-a"
        with pytest.raises(sqlite3.OperationalError, match="readonly database"):
            reader.create_project("Unexpected write")
    finally:
        reader.close()
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_read_only_catalog_rejects_wal_before_it_can_create_sidecars(tmp_path):
    path = tmp_path / "projects.sqlite3"
    writer = ProjectCatalog(path)
    writer.close()
    connection = sqlite3.connect(path)
    try:
        assert connection.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
    finally:
        connection.close()
    before = path.read_bytes()
    assert list(tmp_path.iterdir()) == [path]
    with pytest.raises(ValueError, match="rollback-journal"):
        ProjectCatalog(path, read_only=True)
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == before


def test_duplicate_project_id_never_overwrites_existing_project(catalog):
    _project(catalog)
    before = catalog.list_projects()
    with pytest.raises((ValueError, sqlite3.IntegrityError)):
        catalog.create_project("Replacement", project_id="project-a")
    assert catalog.list_projects() == before


def test_revision_canonical_digest_is_independent_of_mapping_order(catalog):
    project_id = _project(catalog)
    payload = {"z": 7, "nested": {"b": [3, 2], "a": "value"}}
    first = _save(catalog, project_id, payload)
    reordered = {"nested": {"a": "value", "b": [3, 2]}, "z": 7}
    second = _save(catalog, project_id, reordered, expected_revision=first["revision"])

    expected = hashlib.sha256(
        json.dumps(
            {"payload": payload, "assets": []},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()
    assert first["project_id"] == project_id
    assert first["domain"] == "formation"
    assert first["revision"] == 1
    assert second["revision"] == 2
    assert first["digest"] == second["digest"] == expected
    assert first["payload"] == second["payload"] == payload
    assert [row["revision"] for row in catalog.list_revisions(project_id, "formation")] == [1, 2]
    assert catalog.get_current(project_id, "formation") == second


def test_list_payload_and_explicit_rollback_are_distinct_revisions(catalog):
    project_id = _project(catalog)
    original = [{"hw_id": "1", "offset": [0, 2, 4]}]
    first = _save(catalog, project_id, original)
    second = _save(catalog, project_id, [], expected_revision=1)
    rollback = _save(catalog, project_id, original, expected_revision=2)
    assert [row["revision"] for row in catalog.list_revisions(project_id, "formation")] == [1, 2, 3]
    assert second["digest"] != first["digest"]
    assert rollback["digest"] == first["digest"]
    assert rollback["payload"] == original


def test_saved_payload_is_detached_from_callers_mutable_objects(catalog):
    project_id = _project(catalog)
    payload = {"nested": {"offsets": [1, 2]}}
    saved = _save(catalog, project_id, payload)
    payload["nested"]["offsets"].append(3)
    saved["payload"]["nested"]["offsets"].append(4)
    assert catalog.get_current(project_id, "formation")["payload"] == {
        "nested": {"offsets": [1, 2]}
    }


def test_project_and_domain_revisions_are_independent(catalog):
    first_id = _project(catalog)
    second_id = _project(catalog, "project-b")
    _save(catalog, first_id, {"value": "first"})
    _save(catalog, second_id, {"value": "second"})
    other_domain = catalog.save_revision(
        first_id, "origin", {"lat": 1, "lon": 2}, expected_revision=None, actor="operator-a"
    )
    assert other_domain["revision"] == 1
    assert catalog.get_current(first_id, "formation")["payload"] == {"value": "first"}
    assert catalog.get_current(second_id, "formation")["payload"] == {"value": "second"}
    assert catalog.get_current(first_id, "origin")["payload"] == {"lat": 1, "lon": 2}


@pytest.mark.parametrize("expected_revision", [None, 2, 100])
def test_stale_revision_rejects_without_history_audit_or_outbox_mutation(catalog, expected_revision):
    project_id = _project(catalog)
    _save(catalog, project_id, {"value": 1})
    before = _snapshot(catalog, project_id)
    with pytest.raises(RevisionConflict):
        _save(catalog, project_id, {"value": 2}, expected_revision=expected_revision)
    assert _snapshot(catalog, project_id) == before


def test_numeric_revision_cannot_create_absent_domain(catalog):
    project_id = _project(catalog)
    before = _snapshot(catalog, project_id)
    with pytest.raises(RevisionConflict):
        _save(catalog, project_id, {}, expected_revision=1)
    assert _snapshot(catalog, project_id) == before


@pytest.mark.parametrize("expected_revision", [0, -1, True, 1.0, "1"])
def test_invalid_revision_base_rejected_before_any_mutation(catalog, expected_revision):
    project_id = _project(catalog)
    before = _snapshot(catalog, project_id)
    with pytest.raises(ValueError):
        _save(catalog, project_id, {}, expected_revision=expected_revision)
    assert _snapshot(catalog, project_id) == before


def test_two_catalog_instances_compare_and_swap_atomically(tmp_path):
    path = tmp_path / "projects.sqlite3"
    first = ProjectCatalog(path)
    second = ProjectCatalog(path)
    try:
        project_id = _project(first)
        _save(first, project_id, {"value": "initial"})
        initial_audit_count = len(first.audit(project_id))
        initial_event_count = len(first.pending_events())
        barrier = Barrier(2)

        def writer(instance, value):
            barrier.wait(timeout=5)
            try:
                return _save(instance, project_id, {"value": value}, expected_revision=1)
            except RevisionConflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = list(pool.map(lambda pair: writer(*pair), [(first, "a"), (second, "b")]))
        winners = [result for result in writes if result is not None]
        assert len(winners) == 1
        assert first.get_current(project_id, "formation") == winners[0]
        assert second.get_current(project_id, "formation") == winners[0]
        assert len(first.list_revisions(project_id, "formation")) == 2
        assert len(first.audit(project_id)) == initial_audit_count + 1
        assert len(first.pending_events()) == initial_event_count + 1
    finally:
        first.close()
        second.close()


def test_asset_references_are_retained_without_catalog_filesystem_lookup(catalog):
    project_id = _project(catalog)
    assets = ("a" * 64, "b" * 64)
    saved = _save(catalog, project_id, {"asset": assets[0]}, asset_digests=assets)
    assert tuple(saved["assets"]) == assets
    assert tuple(catalog.get_current(project_id, "formation")["assets"]) == assets
    assert tuple(catalog.list_revisions(project_id, "formation")[0]["assets"]) == assets


def test_digest_binds_sorted_asset_references_and_payload(catalog):
    project_id = _project(catalog)
    first = _save(catalog, project_id, {}, asset_digests=("b" * 64, "a" * 64))
    reordered = _save(
        catalog, project_id, {}, expected_revision=1, asset_digests=("a" * 64, "b" * 64)
    )
    changed_assets = _save(
        catalog, project_id, {}, expected_revision=2, asset_digests=("c" * 64,)
    )
    assert first["assets"] == ["a" * 64, "b" * 64]
    assert first["digest"] == reordered["digest"]
    assert changed_assets["digest"] != first["digest"]


@pytest.mark.parametrize("existing_revision", [False, True])
def test_outbox_insert_failure_rolls_back_entire_revision_transaction(tmp_path, existing_revision):
    path = tmp_path / "projects.sqlite3"
    instance = ProjectCatalog(path)
    try:
        project_id = _project(instance)
        if existing_revision:
            _save(instance, project_id, {"value": "initial"}, asset_digests=("a" * 64,))
        before = _snapshot(instance, project_id)
        with sqlite3.connect(path) as connection:
            before_assets = connection.execute("SELECT * FROM revision_assets").fetchall()
            connection.execute(
                "CREATE TRIGGER reject_test_outbox BEFORE INSERT ON notification_outbox "
                "BEGIN SELECT RAISE(ABORT, 'injected outbox failure'); END"
            )
        with pytest.raises(sqlite3.IntegrityError, match="injected outbox failure"):
            _save(
                instance,
                project_id,
                {"value": "must roll back"},
                expected_revision=1 if existing_revision else None,
                asset_digests=("b" * 64,),
            )
        assert _snapshot(instance, project_id) == before
        with sqlite3.connect(path) as connection:
            assert connection.execute("SELECT * FROM revision_assets").fetchall() == before_assets
            connection.execute("DROP TRIGGER reject_test_outbox")

        # The failed transaction must release its lock and consume no revision.
        saved = _save(
            instance,
            project_id,
            {"value": "recovered"},
            expected_revision=1 if existing_revision else None,
        )
        assert saved["revision"] == (2 if existing_revision else 1)
    finally:
        instance.close()


def test_audit_and_event_bind_actor_project_domain_and_revision(catalog):
    project_id = _project(catalog)
    before_audit = len(catalog.audit(project_id))
    before_events = len(catalog.pending_events())
    saved = _save(catalog, project_id, {"value": 1})
    audit = catalog.audit(project_id)[before_audit:]
    events = catalog.pending_events()[before_events:]
    assert len(audit) == len(events) == 1
    assert audit[0]["action"] == "save_revision"
    assert audit[0]["actor"] == "operator-a"
    for record in [audit[0], events[0]]:
        assert record["project_id"] == project_id
        assert record["domain"] == "formation"
        assert record["revision"] == saved["revision"]


def test_unknown_project_cannot_leave_orphan_revision(catalog):
    before_events = catalog.pending_events()
    with pytest.raises(LookupError):
        _save(catalog, "missing-project", {})
    assert catalog.list_projects() == []
    assert catalog.pending_events() == before_events


@pytest.mark.parametrize("assets", [("not-a-digest",), ("a" * 64, "a" * 64), ("../escape",)])
def test_invalid_asset_references_rejected_before_mutation(catalog, assets):
    project_id = _project(catalog)
    before = _snapshot(catalog, project_id)
    with pytest.raises(ValueError):
        _save(catalog, project_id, {}, asset_digests=assets)
    assert _snapshot(catalog, project_id) == before


def test_outbox_ack_is_durable_and_does_not_erase_revision_or_audit(tmp_path):
    path = tmp_path / "projects.sqlite3"
    instance = ProjectCatalog(path)
    try:
        project_id = _project(instance)
        _save(instance, project_id, {"value": 1})
        _save(instance, project_id, {"value": 2}, expected_revision=1)
        events = instance.pending_events()
        assert len(events) >= 2
        assert instance.pending_events(limit=1) == events[:1]
        assert len({event["event_id"] for event in events}) == len(events)
        before_history = instance.list_revisions(project_id, "formation")
        before_audit = instance.audit(project_id)
        instance.ack_event(events[0]["event_id"])
        instance.ack_event(events[0]["event_id"])
        assert instance.pending_events() == events[1:]
        assert instance.list_revisions(project_id, "formation") == before_history
        assert instance.audit(project_id) == before_audit
    finally:
        instance.close()

    reopened = ProjectCatalog(path)
    try:
        assert reopened.pending_events() == events[1:]
        assert reopened.list_revisions(project_id, "formation") == before_history
        assert reopened.audit(project_id) == before_audit
    finally:
        reopened.close()


def test_backup_is_reopenable_and_independent_of_later_writes(catalog, tmp_path):
    project_id = _project(catalog)
    _save(catalog, project_id, {"value": 1})
    before = _snapshot(catalog, project_id)
    destination = tmp_path / "snapshot.sqlite3"
    catalog.backup(destination)
    _save(catalog, project_id, {"value": 2}, expected_revision=1)
    backup = ProjectCatalog(destination)
    try:
        assert _snapshot(backup, project_id) == before
        assert backup.list_projects() == catalog.list_projects()
        with sqlite3.connect(destination) as connection:
            assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        backup.close()


@pytest.mark.parametrize("payload", [None, True, 1, "not-a-document", {"bad": float("nan")}, [float("inf")]])
def test_invalid_payload_rejected_before_any_mutation(catalog, payload):
    project_id = _project(catalog)
    before = _snapshot(catalog, project_id)
    with pytest.raises((ValueError, TypeError)):
        _save(catalog, project_id, payload)
    assert _snapshot(catalog, project_id) == before


def test_oversized_payload_rejected_before_any_mutation(catalog):
    project_id = _project(catalog)
    before = _snapshot(catalog, project_id)
    with pytest.raises(ValueError):
        _save(catalog, project_id, {"value": "x" * (2 * 1024 * 1024)})
    assert _snapshot(catalog, project_id) == before


@pytest.mark.parametrize("project_id", ["", " ", "../escape", "a/b", "a\\b", "a\x00b", "x" * 1000])
def test_invalid_project_id_rejected(catalog, project_id):
    with pytest.raises(ValueError):
        catalog.create_project("Invalid identity", project_id=project_id)
    assert catalog.list_projects() == []


@pytest.mark.parametrize("domain", ["", " ", "../escape", "a/b", "a\x00b", "x" * 1000])
def test_invalid_domain_rejected_without_mutation(catalog, domain):
    project_id = _project(catalog)
    before = _snapshot(catalog, project_id)
    with pytest.raises(ValueError):
        catalog.save_revision(project_id, domain, {}, expected_revision=None, actor="operator-a")
    assert _snapshot(catalog, project_id) == before


@pytest.mark.parametrize("actor", ["", " ", "a\x00b", "x" * 1000])
def test_invalid_actor_rejected_without_mutation(catalog, actor):
    project_id = _project(catalog)
    before = _snapshot(catalog, project_id)
    with pytest.raises(ValueError):
        catalog.save_revision(project_id, "formation", {}, expected_revision=None, actor=actor)
    assert _snapshot(catalog, project_id) == before


def test_unsupported_schema_is_rejected_before_modification(tmp_path):
    path = tmp_path / "future.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE future_marker (value TEXT NOT NULL)")
        connection.execute("INSERT INTO future_marker VALUES ('preserve me')")
        connection.execute("PRAGMA user_version = 999")
    before = path.read_bytes()
    with pytest.raises(RuntimeError):
        ProjectCatalog(path)
    assert path.read_bytes() == before
    with sqlite3.connect(path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (999,)
        assert connection.execute("SELECT value FROM future_marker").fetchone() == ("preserve me",)
        assert connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall() == [
            ("future_marker",)
        ]


def test_schema_uses_delete_journaling_and_current_version(tmp_path):
    path = tmp_path / "projects.sqlite3"
    instance = ProjectCatalog(path)
    try:
        with sqlite3.connect(path) as connection:
            assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
            assert connection.execute("PRAGMA journal_mode").fetchone() == ("delete",)
        assert not Path(str(path) + "-wal").exists()
        assert not Path(str(path) + "-shm").exists()
    finally:
        instance.close()


def test_single_connection_uses_full_sync_and_immediate_transactions(tmp_path, monkeypatch):
    from src.project_data import catalog as catalog_module

    connections = []
    connect = sqlite3.connect

    def recording_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(catalog_module.sqlite3, "connect", recording_connect)
    instance = ProjectCatalog(tmp_path / "projects.sqlite3")
    try:
        assert len(connections) == 1
        connection = connections[0]
        assert connection.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        statements = []
        connection.set_trace_callback(statements.append)
        project_id = _project(instance)
        _save(instance, project_id, {"value": 1})
        instance.get_current(project_id, "formation")
        instance.list_revisions(project_id, "formation")
        instance.audit(project_id)
        instance.ack_event(instance.pending_events()[0]["event_id"])
        assert len(connections) == 1
        beginnings = [statement.upper() for statement in statements if statement.upper().startswith("BEGIN")]
        assert beginnings == ["BEGIN IMMEDIATE"] * 3
    finally:
        instance.close()


def test_same_catalog_thread_writes_serialize_compare_and_swap(catalog):
    project_id = _project(catalog)
    _save(catalog, project_id, {"value": "initial"})
    barrier = Barrier(2)

    def writer(value):
        barrier.wait(timeout=5)
        try:
            return _save(catalog, project_id, {"value": value}, expected_revision=1)
        except RevisionConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        writes = list(pool.map(writer, ["a", "b"]))
    winners = [result for result in writes if result is not None]
    assert len(winners) == 1
    assert catalog.get_current(project_id, "formation") == winners[0]
    assert [row["revision"] for row in catalog.list_revisions(project_id, "formation")] == [1, 2]
    assert len(catalog.audit(project_id)) == 2
    assert len(catalog.pending_events()) == 2
