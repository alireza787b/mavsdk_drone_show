"""Storage identity/graph contracts; no runtime authority or aircraft discovery."""
from copy import deepcopy
import sqlite3

import pytest

from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import MAX_REVISION, RevisionConflict, content_digest, normalize_references

SHOW_A = "11111111-1111-4111-8111-111111111111"
SHOW_B = "22222222-2222-4222-8222-222222222222"
SITE = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
def catalog(tmp_path):
    store = ProjectCatalog(tmp_path / "catalog.sqlite3")
    store.create_project("Project", project_id="project-a")
    yield store
    store.close()


def ref(domain="show", resource_id=SHOW_A, revision=1):
    return {"domain": domain, "resource_id": resource_id, "revision": revision}


def save(catalog, *, domain="show", resource_id=SHOW_A, expected_revision=None,
         references=(), payload=None, project_id="project-a"):
    return catalog.save_revision(project_id, domain, {"name": "Show"} if payload is None else payload,
                                 resource_id=resource_id, references=references,
                                 expected_revision=expected_revision, actor="author")


def resource(domain="show", resource_id=SHOW_A, revision=7, *, references=()):
    return {**ref(domain, resource_id, revision), "payload": {"name": "Example"},
            "assets": [], "references": list(references)}


def graph():
    return [resource(references=[ref("origin", SITE, 2)]),
            resource("origin", SITE, 2), resource("origin", SITE, 3),
            resource(resource_id=SHOW_B, revision=1)], [ref(revision=7), ref("origin", SITE, 3), ref(resource_id=SHOW_B)]


def rows(catalog):
    return {name: catalog._db.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall()
            for name in ("projects", "resources", "revisions", "current_revisions", "revision_references",
                         "revision_assets", "audit_events", "notification_outbox", "project_provenance")}


def test_named_resources_share_domain_but_not_head_history_or_cas(catalog):
    first = save(catalog)
    second = save(catalog, resource_id=SHOW_B)
    renamed = save(catalog, expected_revision=1, payload={"name": "Renamed"})
    assert first["resource_id"] == renamed["resource_id"] == SHOW_A
    assert first["revision"] == second["revision"] == 1
    assert renamed["revision"] == 2
    assert catalog.get_current("project-a", "show") is None
    assert catalog.get_current("project-a", "show", resource_id=SHOW_B) == second
    assert catalog.get_revision("project-a", "show", 1, resource_id=SHOW_A) == first
    assert catalog.get_revision("project-a", "show", 99, resource_id=SHOW_A) is None
    assert catalog.list_revisions("project-a", "show", resource_id=SHOW_A) == [first, renamed]
    before = rows(catalog)
    with pytest.raises(RevisionConflict):
        save(catalog, resource_id=SHOW_B, expected_revision=2)
    assert rows(catalog) == before
    assert len(catalog.snapshot("project-a")["resources"]) == 2
    assert catalog.audit("project-a")[-1]["resource_id"] == SHOW_A
    assert catalog.pending_events()[-1]["resource_id"] == SHOW_A


@pytest.mark.parametrize("identity", ["", "other", "../escape", None, True, 1,
                                     "11111111111141118111111111111111",
                                     "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"])
def test_resource_identity_must_be_default_or_canonical_uuid(catalog, identity):
    before = rows(catalog)
    for operation in (
        lambda: save(catalog, resource_id=identity),
        lambda: catalog.get_current("project-a", "show", resource_id=identity),
        lambda: catalog.get_revision("project-a", "show", 1, resource_id=identity),
        lambda: catalog.list_revisions("project-a", "show", resource_id=identity),
    ):
        with pytest.raises(ValueError):
            operation()
    assert rows(catalog) == before


@pytest.mark.parametrize("number", [None, True, 0, -1, "1", 1.0, 2**63])
def test_pinned_read_rejects_invalid_revision(catalog, number):
    with pytest.raises(ValueError):
        catalog.get_revision("project-a", "show", number)


