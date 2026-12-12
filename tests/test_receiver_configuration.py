"""Reviewed receiver projection uses the catalog's one immutable assignment."""
import json
from copy import deepcopy
from uuid import uuid4

import pytest

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict
from src.project_data.receiver_configuration import ReceiverConfigurationStore, ReceiverTarget
from src.project_data.service import ProjectService
from src.project_data.workspace import choose_workspace, read_workspace


@pytest.fixture
def prepared(tmp_path):
    catalog = ProjectCatalog(tmp_path / "projects.sqlite3")
    service = ProjectService(catalog, AssetStore(tmp_path / "assets"))
    project = catalog.create_project("Fixture")
    project_id = project["project_id"]
    service.save_configuration(project_id,
        [{"hw_id": 1, "pos_id": 7, "ip": "192.0.2.11", "mavlink_port": 14550,
          "extensions": {"enabled": False, "count": 0}},
         {"hw_id": 2, "pos_id": 2, "ip": "192.0.2.12", "mavlink_port": 14551}], [{"hw_id": 1}], None,
        schema_version=2, expected_revision=None, actor="operator")
    state = choose_workspace(service, project_id, expected_tag=read_workspace(catalog)["etag"],
                             candidate_etag=None, actor="operator")
    target = ReceiverTarget(candidate_id="sitl:node-a", node_uuid=str(uuid4()), hw_id=1,
                            runtime_mode="sitl", token_id="tok_fixture1", endpoint="192.0.2.11",
                            workspace_generation=state["generation"])
    yield service, project_id, target
    catalog.close()


def prepare(fixture, **kwargs):
    service, project, target = fixture
    return ReceiverConfigurationStore(service).prepare(
        target=target, project_id=project, resource_revision=1,
        expected_generation=None, actor="operator", **kwargs)


def test_prepared_projection_is_pinned_and_retry_returns_same_intent(prepared):
    first = prepare(prepared)
    assert prepare(prepared) == first
    service, _, target = prepared
    stored = ReceiverConfigurationStore(service).current(target)
    assert stored == first
    assert first["projection"]["payload"]["fleet"][0]["extensions"] == {"enabled": False, "count": 0}
    assert first["projection"]["hw_id"] == 1
    assert first["projection"]["device_uuid"] == target.node_uuid
    assert first["projection"]["runtime_mode"] == "sitl"
    assert service.catalog._db.execute("SELECT COUNT(*) FROM configuration_delivery_intents").fetchone()[0] == 1


@pytest.mark.parametrize("field,value", [
    ("node_uuid", "another-node"), ("candidate_id", "sitl:replacement"), ("token_id", "tok_other"),
    ("runtime_mode", "real"), ("endpoint", "192.0.2.12"), ("workspace_generation", 2),
])
def test_projection_cannot_be_fetched_by_changed_receiver(prepared, field, value):
    prepare(prepared)
    service, _, target = prepared
    with pytest.raises(RevisionConflict):
        ReceiverConfigurationStore(service).current(target.model_copy(update={field: value}))


def test_intent_failure_rolls_back_assignment_and_audit(prepared):
    service, _, _ = prepared
    service.catalog._db.execute("""CREATE TRIGGER reject_intent BEFORE INSERT ON configuration_delivery_intents
                                  BEGIN SELECT RAISE(ABORT,'injected failure'); END""")
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        prepare(prepared)
    for table in ("configuration_assignments", "configuration_assignment_head", "deployment_context"):
        assert service.catalog._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    assert service.catalog._db.execute("SELECT COUNT(*) FROM audit_events WHERE action='assign_configuration'").fetchone()[0] == 0


def test_published_object_corruption_never_returns_another_projection(prepared):
    first = prepare(prepared)
    service, _, target = prepared
    digest = service.catalog._db.execute("SELECT projection_asset_digest FROM configuration_delivery_intents").fetchone()[0]
    with service.assets.open(digest) as stream:
        original = stream.read()
    # Fault injection at the publication boundary, without relying on private asset paths.
    from unittest.mock import patch
    from io import BytesIO
    payload = json.loads(original)
    payload["payload"]["fleet"][0]["pos_id"] = 99
    with patch.object(service.assets, "open", return_value=BytesIO(json.dumps(payload).encode())):
        with pytest.raises(ValueError):
            ReceiverConfigurationStore(service).current(target)
    assert ReceiverConfigurationStore(service).current(target) == first


