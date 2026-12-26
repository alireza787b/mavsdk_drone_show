"""A normal enrolled receiver reads installed station data after an ordinary Save."""
from copy import deepcopy

from tests.test_receiver_configuration import prepared  # noqa: F401
from tests.test_receiver_configuration_api import FETCH_PATH, api, headers, publish  # noqa: F401


def fetch(api, etag=None):
    request_headers = headers(api.drone)
    if etag is not None:
        request_headers['If-None-Match'] = etag
    return api.client.get(FETCH_PATH, params=api.query, headers=request_headers)


def test_first_fetch_after_committed_enrollment_publishes_offline_assignment(api):
    result = fetch(api)
    assert result.status_code == 200, result.text
    package = result.json()
    assert package['projection']['device_uuid'] == api.query['node_uuid']
    assert package['operational_adoption'] is False
    assert fetch(api, result.headers['ETag']).status_code == 304
    assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 1


def test_camera_preference_edit_preserves_the_published_receiver_configuration(api):
    from src.project_data import workspace

    before = fetch(api)
    assert before.status_code == 200
    active = workspace.read_workspace(api.service.catalog)
    api.service.save_resource(
        active["project"]["project_id"], "pixeagle", [{"hw_id": 1, "enabled": True, "https_port": 8443}],
        actor="admin", expected_revision=None, expected_workspace_generation=active["generation"],
    )
    after = fetch(api)
    assert after.status_code == 200
    assert after.headers["ETag"] == before.headers["ETag"]
    assert after.json() == before.json()
    assert fetch(api, before.headers["ETag"]).status_code == 304


def test_saved_project_description_replaces_stale_304_after_interrupted_publication(api):
    first = publish(api)
    assert first.status_code == 200, first.text
    previous = fetch(api)
    project = previous.json()['projection']['project_id']
    before = api.service.get_resource(project, 'fleet-plan')
    data = deepcopy(before['payload']['data'])
    data['fleet'][0]['callsign'] = 'updated label'
    api.service.save_configuration(project, data['fleet'], data['swarm'], data['origin'],
        expected_revision=before['revision'], schema_version=2, actor='operator')
    response = fetch(api, previous.headers['ETag'])
    assert response.status_code == 200, response.text
    result = response.json()['projection']
    assert result['revision'] > previous.json()['projection']['revision']
    assert result['payload']['fleet'][0]['callsign'] == 'updated label'
    assert result['payload']['fleet'][0]['extensions'] == {'enabled': False, 'count': 0}


def test_portable_design_save_and_station_apply_have_distinct_owners(api):
    project = api.service.catalog.list_projects()[0]['project_id']
    library = api.service.get_resource(project, 'fleet-plan')['payload']['data']
    assert library['swarm'] and api.station.read('swarm') == []
    first = fetch(api)
    assert first.status_code == 200, first.text
    assert first.json()['projection']['payload']['swarm'] == []
    api.station.write('swarm', library['swarm'])
    next_response = fetch(api, first.headers['ETag'])
    assert next_response.status_code == 200, next_response.text
    assert next_response.json()['projection']['payload']['swarm'] == library['swarm']
    assert api.service.get_resource(project, 'fleet-plan')['payload']['data'] == library


def test_unrelated_valid_credential_does_not_initiate_reconciliation(api):
    result = api.client.get(FETCH_PATH, params=api.query, headers=headers(api.other))
    assert result.status_code == 403, result.text
    installed = api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0]
    assert installed == 0