def test_references_bind_digest_and_are_detached_canonical_project_local(catalog):
    save(catalog, domain="origin", resource_id=SITE)
    old = save(catalog, resource_id="default")
    references = [ref("show", "default"), ref("origin", SITE)]
    first = save(catalog, references=references)
    reverse = save(catalog, references=references[::-1], expected_revision=1)
    assert first["references"] == normalize_references(references)
    assert first["digest"] == reverse["digest"]
    assert first["digest"] != content_digest(first["payload"], ())
    assert first["digest"] == content_digest(first["payload"], (), references)
    assert old["digest"] == content_digest(old["payload"], (), [])
    references[0]["revision"] = 99
    first["references"].clear()
    assert len(catalog.get_current("project-a", "show", resource_id=SHOW_A)["references"]) == 2


@pytest.mark.parametrize("references", [None, {}, "wrong", [None], [{}],
    [ref() | {"project_id": "other"}], [ref(revision=True)], [ref(revision=0)], [ref(revision=2**63)], [ref(), ref()]])
def test_invalid_reference_shapes_do_not_mutate_catalog(catalog, references):
    before = rows(catalog)
    with pytest.raises(ValueError):
        save(catalog, references=references)
    assert rows(catalog) == before


def test_missing_other_project_and_forward_self_references_reject_atomically(catalog):
    catalog.create_project("Other", project_id="project-b")
    save(catalog, domain="origin", resource_id=SITE, project_id="project-b")
    before = rows(catalog)
    for references in ([ref("origin", SITE)], [ref()]):
        with pytest.raises(ValueError, match="this project"):
            save(catalog, references=references)
    assert rows(catalog) == before


def test_older_same_resource_revision_is_valid_and_snapshot_retains_it(catalog):
    first = save(catalog)
    second = save(catalog, expected_revision=1, references=[ref()])
    snapshot = catalog.graph_snapshot("project-a")
    assert snapshot["heads"] == [ref(revision=2)]
    assert snapshot["resources"] == [first, second]
    assert catalog.snapshot("project-a")["resources"] == [second]


def test_graph_import_preserves_numbers_heads_closure_and_digest(catalog):
    resources, heads = graph()
    original = deepcopy(resources)
    imported = catalog.import_graph("Clone", resources, heads, actor="importer", project_id="clone",
                                    source_project_id="source", source_snapshot_digest="a" * 64)
    assert resources == original
    assert imported["heads"] == normalize_references(heads)
    snapshot = catalog.graph_snapshot("clone")
    assert snapshot["resources"] == imported["resources"]
    assert snapshot["source_project_id"] == "source"
    assert snapshot["source_snapshot_digest"] == "a" * 64
    assert catalog.get_current("clone", "origin", resource_id=SITE)["revision"] == 3
    assert catalog.get_current("clone", "show", resource_id=SHOW_A)["revision"] == 7
    assert catalog.get_revision("clone", "origin", 2, resource_id=SITE) is not None
    assert all(row["project_id"] == "clone" for row in snapshot["resources"])
    assert len(catalog.audit("clone")) == len(resources)
    assert save(catalog, project_id="clone", expected_revision=7)["revision"] == 8
    # No deployment authority was imported.
    assert catalog._db.execute("SELECT * FROM deployment_context").fetchall() == []


def test_graph_import_allows_dependency_without_head_and_uses_maximum_revision(catalog):
    resources = [resource("origin", SITE, 4), resource(references=[ref("origin", SITE, 4)])]
    catalog.import_graph("Clone", resources, [ref(revision=7)], actor="importer", project_id="clone")
    assert catalog.get_current("clone", "origin", resource_id=SITE) is None
    assert save(catalog, project_id="clone", domain="origin", resource_id=SITE)["revision"] == 5


@pytest.mark.parametrize("case", ["cycle", "self", "missing", "unreachable", "duplicate",
                                  "duplicate_heads", "missing_head", "cross_project", "empty", "extra_field"])
