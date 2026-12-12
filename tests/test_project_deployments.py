"""Reviewed GCS fleet-plan assignments, using the current project catalog."""
from concurrent.futures import ThreadPoolExecutor
import sqlite3
from threading import Barrier

import pytest

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict
from src.project_data.deployments import DeploymentStore
from src.project_data.service import ProjectService


@pytest.fixture
def service(tmp_path):
    catalog = ProjectCatalog(tmp_path / "catalog.sqlite3")
    catalog.create_project("Fleet", project_id="fleet-project")
    try:
        yield ProjectService(catalog, AssetStore(tmp_path / "assets"))
    finally:
        catalog.close()


def save(service, revision, *, extensions=False, asset=None):
    row = {"hw_id": 1, "pos_id": 1, "ip": "192.0.2.1", "mavlink_port": 14550,
           "callsign": f"Aircraft {revision}"}
    if extensions:
        row["extensions"] = {"inventory": ["A", 2], "backup": False}
    return service.save_resource(
        "fleet-project", "fleet-plan", {"fleet": [row], "swarm": [{"hw_id": 1}], "origin": None},
        expected_revision=revision - 1 or None, schema_version=2 if extensions else 1,
        actor="editor", asset_digests=(asset,) if asset else (),
    )


def assign(store, revision, expected, actor="operator"):
    return store.select_configuration("fleet-project", revision, expected_generation=expected, actor=actor)


def test_pins_exact_saved_v1_and_v2_revisions_without_moving_project_head(service):
    store = DeploymentStore(service)
    first = save(service, 1)
    second = save(service, 2, extensions=True)
    assert store.current_configuration() is None and store.history() == []
    old = assign(store, 1, None)
    assert old["configuration"] == first and old["resource_digest"] == first["digest"]
    assert store.current_configuration() == old
    new = assign(store, 2, 1)
    assert new["configuration"] == second and new["resource_digest"] == second["digest"]
    rollback = assign(store, 1, 2)
    assert rollback["deployment_id"] == new["deployment_id"] == old["deployment_id"]
    assert [row["generation"] for row in store.history()] == [3, 2, 1]
    assert rollback["resource_digest"] == first["digest"]
    assert store.history(limit=1)[0]["actor"] == "operator"
    assert service.get_resource("fleet-project", "fleet-plan") == second
    assert len(service.catalog.list_revisions("fleet-project", "fleet-plan")) == 2


def test_exact_retry_and_existing_pin_reuse_have_no_duplicate_side_effects(service):
    store = DeploymentStore(service)
    save(service, 1)
    save(service, 2)
    old = assign(store, 1, None)
    assert assign(store, 1, None) == old
    with pytest.raises(RevisionConflict):
        assign(store, 1, None, "another")
    new = assign(store, 2, 1)
    history, events, audit = store.history(), service.catalog.pending_events(), service.catalog.audit("fleet-project")
    assert assign(store, 2, 1) == new
    assert assign(store, 2, 2, "another") == new
    for target, basis in ((1, None), (2, None), (1, 1)):
        with pytest.raises(RevisionConflict):
            assign(store, target, basis)
    assert (store.history(), service.catalog.pending_events(), service.catalog.audit("fleet-project")) == (history, events, audit)


