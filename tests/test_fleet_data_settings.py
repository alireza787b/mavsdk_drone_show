"""A matching obsolete aircraft report never proves the current station assignment."""
from copy import deepcopy

import pytest

from fleet_data_settings import data_settings_summary
from src.smart_swarm_contract import topology_revision


@pytest.fixture
def evidence():
    scope = {"deployment_id": "station", "project_id": "project", "incarnation": "enrollment"}
    native = {"node_uuid": "node", "hw_id": "1", "runtime_mode": "sitl", "machine_token_id": "credential",
              "state": "active", "generation": "boot", "verified_consumers": ["fleet", "swarm"],
              "formation_observed": True, "settings_verified": True}
    for key in ("running", "selected", "desired"):
        native[key] = {"revision": 3, "digest": "a" * 64, "scope": scope, "boot_id": "boot"}
    assignment = {key: native[key] for key in ("node_uuid", "hw_id", "runtime_mode", "machine_token_id")}
    assignment["projection"] = {**scope, "revision": 3, "digest": "a" * 64,
                                "payload": {"origin": None, "swarm": [{"hw_id": "1", "follow": "0", "offset_x": 0, "offset_y": 0, "offset_z": 0, "frame": "body"}]}}
    return {"network_info": {"native_lifecycle": native}}, {"heartbeat_recent": True}, {
        "current": True, "receivers": {"1": "available"}, "assignments": {"1": assignment}}


def resolve(evidence):
    return data_settings_summary("1", *evidence)


def test_formation_receipt_binds_verified_roles_and_offsets_to_station_revision(evidence):
    layout = evidence[2]["assignments"]["1"]["projection"]["payload"]["swarm"]
    layout.append({**layout[0], "hw_id": "2", "follow": "1", "offset_x": 5})
    receipt = resolve(evidence)
    assert receipt.formation_revision == topology_revision(layout)
    layout[1]["offset_x"] = 6
    assert receipt.formation_revision != topology_revision(layout)
    evidence[2]["current"] = False
    assert resolve(evidence).formation_revision is None


def test_current_requires_station_not_old_desired_running(evidence):
    assert resolve(evidence).state == "current"
    evidence[2]["assignments"]["1"]["projection"].update(revision=4, digest="b" * 64)
    assert resolve(evidence).state == "pending"
    assert not resolve(evidence).received


@pytest.mark.parametrize("field,value", [("node_uuid", "replacement"), ("runtime_mode", "real"), ("machine_token_id", "other")])
def test_identity_mismatch_never_green(evidence, field, value):
    evidence[0]["network_info"]["native_lifecycle"][field] = value
    assert resolve(evidence).state == "review"


def test_lost_heartbeat_is_not_refreshed_by_telemetry(evidence):
    evidence[1].update(heartbeat_recent=False, fresh=True)
    assert resolve(evidence).state == "last_seen"


@pytest.mark.parametrize("change", ["selected", "boot", "consumers", "formation", "settings"])
def test_received_does_not_prove_running_and_consumers(evidence, change):
    native = evidence[0]["network_info"]["native_lifecycle"]
    if change == "selected":
        native["selected"]["digest"] = "b" * 64
    elif change == "boot":
        native["generation"] = "new-boot"
    elif change == "consumers":
        native["verified_consumers"] = ["fleet"]
    elif change == "formation":
        native["formation_observed"] = False
    elif change == "settings":
        evidence[2]["assignments"]["1"]["projection"]["node_settings"] = {"entries": {"MDS_LOG_LEVEL": "INFO"}}
        native["settings_verified"] = False
    assert resolve(evidence).state == "pending"


def test_same_content_across_generations_is_equivalent_in_same_scope(evidence):
    evidence[2]["assignments"]["1"]["projection"]["revision"] = 4
    assert resolve(evidence).state == "current"
    evidence[0]["network_info"]["native_lifecycle"]["running"]["scope"] = {"deployment_id": "older"}
    assert resolve(evidence).state == "pending"


def test_active_formation_requires_applied_controller_revision(evidence):
    native = evidence[0]["network_info"]["native_lifecycle"]
    native["active_formation"] = {"follow": "0", "applied_revision": "b" * 64}
    assert resolve(evidence).reason == "formation_activation"
    native["active_formation"]["applied_revision"] = topology_revision(evidence[2]["assignments"]["1"]["projection"]["payload"]["swarm"])
    assert resolve(evidence).state == "current"


def test_local_override_keys_only_and_no_arbitrary_reason_or_values(evidence):
    native = evidence[0]["network_info"]["native_lifecycle"]
    evidence[2]["assignments"]["1"]["projection"]["node_settings"] = {"entries": {"MDS_LOG_LEVEL": "INFO"}}
    native["settings_override_keys"] = ["MDS_LOG_LEVEL", "PASSWORD"]
    native["reason"] = "password=private"
    summary = resolve(evidence)
    assert summary.state == "review"
    assert summary.settings_override_keys == ["MDS_LOG_LEVEL"]
    assert "private" not in summary.model_dump_json()


def test_invalidated_publication_cannot_remain_current(evidence):
    evidence[2]["current"] = False
    assert resolve(evidence).state == "pending"


def test_missing_live_controller_receipt_does_not_imply_a_settings_transfer(evidence):
    native = evidence[0]["network_info"]["native_lifecycle"]
    native["active_formation"] = {"follow": "0", "applied_revision": None}
    status = resolve(evidence)
    assert status.received and status.running
    assert (status.state, status.reason) == ("unknown", "controller_readback")