def test_reviewed_backup_lives_in_closed_receiver_assignment(api, tmp_path, monkeypatch):
    from contextlib import closing
    from fastapi import APIRouter
    from types import SimpleNamespace

    from api_routes import enrollment_connections
    from schemas import FleetCandidateAcceptRequest, FleetCandidateAnnounceRequest
    from src.enrollment_endpoints import ServiceIdentity
    from src.project_data.native_context import SelectedNativeContext
    from src.project_data.node_cache import FleetPlanProjection, NodeConfigCache
    from src.project_data.paths import ProjectPaths
    from tests.test_receiver_configuration_api import ADMIN_PATH, review

    peer = api.registry.announce_candidate(FleetCandidateAnnounceRequest(
        node_uuid="peer-node", hw_id="2", runtime_mode="sitl", primary_control_ip="192.0.2.12"),
        machine_token_id=api.other["id"], load_config=api.deps.load_config)
    api.registry.accept_candidate(peer.candidate_id, FleetCandidateAcceptRequest(pos_id=2, ip="192.0.2.12"),
        load_config=api.deps.load_config, save_config=lambda values: api.station.write("fleet", values),
        validate_and_process_config=lambda values, *args, **kwargs: {"updated_config": values})
    project = api.service.catalog.list_projects()[0]["project_id"]
    definition = api.service.get_resource(project, "fleet-plan")
    backup = "10.1.1.12"
    saved = deepcopy(definition["payload"]["data"])
    next(row for row in saved["fleet"] if row["hw_id"] == 2)["backup_ip"] = backup
    api.service.save_configuration(project, saved["fleet"], saved["swarm"], saved["origin"],
                                   expected_revision=definition["revision"], schema_version=2, actor="operator")
    definition = api.service.get_resource(project, "fleet-plan")
    fleet = api.station.read("fleet")
    next(row for row in fleet if str(row["hw_id"]) == "2")["backup_ip"] = backup
    api.station.write("fleet", fleet)
    probes = []

    async def identify(address, port):
        probes.append((address, port))
        return ServiceIdentity(hw_id="2", node_uuid=peer.node_uuid, runtime_mode="sitl", process_boot_id="peer-boot")

    monkeypatch.setattr(enrollment_connections, "probe_service_identity", identify)
    api.deps.Params = SimpleNamespace(drone_api_port=7070)
    routes = APIRouter()
    enrollment_connections.add_enrollment_connection_routes(routes, api.deps)
    api.client.app.include_router(routes)
    path = f"/api/v1/fleet/candidates/{peer.candidate_id}/connections"
    admin = headers(api.admin)
    before = fetch(api)
    assert before.status_code == 200, before.text
    initial = before.json()
    assert "endpoint_policies" not in initial["projection"]
    before_review = review(api)
    connection = api.client.get(path, headers=admin).json()
    assert connection["backup_ip"] == backup and connection["enabled"] is False
    update = {"expected_revision": connection["revision"], "backup_ip": backup, "enabled": True}
    assert api.client.put(path, headers=headers(api.drone), json=update).status_code == 403
    assert probes == []
    approved = api.client.put(path, headers=admin, json=update)
    assert approved.status_code == 200, approved.text
    assert probes == [(backup, 7070)]
    stale = {key: value for key, value in before_review.items() if key != "operational_adoption"}
    assert api.client.put(ADMIN_PATH, headers=admin, json=stale).status_code == 409
    enabled = fetch(api, before.headers["etag"])
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["intent_id"] != initial["intent_id"]
    assert fetch(api, enabled.headers["etag"]).status_code == 304
    pin = review(api)["effective_configuration_digest"]
    assert pin != before_review["effective_configuration_digest"]
    active = FleetPlanProjection.model_validate(enabled.json()["projection"])
    assert active.payload == initial["projection"]["payload"]
    assert active.digest != initial["projection"]["digest"]
    assert active.endpoint_policies == [api.registry.get_control_policy("2", "192.0.2.12")]
    assert active.endpoint_policies[0].revision == approved.json()["revision"]
    scope = {field: getattr(active, field) for field in
             ("deployment_id", "project_id", "incarnation", "device_uuid", "hw_id", "runtime_mode")}

    def selected_context(cache):
        return SelectedNativeContext.from_projection(cache.load_selected(), process_boot_id="own-boot",
                                                     hw_id=active.hw_id, mode=active.runtime_mode)

    paths = ProjectPaths(tmp_path / "private-node", "sitl")
    with closing(NodeConfigCache(paths, **scope, boot_id="own-boot")) as cache:
        cache.stage(active)
        cache.select(active.revision, active.digest, expected_selected_revision=None)
    with closing(NodeConfigCache(paths, **scope, boot_id="next-boot")) as cache:
        context = selected_context(cache)
        assert context.peer_endpoint_policy(2) == active.endpoint_policies[0]
        assert context.peer_endpoint_policy(1) is None
        disabled = api.client.put(path, headers=admin, json={
            "expected_revision": approved.json()["revision"], "backup_ip": backup, "enabled": False})
        assert disabled.status_code == 200, disabled.text
        assert disabled.json()["enabled"] is False
        assert probes == [(backup, 7070)]
        for etag in (before.headers["etag"], enabled.headers["etag"]):
            final = fetch(api, etag)
            assert final.status_code == 200, final.text
        assert final.json()["intent_id"] not in (initial["intent_id"], enabled.json()["intent_id"])
        reverted = FleetPlanProjection.model_validate(final.json()["projection"])
        assert reverted.revision > active.revision
        assert reverted.digest == initial["projection"]["digest"]
        assert "endpoint_policies" not in reverted.model_dump()
        assert review(api)["effective_configuration_digest"] == before_review["effective_configuration_digest"]
        cache.stage(reverted)
        cache.select(reverted.revision, reverted.digest, expected_selected_revision=active.revision)
        after = selected_context(cache)
        assert after.fleet_entry(2)["backup_ip"] == backup
        assert after.peer_endpoint_policy(2) is None
    assert api.service.get_resource(project, "fleet-plan") == definition