def test_selection_rolls_back_with_receiver_intent_and_outbox(service):
    store = DeploymentStore(service)
    save(service, 1)
    catalog = service.catalog
    before = catalog.audit("fleet-project"), catalog.pending_events()
    with pytest.raises(RuntimeError, match="transaction"):
        store.select_configuration_in_transaction("fleet-project", 1, expected_generation=None, actor="operator")
    with pytest.raises(RuntimeError, match="receiver"):
        with catalog._transaction():
            store.select_configuration_in_transaction("fleet-project", 1, expected_generation=None, actor="operator")
            raise RuntimeError("interrupted receiver stage")
    assert store.current_configuration() is None and store.history() == []
    assert catalog._db.execute("SELECT COUNT(*) FROM deployment_context").fetchone()[0] == 0
    catalog._db.execute("""CREATE TRIGGER reject_outbox BEFORE INSERT ON notification_outbox
        BEGIN SELECT RAISE(ABORT, 'outbox unavailable'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="outbox unavailable"):
        assign(store, 1, None)
    assert store.current_configuration() is None and store.history() == []
    assert (catalog.audit("fleet-project"), catalog.pending_events()) == before


def test_invalid_or_unreadable_saved_revision_never_becomes_an_assignment(service):
    store = DeploymentStore(service)
    with pytest.raises(LookupError):
        assign(store, 1, None)
    asset = service.assets.put(b"checked attachment")
    save(service, 1, asset=asset.sha256)
    assign(store, 1, None)
    path = service.assets.root / "objects" / asset.sha256[:2] / asset.sha256
    path.unlink()
    with pytest.raises(FileNotFoundError):
        assign(store, 1, None)
    with pytest.raises(FileNotFoundError):
        store.current_configuration()
    assert service.catalog._db.execute("SELECT COUNT(*) FROM configuration_assignments").fetchone()[0] == 1


@pytest.mark.parametrize("basis", [0, False, "1", 2**63])
def test_generation_cas_requires_exact_positive_integer_or_none(service, basis):
    save(service, 1)
    with pytest.raises(ValueError):
        assign(DeploymentStore(service), 1, basis)


def test_two_connections_selecting_different_pins_from_same_basis_have_one_winner(service):
    for revision in range(1, 4):
        save(service, revision)
    store = DeploymentStore(service)
    assign(store, 1, None)
    other = ProjectCatalog(service.catalog.path)
    start = Barrier(2)

    def select(pair):
        owner, revision = pair
        start.wait(timeout=5)
        try:
            return assign(owner, revision, 1)
        except RevisionConflict:
            return None

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(select, [(store, 2), (DeploymentStore(ProjectService(other, service.assets)), 3)]))
        assert [x for x in outcomes if x] == [store.current_configuration()]
        assert [r["generation"] for r in store.history()] == [2, 1]
    finally:
        other.close()


def test_snapshot_inside_caller_transaction_observes_its_selection(service):
    store = DeploymentStore(service)
    save(service, 1)
    with pytest.raises(RuntimeError, match="transaction"):
        store.current_configuration_in_transaction()
    with service.catalog._transaction(write=False):
        assert store.current_configuration_in_transaction() is None
    with service.catalog._transaction():
        assigned = store.select_configuration_in_transaction("fleet-project", 1, expected_generation=None, actor="operator")
        assert store.current_configuration_in_transaction() == assigned
    with service.catalog._transaction(write=False):
        assert store.current_configuration_in_transaction() == assigned


def test_receiver_renewal_advances_same_pin_once_and_checks_each_reviewed_basis(service):
    store = DeploymentStore(service)
    save(service, 1)
    original = assign(store, 1, None)
    with service.catalog._transaction():
        renewed = store.select_configuration_in_transaction(
            "fleet-project", 1, expected_generation=1, actor="reviewer", advance_generation=True)
    assert renewed == {**original, "generation": 2}
    assert [row["actor"] for row in store.history()] == ["reviewer", "operator"]

    def renew(basis, actor="reviewer"):
        return store.select_configuration("fleet-project", 1, expected_generation=basis,
                                          actor=actor, advance_generation=True)

    audit, events = service.catalog.audit("fleet-project"), service.catalog.pending_events()
    assert renew(1) == renewed
    assert assign(store, 1, 2, "another") == renewed
    for basis, actor in ((1, "wrong actor"), (None, "reviewer"), (3, "reviewer")):
        with pytest.raises(RevisionConflict):
            renew(basis, actor)
    assert store.history(limit=1)[0]["generation"] == 2
    assert (service.catalog.audit("fleet-project"), service.catalog.pending_events()) == (audit, events)
    assert renew(2)["generation"] == 3
    with pytest.raises(RevisionConflict):
        renew(1)


@pytest.mark.parametrize("flag", [None, 1, "true"])
def test_generation_renewal_requires_boolean_choice(service, flag):
    save(service, 1)
    store = DeploymentStore(service)
    with pytest.raises(ValueError):
        store.select_configuration("fleet-project", 1, expected_generation=None, actor="reviewer",
                                   advance_generation=flag)
    assert store.current_configuration() is None