def test_unreviewed_new_head_is_not_implicitly_assigned(prepared):
    first = prepare(prepared)
    service, project, target = prepared
    body = deepcopy(first["projection"]["payload"])
    body["fleet"][0]["callsign"] = "Unreviewed edit"
    service.save_configuration(project, body["fleet"], body["swarm"], body["origin"],
        schema_version=2, expected_revision=1, actor="operator")
    assert ReceiverConfigurationStore(service).current(target) == first
    with pytest.raises(RevisionConflict):
        prepare(prepared)


def test_new_review_advances_projection_and_old_target_is_not_rewritten(prepared):
    first = prepare(prepared)
    service, project, target = prepared
    body = deepcopy(first["projection"]["payload"])
    body["fleet"][0]["pos_id"] = 8
    service.save_configuration(project, body["fleet"], body["swarm"], body["origin"],
        schema_version=2, expected_revision=1, actor="operator")
    latest = ReceiverConfigurationStore(service).prepare(target=target, project_id=project,
        resource_revision=2, expected_generation=1, actor="operator")
    assert latest["projection"]["revision"] == 2
    assert latest["projection"]["incarnation"] == first["projection"]["incarnation"]
    assert latest["projection"]["payload"]["fleet"][0]["pos_id"] == 8
    assert ReceiverConfigurationStore(service).current(target) == latest
    assert service.catalog._db.execute("SELECT COUNT(*) FROM configuration_delivery_intents").fetchone()[0] == 2


def test_replacement_receiver_gets_a_new_generation_without_overwriting_old_intent(prepared):
    first = prepare(prepared)
    service, project, original = prepared
    replacement = original.model_copy(update={"candidate_id": "sitl:new-node", "node_uuid": str(uuid4())})
    store = ReceiverConfigurationStore(service)
    changed = store.prepare(target=replacement, project_id=project, resource_revision=1,
                            expected_generation=1, actor="operator")
    assert changed["projection"]["revision"] == 2
    assert changed["projection"]["incarnation"] != first["projection"]["incarnation"]
    assert store.prepare(target=replacement, project_id=project, resource_revision=1,
                         expected_generation=1, actor="operator") == changed
    with pytest.raises(RevisionConflict):
        store.current(original)
    assert service.catalog._db.execute("SELECT COUNT(*) FROM configuration_delivery_intents").fetchone()[0] == 2


def test_stale_review_cannot_create_another_receivers_intent(prepared):
    prepare(prepared)
    service, project, target = prepared
    second = target.model_copy(update={"candidate_id": "sitl:second", "hw_id": 2,
                                       "node_uuid": str(uuid4()), "endpoint": "192.0.2.12"})
    store = ReceiverConfigurationStore(service)
    with pytest.raises(RevisionConflict):
        store.prepare(target=second, project_id=project, resource_revision=1,
                      expected_generation=None, actor="operator")
    assert service.catalog._db.execute("SELECT COUNT(*) FROM configuration_delivery_intents").fetchone()[0] == 1
    assert store.prepare(target=second, project_id=project, resource_revision=1,
                         expected_generation=1, actor="operator")["projection"]["hw_id"] == 2


def test_receiver_renewal_retains_other_receivers_approved_same_plan(prepared):
    first = prepare(prepared)
    service, project, target = prepared
    second = target.model_copy(update={"candidate_id": "sitl:second", "hw_id": 2,
                                       "node_uuid": str(uuid4()), "endpoint": "192.0.2.12"})
    store = ReceiverConfigurationStore(service)
    store.prepare(target=second, project_id=project, resource_revision=1,
                  expected_generation=1, actor="operator")
    replacement = second.model_copy(update={"candidate_id": "sitl:third", "node_uuid": str(uuid4())})
    renewed = store.prepare(target=replacement, project_id=project, resource_revision=1,
                           expected_generation=1, actor="operator")
    assert renewed["projection"]["revision"] == 2
    assert store.current(target) == first


@pytest.mark.parametrize("receiver_had_second_plan", [False, True])
def test_rollback_of_global_pin_does_not_resurrect_a_historical_receiver_grant(prepared, receiver_had_second_plan):
    first = prepare(prepared)
    service, project, target = prepared
    body = deepcopy(first["projection"]["payload"])
    body["fleet"][0]["pos_id"] = 8
    service.save_configuration(project, body["fleet"], body["swarm"], body["origin"],
        schema_version=2, expected_revision=1, actor="operator")
    store = ReceiverConfigurationStore(service)
    if receiver_had_second_plan:
        store.prepare(target=target, project_id=project, resource_revision=2,
                      expected_generation=1, actor="operator")
    else:
        store.deployments.select_configuration(project, 2, expected_generation=1, actor="operator")
    store.deployments.select_configuration(project, 1, expected_generation=2, actor="operator")
    assert store.current(target) is None