def test_recover_uses_station_address_and_port_without_rewriting_project(api):
    from schemas import FleetCandidateRecoverRequest
    from tests.test_receiver_configuration_api import ADMIN_PATH

    first = fetch(api)
    candidate_id = api.client.get(ADMIN_PATH, headers=headers(api.admin)).json()["target"]["candidate_id"]
    project = first.json()["projection"]["project_id"]
    saved = api.service.get_resource(project, "fleet-plan")
    api.registry.recover_candidate(
        candidate_id, FleetCandidateRecoverRequest(ip="192.0.2.19", mavlink_port=14555),
        load_config=api.deps.load_config, save_config=lambda values: api.station.write("fleet", values),
        validate_and_process_config=lambda values, *args, **kwargs: {"updated_config": values},
    )
    response = fetch(api, first.headers["etag"])
    assert response.status_code == 200, response.text
    effective = response.json()["projection"]
    assert (effective["payload"]["fleet"][0]["ip"], effective["payload"]["fleet"][0]["mavlink_port"]) == (
        "192.0.2.19", 14555)
    assert effective["payload"]["fleet"][0]["pos_id"] == 7
    assert effective["source_catalog_digest"] == saved["digest"]
    assert api.service.get_resource(project, "fleet-plan") == saved


def test_stale_object_request_cannot_publish_new_installed_sources(api, tmp_path):
    from tests.test_receiver_mission_assignment import install

    project = api.service.catalog.list_projects()[0]["project_id"]
    install(api.service, project, api.target, tmp_path, "first")
    first = fetch(api)
    manifest = first.json()["projection"]["mission_assets"]["assets"]["standard_show"]
    install(api.service, project, api.target, tmp_path, "second")
    body = first.json()
    query = {**api.query, "intent_id": body["intent_id"], "sha256": manifest["sha256"]}
    old_object = api.client.get(FETCH_PATH + "/object", params=query, headers=headers(api.drone))
    assert old_object.status_code == 409, old_object.text
    assert _intent_count(api) == 1
    current = fetch(api, first.headers["etag"])
    assert current.status_code == 200, current.text
    assert current.json()["intent_id"] != body["intent_id"]
    assert current.json()["projection"]["mission_assets"]["assets"]["standard_show"]["source_generation"] > manifest["source_generation"]
    assert _intent_count(api) == 2


def test_manual_review_uses_applied_origin_and_rejects_stale_effective_pin(api):
    from tests.test_receiver_configuration_api import ADMIN_PATH, review

    baseline = review(api)
    api.station.write_origin({"lat": 35.0, "lon": -120.0, "alt": 21.0, "version": 2})
    data = {key: value for key, value in baseline.items() if key != "operational_adoption"}
    stale = api.client.put(ADMIN_PATH, headers=headers(api.admin), json=data)
    assert stale.status_code == 409, stale.text
    assert _intent_count(api) == 0
    current = publish(api)
    assert current.status_code == 200, current.text
    assert current.json()["projection"]["payload"]["origin"]["alt"] == 21.0
    assert current.json()["projection"]["payload"]["swarm"] == []