def test_invalid_graph_never_creates_project(catalog, case):
    resources, heads = graph()
    if case == "cycle":
        resources[1]["references"] = [ref(revision=7)]
    elif case == "self":
        resources[0]["references"] = [ref(revision=7)]
    elif case == "missing":
        resources[0]["references"] = [ref("origin", SITE, 99)]
    elif case == "unreachable":
        resources.append(resource("origin", SITE, 1))
    elif case == "duplicate":
        resources.append(deepcopy(resources[0]))
    elif case == "duplicate_heads":
        heads.append(ref("origin", SITE, 2))
    elif case == "missing_head":
        heads.append(ref(revision=99))
    elif case == "cross_project":
        resources[0]["references"][0]["project_id"] = "other"
    elif case == "empty":
        heads = []
    else:
        resources[0]["active"] = True
    before = rows(catalog)
    with pytest.raises(ValueError):
        catalog.import_graph("Invalid", resources, heads, actor="importer", project_id="invalid")
    assert rows(catalog) == before


def test_graph_import_outbox_failure_rolls_back_every_table_and_retries(catalog):
    resources, heads = graph()
    before = rows(catalog)
    catalog._db.execute("CREATE TRIGGER reject_graph BEFORE INSERT ON notification_outbox "
                        "WHEN NEW.domain='show' BEGIN SELECT RAISE(ABORT, 'graph failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match="graph failure"):
        catalog.import_graph("Failed", resources, heads, actor="importer", project_id="clone", source_project_id="source")
    assert rows(catalog) == before
    catalog._db.execute("DROP TRIGGER reject_graph")
    assert catalog.import_graph("Retry", resources, heads, actor="importer", project_id="clone")["project"]["project_id"] == "clone"


def test_graph_snapshot_is_single_read_transaction_and_backup_preserves_pins(catalog, tmp_path):
    resources, heads = graph()
    catalog.import_graph("Clone", resources, heads, actor="importer", project_id="clone")
    statements = []
    catalog._db.set_trace_callback(statements.append)
    expected = catalog.graph_snapshot("clone")
    assert statements[0] == "BEGIN"
    assert statements[-1] == "COMMIT"
    assert statements.count("BEGIN") == 1
    assert catalog.graph_snapshot("project-a")["heads"] == []
    destination = tmp_path / "backup.sqlite3"
    catalog.backup(destination)
    saved = ProjectCatalog(destination)
    try:
        assert saved.graph_snapshot("clone") == expected
    finally:
        saved.close()


def test_resource_and_dependency_identity_rows_are_immutable(catalog):
    save(catalog, domain="origin", resource_id=SITE)
    save(catalog, references=[ref("origin", SITE)])
    for statement in ("UPDATE resources SET domain='changed'", "DELETE FROM resources",
                      "UPDATE revision_references SET ref_revision=99", "DELETE FROM revision_references"):
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            catalog._db.execute(statement)


def test_graph_limits_are_enforced_before_import_transaction(catalog, monkeypatch):
    from src.project_data import catalog_graph, revision_graph
    resources, heads = graph()
    before = rows(catalog)
    monkeypatch.setattr(catalog_graph, "MAX_GRAPH_REVISIONS", 1)
    with pytest.raises(ValueError, match="bounded"):
        catalog.import_graph("Too large", resources, heads, actor="importer")
    monkeypatch.setattr(catalog_graph, "MAX_GRAPH_REVISIONS", 10)
    monkeypatch.setattr(revision_graph, "MAX_GRAPH_REFERENCES", 0)
    with pytest.raises(ValueError, match="reference limit"):
        catalog.import_graph("Too connected", resources, heads, actor="importer")
    assert rows(catalog) == before


def test_revision_overflow_is_a_clean_rejection_without_consuming_state(catalog):
    catalog.import_graph("At limit", [resource(revision=MAX_REVISION)], [ref(revision=MAX_REVISION)],
                         actor="importer", project_id="limit")
    before = rows(catalog)
    with pytest.raises(ValueError, match="signed-64-bit"):
        save(catalog, project_id="limit", expected_revision=MAX_REVISION)
    with pytest.raises(ValueError, match="signed-64-bit"):
        catalog.import_graph("Overflow", [resource(revision=MAX_REVISION + 1)],
                             [ref(revision=MAX_REVISION + 1)], actor="importer")
    assert rows(catalog) == before
