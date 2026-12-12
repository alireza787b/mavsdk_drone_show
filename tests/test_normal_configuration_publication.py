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