def test_station_edit_during_installed_copy_fences_assignment_without_stale_304(api, tmp_path, monkeypatch):
    from src.project_data import receiver_configuration
    from tests.test_receiver_mission_assignment import install

    first = fetch(api)
    install(api.service, first.json()["projection"]["project_id"], api.target, tmp_path, "copy")
    original = receiver_configuration.snapshot_installed_shows

    def change_station(*args, **kwargs):
        result = original(*args, **kwargs)
        api.station.write_origin({"lat": 35.0, "lon": -120.0, "alt": 22.0, "version": 2})
        return result

    monkeypatch.setattr(receiver_configuration, "snapshot_installed_shows", change_station)
    conflict = fetch(api, first.headers["etag"])
    assert conflict.status_code == 409, conflict.text
    assert _intent_count(api) == 1
    monkeypatch.setattr(receiver_configuration, "snapshot_installed_shows", original)
    current = fetch(api, first.headers["etag"])
    assert current.status_code == 200, current.text
    assert current.json()["projection"]["payload"]["origin"]["alt"] == 22.0


def test_station_edit_after_prepare_cannot_surface_obsolete_receipt(api, monkeypatch):
    from src.project_data.receiver_configuration import ReceiverConfigurationStore

    original = ReceiverConfigurationStore.prepare

    def change_station(store, **kwargs):
        result = original(store, **kwargs)
        api.station.write_origin({"lat": 35.0, "lon": -120.0, "alt": 23.0, "version": 2})
        return result

    monkeypatch.setattr(ReceiverConfigurationStore, "prepare", change_station)
    conflict = fetch(api)
    assert conflict.status_code == 409, conflict.text
    assert _intent_count(api) == 1
    monkeypatch.setattr(ReceiverConfigurationStore, "prepare", original)
    current = fetch(api)
    assert current.status_code == 200, current.text
    assert current.json()["projection"]["payload"]["origin"]["alt"] == 23.0


def test_switching_workspace_and_returning_needs_new_scope_review(api):
    from src.project_data.workspace import choose_workspace, read_workspace

    first = fetch(api)
    original = first.json()["projection"]["project_id"]
    saved = api.service.get_resource(original, "fleet-plan")
    imported = api.service.import_snapshot("Restored plan", [{"domain": "fleet-plan",
        "payload": saved["payload"], "assets": []}], actor="operator")
    replacement = imported["project"]["project_id"]
    for project in (replacement, original):
        state = read_workspace(api.service.catalog)
        choose_workspace(api.service, project, expected_tag=state["etag"], candidate_etag=None, actor="operator")
        blocked = fetch(api, first.headers["etag"])
        assert blocked.status_code == 409, blocked.text
        assert _intent_count(api) == 1
    assert publish(api).status_code == 200
    assert fetch(api, first.headers["etag"]).status_code == 200


def test_post_enrollment_passive_credential_observation_cannot_grant_delivery(api):
    from schemas import FleetCandidateAcceptRequest, FleetCandidateAnnounceRequest

    announce = FleetCandidateAnnounceRequest(node_uuid="node-two", hw_id="2", runtime_mode="sitl",
                                              primary_control_ip="192.0.2.12")
    load = api.deps.load_config
    candidate = api.registry.announce_candidate(announce, load_config=load)
    api.registry.accept_candidate(
        candidate.candidate_id, FleetCandidateAcceptRequest(pos_id=2, ip="192.0.2.12", mavlink_port=14551),
        load_config=load, save_config=lambda values: api.station.write("fleet", values),
        validate_and_process_config=lambda values, *args, **kwargs: {"updated_config": values},
    )
    api.registry.announce_candidate(announce, machine_token_id=api.other["id"], load_config=load)
    response = api.client.get(FETCH_PATH, params={**api.query, "hw_id": 2, "node_uuid": "node-two"},
                              headers=headers(api.other))
    assert response.status_code == 409, response.text
    assert _intent_count(api) == 0


def test_content_equal_legacy_receipt_remains_current(api):
    from src.project_data.receiver_configuration import ReceiverConfigurationStore
    from tests.test_receiver_configuration_api import review

    baseline = review(api)
    project = baseline["project_id"]
    data = api.service.get_resource(project, "fleet-plan")["payload"]["data"]
    api.station.write("fleet", data["fleet"])
    api.station.write("swarm", data["swarm"])
    reviewed = review(api)
    from src.project_data.receiver_configuration import ReceiverTarget
    retained = ReceiverConfigurationStore(api.service).prepare(
        target=ReceiverTarget.model_validate(reviewed["target"]), project_id=project, resource_revision=1,
        expected_generation=None, actor="legacy")
    result = fetch(api)
    assert result.status_code == 200, result.text
    assert result.json()["intent_id"] == retained["intent_id"]
    assert _intent_count(api) == 1


def _intent_count(api):
    return api.service.catalog._db.execute("SELECT COUNT(*) FROM configuration_delivery_intents").fetchone()[0]


def test_planned_transport_save_preserves_live_transport_and_custom_values(api):
    first = fetch(api)
    project = first.json()["projection"]["project_id"]
    before = api.service.get_resource(project, "fleet-plan")
    plan = deepcopy(before["payload"]["data"])
    plan["fleet"][0].update(ip="192.0.2.99", pos_id=5, mavlink_port=15555,
                            serial_port="/dev/ttyUSB8", baudrate=115200)
    plan["fleet"][0]["extensions"] = {"enabled": False, "count": 0, "label": "training"}
    api.service.save_configuration(project, plan["fleet"], plan["swarm"], plan["origin"],
        expected_revision=before["revision"], schema_version=2, actor="operator")
    response = fetch(api, first.headers["etag"])
    assert response.status_code == 200, response.text
    current = response.json()["projection"]["payload"]
    assert len(current["fleet"]) == 1  # A portable definition is not an enrollment.
    row = current["fleet"][0]
    assert (row["ip"], row["pos_id"], row["mavlink_port"]) == ("192.0.2.11", 7, 14550)
    assert row["serial_port"] != "/dev/ttyUSB8"
    assert row["extensions"] == {"enabled": False, "count": 0, "label": "training"}
    assert api.service.get_resource(project, "fleet-plan")["payload"]["data"] == plan


def test_failed_publication_does_not_serve_old_conditional_receipt(api):
    first = fetch(api)
    api.station.write_origin({"lat": 35.0, "lon": -120.0, "alt": 24.0, "version": 2})
    api.service.catalog._db.execute("""CREATE TRIGGER reject_auto_intent BEFORE INSERT
        ON configuration_delivery_intents BEGIN SELECT RAISE(ABORT,'injected failure'); END""")
    failed = fetch(api, first.headers["etag"])
    assert failed.status_code == 503, failed.text
    assert _intent_count(api) == 1
    api.service.catalog._db.execute("DROP TRIGGER reject_auto_intent")
    recovered = fetch(api, first.headers["etag"])
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["projection"]["payload"]["origin"]["alt"] == 24.0
    assert _intent_count(api) == 2


def _configuration_recovery(api):
    from fastapi import APIRouter
    from api_routes.enrollment_project import add_enrollment_project_routes
    from tests.test_receiver_configuration_api import ADMIN_PATH

    api.deps.get_fleet_candidate = lambda candidate_id: api.registry.get_candidate(
        candidate_id, load_config=api.deps.load_config)
    router = APIRouter()
    add_enrollment_project_routes(router, api.deps)
    api.client.app.include_router(router)
    target = api.client.get(ADMIN_PATH, headers=headers(api.admin)).json()["target"]
    return f"/api/v1/fleet/candidates/{target['candidate_id']}/configuration-recovery"


def test_recover_configuration_explicitly_authorizes_restored_workspace(api):
    from uuid import uuid4
    from src.project_data.workspace import choose_workspace, read_workspace

    path = _configuration_recovery(api)
    first = fetch(api)
    previous = api.client.get(path, headers=headers(api.admin)).json()
    original = first.json()["projection"]["project_id"]
    saved = api.service.get_resource(original, "fleet-plan")
    new_project = api.service.import_snapshot("Restored plan", [{
        "domain": "fleet-plan", "payload": saved["payload"], "assets": [],
    }], actor="operator")["project"]["project_id"]
    choose_workspace(api.service, new_project, expected_tag=read_workspace(api.service.catalog)["etag"],
                     candidate_etag=None, actor="operator")
    assert fetch(api, first.headers["etag"]).status_code == 409
    payload = {"request_id": str(uuid4())}
    stale = api.client.put(path, headers={**headers(api.admin), "If-Match": previous["review"]}, json=payload)
    assert stale.status_code == 409, stale.text
    assert _intent_count(api) == 1
    current = api.client.get(path, headers=headers(api.admin)).json()
    assert current["workspace_generation"] == 2
    physical_basis = api.station.connection_review_basis(current["candidate_id"])
    review_headers = {**headers(api.admin), "If-Match": current["review"]}
    assert api.client.put(path, headers=headers(api.drone), json=payload).status_code == 403
    receipt = api.client.put(path, headers=review_headers, json=payload)
    assert receipt.status_code == 200, receipt.text
    ready = fetch(api, first.headers["etag"])
    assert ready.status_code == 200, ready.text
    assert receipt.json()["intent_id"] == ready.json()["intent_id"]
    assert receipt.json()["request_id"] == payload["request_id"]
    assert ready.json()["projection"]["project_id"] == new_project
    assert api.station.connection_review_basis(current["candidate_id"]) == physical_basis
    assert api.client.put(path, headers=review_headers, json=payload).json() == receipt.json()
    assert _intent_count(api) == 2


def test_recover_configuration_rotates_principal_without_changing_node_pairing(api):
    from uuid import uuid4
    from schemas import FleetCandidateAnnounceRequest
    from fleet_candidates import FleetCandidateConflictError

    path = _configuration_recovery(api)
    first = fetch(api)
    previous = api.client.get(path, headers=headers(api.admin)).json()
    enrollment = FleetCandidateAnnounceRequest(node_uuid=previous["node_uuid"], hw_id=previous["hw_id"],
                                                runtime_mode=previous["runtime_mode"])
    import pytest
    with pytest.raises(FleetCandidateConflictError, match="different machine principal"):
        api.registry.announce_candidate(enrollment, machine_token_id=api.other["id"], load_config=api.deps.load_config)
    assert api.client.get(FETCH_PATH, params=api.query, headers=headers(api.other)).status_code == 403
    assert fetch(api, first.headers["etag"]).status_code == 304
    payload = {"request_id": str(uuid4()), "machine_token_id": api.viewer["id"]}
    review_headers = {**headers(api.admin), "If-Match": previous["review"]}
    physical_basis = api.station.connection_review_basis(previous["candidate_id"])
    invalid = api.client.put(path, headers=review_headers, json=payload)
    assert invalid.status_code == 409, invalid.text
    payload["machine_token_id"] = api.other["id"]
    rotated = api.client.put(path, headers=review_headers, json=payload)
    assert rotated.status_code == 200, rotated.text
    assert api.station.connection_review_basis(previous["candidate_id"])[0] != physical_basis[0]
    assert api.client.put(path, headers=review_headers, json=payload).json() == rotated.json()
    assert fetch(api).status_code == 403
    valid = api.client.get(FETCH_PATH, params=api.query, headers=headers(api.other))
    assert valid.status_code == 200, valid.text
    fields = ("incarnation", "project_id", "deployment_id", "device_uuid", "hw_id", "runtime_mode")
    assert all(valid.json()["projection"][field] == first.json()["projection"][field] for field in fields)
    assert valid.json()["projection"]["revision"] > first.json()["projection"]["revision"]
    assert _intent_count(api) == 2


def test_new_enrollment_in_later_workspace_has_authorized_first_delivery(api):
    from functools import partial
    from uuid import uuid4
    from api_routes.fleet_candidates import create_fleet_candidates_router
    from schemas import FleetCandidateAnnounceRequest
    from src.project_data.workspace import choose_workspace, read_workspace

    original = api.service.catalog.list_projects()[0]["project_id"]
    saved = api.service.get_resource(original, "fleet-plan")
    target = api.service.import_snapshot("Restored plan", [{
        "domain": "fleet-plan", "payload": saved["payload"], "assets": [],
    }], actor="operator")["project"]["project_id"]
    choose_workspace(api.service, target, expected_tag=read_workspace(api.service.catalog)["etag"],
                     candidate_etag=None, actor="operator")
    api.deps.get_fleet_candidate = lambda candidate_id: api.registry.get_candidate(
        candidate_id, load_config=api.deps.load_config)
    api.deps.submit_fleet_decision = partial(api.registry.submit_decision, load_config=api.deps.load_config,
        save_config=lambda values: api.station.write("fleet", values),
        validate_and_process_config=lambda values: {"updated_config": values})
    api.deps.accept_fleet_candidate = lambda *args: None  # The managed request always carries a receipt ID.
    api.client.app.include_router(create_fleet_candidates_router(api.deps))
    candidate = api.registry.announce_candidate(FleetCandidateAnnounceRequest(
        node_uuid="node-two", hw_id="2", runtime_mode="sitl", primary_control_ip="192.0.2.12"),
        machine_token_id=api.other["id"], load_config=api.deps.load_config)
    path = f"/api/v1/fleet/candidates/{candidate.candidate_id}"
    baseline = api.client.get(path + "/project-definition", headers=headers(api.admin)).json()
    response = api.client.post(path + "/accept", headers={**headers(api.admin), "X-Project-Review": baseline["review"]},
        json={"request_id": str(uuid4()), "pos_id": 2, "ip": "192.0.2.12"})
    assert response.status_code == 200, response.text
    assert "mavlink_port" not in api.station.read("fleet")[-1]
    result = api.client.get(FETCH_PATH, params={**api.query, "hw_id": 2, "node_uuid": "node-two"},
                            headers=headers(api.other))
    assert result.status_code == 200, result.text
    assert result.json()["projection"]["project_id"] == target
    assert fetch(api).status_code == 409


def test_heartbeat_receipt_is_scoped_to_enrolled_identity_and_transport_principal(api):
    import time
    from api_routes.core import create_core_router
    from src.params import Params

    stored = {}
    api.deps.Params = Params
    api.deps.get_all_heartbeats = lambda: stored

    def save_status(**values):
        stored[values["hw_id"]] = {**values, "received_at_gcs_ms": int(time.time() * 1000)}
        return {"accepted": True}

    api.deps.handle_heartbeat_post = save_status
    api.client.app.include_router(create_core_router(api.deps))
    projection = fetch(api).json()["projection"]
    scope = {name: projection[name] for name in ("deployment_id", "project_id", "incarnation")}
    heartbeat = {"hw_id": "1", "pos_id": 7, "runtime_mode": "sitl", "network_info": {
        "native_lifecycle": {"state": "active", "delivery_state": "unchanged", "scope": scope,
            "node_uuid": api.query["node_uuid"], "hw_id": "1", "runtime_mode": "sitl",
            "running": {"revision": projection["revision"], "digest": projection["digest"]},
            "machine_token_id": "untrusted-body-value"},
    }}
    endpoint = "/api/v1/fleet/heartbeats"
    foreign = api.client.post(endpoint, headers=headers(api.other), json=heartbeat)
    assert foreign.status_code == 200 and foreign.json()["accepted"]
    foreign_read = api.client.get(endpoint, headers=headers(api.admin)).json()["heartbeats"][0]
    assert foreign_read["native_lifecycle"] is None
    own = api.client.post(endpoint, headers=headers(api.drone), json=heartbeat)
    assert own.status_code == 200 and own.json()["accepted"]
    for protocol_version in (0, 1):
        read = api.client.get(endpoint, params={"protocol_version": protocol_version}, headers=headers(api.admin))
        assert read.status_code == 200
        evidence = read.json()["heartbeats"][0]["native_lifecycle"]
        assert evidence["scope"] == scope
        assert evidence["node_uuid"] == api.query["node_uuid"]
        assert evidence["machine_token_id"] == api.drone["id"]
