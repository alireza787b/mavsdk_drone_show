import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

import fleet_candidates

from fleet_candidates import FleetCandidateConflictError, FleetCandidateRegistry, FleetCandidateValidationError
from schemas import (
    FleetCandidateAcceptRequest,
    FleetCandidateAnnounceRequest,
    FleetCandidateRecoverRequest,
    FleetCandidateReplaceRequest,
    FleetCandidateState,
)


def _validate_stub(config_rows, sim_mode=None):
    del sim_mode
    hw_ids = {}
    pos_ids = {}
    for row in config_rows:
        hw_ids.setdefault(int(row["hw_id"]), 0)
        hw_ids[int(row["hw_id"])] += 1
        pos_ids.setdefault(int(row["pos_id"]), 0)
        pos_ids[int(row["pos_id"])] += 1
    return {
        "updated_config": config_rows,
        "summary": {
            "duplicate_hw_ids_count": sum(1 for count in hw_ids.values() if count > 1),
            "duplicates_count": sum(1 for count in pos_ids.values() if count > 1),
            "missing_trajectories_count": 0,
            "role_swaps_count": 0,
        },
    }


def test_managed_registry_and_events_survive_restart_outside_checkout(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    monkeypatch.setattr(fleet_candidates, "__file__", str(checkout / "gcs-server/fleet_candidates.py"))
    from tools.mds_station_data import prepare_runtime
    root = prepare_runtime(tmp_path / "station-data")
    state = root / "fleet_candidates.json"
    monkeypatch.setenv("MDS_GCS_RUNTIME_DIR", str(root))

    previous_mask = os.umask(0o002)
    try:
        registry = FleetCandidateRegistry()
        candidate = registry.observe_heartbeat(
            {"hw_id": "101", "ip": "10.0.0.101", "runtime_mode": "real"}, load_config=lambda: []
        )
    finally:
        os.umask(previous_mask)

    assert registry.state_path == state
    assert registry.events_path == root / "fleet_candidate_events.jsonl"
    assert registry.events_path.stat().st_mode & 0o777 == 0o600
    assert json.loads(registry.events_path.read_text().splitlines()[0])["candidate_id"] == candidate.candidate_id
    reopened = FleetCandidateRegistry()
    assert reopened.get_candidate(candidate.candidate_id, load_config=lambda: []).hw_id == "101"
    assert not (checkout / "runtime_data").exists()


def test_managed_registry_missing_on_start_requires_restore(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("MDS_GCS_RUNTIME_DIR", str(root))
    with pytest.raises((ValueError, FileNotFoundError), match="registry is missing"):
        FleetCandidateRegistry()
    assert list(root.iterdir()) == []


def test_managed_registry_does_not_replace_unreadable_enrollment_history(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    root.mkdir(mode=0o700)
    state = root / "fleet_candidates.json"
    original = '{"version": 1, "candidates": [{"candidate_id": "real:hw-1"}]}'
    state.write_text(original)
    state.chmod(0o600)
    (root / "fleet_candidate_events.jsonl").touch(mode=0o600)
    monkeypatch.setenv("MDS_GCS_RUNTIME_DIR", str(root))

    with pytest.raises(ValueError):
        FleetCandidateRegistry()
    assert state.read_text() == original
    assert (root / "fleet_candidate_events.jsonl").read_bytes() == b""


def test_explicit_registry_paths_work_with_an_unprepared_managed_default(tmp_path, monkeypatch):
    managed = tmp_path / "runtime"
    managed.mkdir(mode=0o700)
    monkeypatch.setenv("MDS_GCS_RUNTIME_DIR", str(managed))
    registry = FleetCandidateRegistry(state_path=tmp_path / "old.json", events_path=tmp_path / "old.jsonl")
    assert registry.state_path.is_file()
    assert list(managed.iterdir()) == []


def test_unconfigured_registry_uses_legacy_checkout_path(tmp_path, monkeypatch):
    monkeypatch.setattr(fleet_candidates, "__file__", str(tmp_path / "gcs-server/fleet_candidates.py"))
    monkeypatch.delenv("MDS_GCS_RUNTIME_DIR", raising=False)
    registry = FleetCandidateRegistry()
    assert registry.state_path == tmp_path / "runtime_data/fleet_candidates.json"
    assert registry.state_path.is_file()


def test_observe_heartbeat_creates_pending_candidate_for_unknown_hw_id(tmp_path: Path):
    registry = FleetCandidateRegistry(
        state_path=str(tmp_path / "fleet_candidates.json"),
        events_path=str(tmp_path / "fleet_candidate_events.jsonl"),
    )

    candidate = registry.observe_heartbeat(
        {
            "hw_id": "101",
            "pos_id": 0,
            "detected_pos_id": 12,
            "ip": "10.0.0.101",
            "timestamp": 1_700_000_000_000,
            "runtime_mode": "real",
        },
        load_config=lambda: [{"hw_id": 12, "pos_id": 12, "ip": "10.0.0.12"}],
    )

    assert candidate is not None
    assert candidate.candidate_id == "real:hw-101"
    assert candidate.runtime_mode == "real"
    assert candidate.registration_state == FleetCandidateState.PENDING_OPERATOR_REVIEW
    assert candidate.detected_pos_id == "12"
    assert candidate.primary_control_ip == "10.0.0.101"


def test_registry_creates_empty_state_file_on_first_boot(tmp_path: Path):
    state_path = tmp_path / "fleet_candidates.json"
    events_path = tmp_path / "fleet_candidate_events.jsonl"

    registry = FleetCandidateRegistry(
        state_path=str(state_path),
        events_path=str(events_path),
    )

    assert registry.list_candidates(load_config=lambda: []) == []
    assert state_path.exists()
    assert '"candidates": []' in state_path.read_text(encoding="utf-8")


def test_registry_keeps_sitl_and_real_candidates_in_separate_domains(tmp_path: Path):
    registry = FleetCandidateRegistry(
        state_path=str(tmp_path / "fleet_candidates.json"),
        events_path=str(tmp_path / "fleet_candidate_events.jsonl"),
    )

    sitl = registry.observe_heartbeat(
        {"hw_id": "5", "ip": "172.18.0.5", "timestamp": 1_700_000_000_000, "runtime_mode": "sitl"},
        load_config=lambda: [],
    )
    real = registry.observe_heartbeat(
        {"hw_id": "5", "ip": "198.51.100.12", "timestamp": 1_700_000_000_100, "runtime_mode": "real"},
        load_config=lambda: [],
    )

    assert sitl is not None
    assert real is not None
    assert sitl.candidate_id == "sitl:hw-5"
    assert real.candidate_id == "real:hw-5"
    assert [candidate.candidate_id for candidate in registry.list_candidates(load_config=lambda: [], runtime_mode="real")] == ["real:hw-5"]
    assert [candidate.candidate_id for candidate in registry.list_candidates(load_config=lambda: [], runtime_mode="sitl")] == ["sitl:hw-5"]


def test_announce_marks_conflict_when_hw_id_matches_existing_fleet_member(tmp_path: Path):
    registry = FleetCandidateRegistry(
        state_path=str(tmp_path / "fleet_candidates.json"),
        events_path=str(tmp_path / "fleet_candidate_events.jsonl"),
    )

    candidate = registry.announce_candidate(
        FleetCandidateAnnounceRequest(
            node_uuid="node-12b",
            hw_id="12",
            hostname="drone12b",
            primary_control_ip="10.0.0.112",
            branch="main-candidate",
            runtime_mode="real",
        ),
        load_config=lambda: [{"hw_id": 12, "pos_id": 12, "ip": "10.0.0.12"}],
    )

    assert candidate.registration_state == FleetCandidateState.CONFLICT
    assert "hw_id_already_in_fleet" in candidate.conflict_reasons
    assert candidate.node_uuid == "node-12b"


def test_accept_candidate_appends_new_fleet_member(tmp_path: Path):
    registry = FleetCandidateRegistry(
        state_path=str(tmp_path / "fleet_candidates.json"),
        events_path=str(tmp_path / "fleet_candidate_events.jsonl"),
    )
    saved_config = []

    registry.observe_heartbeat(
        {"hw_id": "101", "ip": "10.0.0.101", "timestamp": 1_700_000_000_000, "runtime_mode": "real"},
        load_config=lambda: [],
    )

    def _save_config(updated):
        saved_config[:] = updated

    candidate, warnings = registry.accept_candidate(
        "real:hw-101",
        FleetCandidateAcceptRequest(
            pos_id=12,
            mavlink_port=14550,
            serial_port="",
            baudrate=0,
            notes="Accepted spare",
        ),
        load_config=lambda: list(saved_config),
        save_config=_save_config,
        validate_and_process_config=_validate_stub,
    )

    assert candidate.registration_state == FleetCandidateState.ACCEPTED
    assert candidate.resolution == "accepted_as_new"
    assert warnings == []
    assert saved_config == [
        {
            "hw_id": 101,
            "pos_id": 12,
            "ip": "10.0.0.101",
            "mavlink_port": 14550,
            "serial_port": "",
            "baudrate": 0,
            "notes": "Accepted spare",
        }
    ]


def test_replace_candidate_rewrites_config_and_swarm_follow_references(tmp_path: Path):
    registry = FleetCandidateRegistry(
        state_path=str(tmp_path / "fleet_candidates.json"),
        events_path=str(tmp_path / "fleet_candidate_events.jsonl"),
    )

    config_rows = [
        {"hw_id": 12, "pos_id": 12, "ip": "10.0.0.12", "mavlink_port": 14550, "serial_port": "", "baudrate": 0},
        {"hw_id": 20, "pos_id": 20, "ip": "10.0.0.20", "mavlink_port": 14550, "serial_port": "", "baudrate": 0},
    ]
    swarm_rows = [
        {"hw_id": 12, "follow": 0, "offset_x": 0.0, "offset_y": 0.0, "offset_z": 0.0, "frame": "body"},
        {"hw_id": 20, "follow": 12, "offset_x": 3.0, "offset_y": 0.0, "offset_z": 0.0, "frame": "body"},
    ]

    registry.observe_heartbeat(
        {"hw_id": "101", "ip": "10.0.0.101", "timestamp": 1_700_000_000_000, "runtime_mode": "real"},
        load_config=lambda: list(config_rows),
    )

    candidate, warnings = registry.replace_candidate(
        "real:hw-101",
        FleetCandidateReplaceRequest(target_hw_id=12, notes="Field spare swap"),
        load_config=lambda: list(config_rows),
        save_config=lambda updated: config_rows.__setitem__(slice(None), updated),
        load_swarm=lambda: list(swarm_rows),
        save_swarm=lambda updated: swarm_rows.__setitem__(slice(None), updated),
        validate_and_process_config=_validate_stub,
    )

    assert candidate.registration_state == FleetCandidateState.ACCEPTED
    assert candidate.resolution == "replaced_existing"
    assert candidate.replacement_target_hw_id == "12"
    assert candidate.replacement_target_pos_id == "12"
    assert warnings == []
    assert config_rows[0]["hw_id"] == 101
    assert config_rows[0]["pos_id"] == 12
    assert swarm_rows[0]["hw_id"] == 101
    assert swarm_rows[1]["follow"] == 101


def test_recover_candidate_updates_existing_config_for_same_hw_id(tmp_path: Path):
    registry = FleetCandidateRegistry(
        state_path=str(tmp_path / "fleet_candidates.json"),
        events_path=str(tmp_path / "fleet_candidate_events.jsonl"),
    )

    config_rows = [
        {"hw_id": 12, "pos_id": 12, "ip": "10.0.0.12", "mavlink_port": 14550, "serial_port": "", "baudrate": 0},
    ]

    registry.announce_candidate(
        FleetCandidateAnnounceRequest(
            node_uuid="node-12b",
            hw_id="12",
            hostname="drone12b",
            primary_control_ip="10.0.0.212",
            runtime_mode="real",
        ),
        load_config=lambda: list(config_rows),
    )

    candidate, warnings = registry.recover_candidate(
        "real:node-12b",
        FleetCandidateRecoverRequest(
            mavlink_port=14620,
            notes="Recovered same airframe with new companion",
        ),
        load_config=lambda: list(config_rows),
        save_config=lambda updated: config_rows.__setitem__(slice(None), updated),
        validate_and_process_config=_validate_stub,
    )

    assert candidate.registration_state == FleetCandidateState.ACCEPTED
    assert candidate.resolution == "recovered_existing"
    assert candidate.replacement_target_hw_id == "12"
    assert candidate.replacement_target_pos_id == "12"
    assert warnings == []
    assert config_rows[0]["hw_id"] == 12
    assert config_rows[0]["ip"] == "10.0.0.212"
    assert config_rows[0]["mavlink_port"] == 14620
    assert config_rows[0]["notes"] == "Recovered same airframe with new companion"


@pytest.mark.parametrize("operation", ["accept", "replace", "recover"])
def test_enrollment_rechecks_address_owner_and_saves_canonical_route(tmp_path, operation):
    state = tmp_path / "candidates.json"
    events = tmp_path / "events.jsonl"
    registry = FleetCandidateRegistry(str(state), str(events))
    new_member = 12 if operation == "recover" else 101
    current_rows = [] if operation == "accept" else [
        {"hw_id": 12, "pos_id": 12, "ip": "2001:db8::12", "mavlink_port": 14550}
    ]
    candidate = registry.announce_candidate(
        FleetCandidateAnnounceRequest(
            hw_id=str(new_member), node_uuid=f"test-{new_member}", runtime_mode="real",
            primary_control_ip="2001:db8:0000::77",
        ),
        load_config=lambda: list(current_rows),
    )
    # Another device acquired the proposed route after the original announcement.
    current_rows.append({"hw_id": 77, "pos_id": 77, "ip": "2001:db8::77", "mavlink_port": 14550})
    preview = registry.get_candidate(candidate.candidate_id, load_config=lambda: list(current_rows))
    assert "ip_already_in_fleet" in preview.conflict_reasons
    save_config = Mock()
    save_swarm = Mock()
    callbacks = dict(load_config=lambda: list(current_rows), save_config=save_config,
                     validate_and_process_config=_validate_stub)

    def resolve(ip=None):
        if operation == "accept":
            return registry.accept_candidate(
                candidate.candidate_id, FleetCandidateAcceptRequest(pos_id=12, mavlink_port=14550, ip=ip),
                **callbacks,
            )
        if operation == "replace":
            return registry.replace_candidate(
                candidate.candidate_id, FleetCandidateReplaceRequest(target_hw_id=12, ip=ip),
                load_swarm=lambda: [], save_swarm=save_swarm, **callbacks,
            )
        return registry.recover_candidate(candidate.candidate_id, FleetCandidateRecoverRequest(ip=ip),
                                          **callbacks)

    before_state, before_events = state.read_bytes(), events.read_bytes()
    with pytest.raises(FleetCandidateConflictError, match="assigned to H77"):
        resolve()
    save_config.assert_not_called()
    save_swarm.assert_not_called()
    assert (state.read_bytes(), events.read_bytes()) == (before_state, before_events)

    # The operator can select a free address, or retain the original member's
    # route during recover/replace. Store the canonical representation.
    resolved, _ = resolve("2001:0DB8:0:0:0:0:0:12")
    assert resolved.registration_state == FleetCandidateState.ACCEPTED
    rows = save_config.call_args.args[0]
    assert next(row["ip"] for row in rows if row["hw_id"] == new_member) == "2001:db8::12"
    assert next(row["ip"] for row in rows if row["hw_id"] == 77) == "2001:db8::77"


def _interface_heartbeat(
    now, *, node="companion-a", hw="101", runtime_mode="real", lan="192.168.1.101", vpn="100.97.0.101",
):
    return {
        "hw_id": hw, "ip": "192.168.1.9", "timestamp": now, "runtime_mode": runtime_mode,
        "network_info": {"enrollment_endpoints": {
            "node_uuid": node, "hw_id": hw, "runtime_mode": runtime_mode, "observed_at_ms": now,
            "addresses": [
                {"interface": "eth0", "network": "lan", "ip": lan},
                {"interface": "wt0", "network": "vpn", "ip": vpn},
            ],
        }},
    }


def _announce_interface_heartbeat(registry, heartbeat, load_config):
    identity = heartbeat["network_info"]["enrollment_endpoints"]
    return registry.announce_candidate(FleetCandidateAnnounceRequest(
        node_uuid=identity["node_uuid"], hw_id=identity["hw_id"], runtime_mode=identity["runtime_mode"],
    ), load_config=load_config)


def test_file_backed_recovery_only_retires_the_previous_slot_in_its_mode(tmp_path, monkeypatch):
    registry = FleetCandidateRegistry(tmp_path / "candidates.json", tmp_path / "events.jsonl")
    now = 1_800_000_000_000
    monkeypatch.setattr(fleet_candidates, "_now_ms", lambda: now)
    rows = [{"hw_id": 101, "pos_id": 1, "ip": "192.168.1.101"},
            {"hw_id": 102, "pos_id": 2, "ip": "192.168.1.102"}]
    load = lambda: rows
    def save(updated):
        rows[:] = updated

    callbacks = dict(load_config=load, save_config=save, validate_and_process_config=_validate_stub)
    for mode, hw, node in (("sitl", "101", "simulation"), ("real", "102", "neighbor"),
                           ("real", "101", "original"), ("real", "101", "reinstalled")):
        announced = registry.announce_candidate(FleetCandidateAnnounceRequest(
            runtime_mode=mode, hw_id=hw, node_uuid=node,
        ), load_config=load)
        registry.recover_candidate(announced.candidate_id, FleetCandidateRecoverRequest(), **callbacks)
    registry = FleetCandidateRegistry(registry.state_path, registry.events_path)
    heartbeat = _interface_heartbeat(now, node="original")
    seen = registry.observe_heartbeat(heartbeat, load_config=load)
    assert seen.node_uuid == "original" and seen.registration_state == FleetCandidateState.SUPERSEDED
    for mode, hw, node in (("sitl", "101", "simulation"), ("real", "102", "neighbor"),
                           ("real", "101", "reinstalled")):
        with registry.enrolled_receiver(hw, runtime_mode=mode, load_config=load) as (active, row):
            assert active.node_uuid == node and str(row["hw_id"]) == hw
            assert active.last_heartbeat is None
    with pytest.raises(FleetCandidateConflictError, match="superseded"):
        registry.update_candidate_state(seen.candidate_id, new_state=FleetCandidateState.IGNORED, load_config=load)
    with pytest.raises(FleetCandidateConflictError, match="superseded"):
        registry.replace_candidate(seen.candidate_id, FleetCandidateReplaceRequest(target_hw_id=102), **callbacks,
                                   load_swarm=lambda: [], save_swarm=lambda _: pytest.fail("unexpected write"))
    anonymous = registry.announce_candidate(FleetCandidateAnnounceRequest(runtime_mode="real", hw_id="101"),
                                            load_config=load)
    before = registry.state_path.read_bytes(), registry.events_path.read_bytes()
    with pytest.raises(FleetCandidateConflictError, match="requires a companion UUID"):
        registry.recover_candidate(anonymous.candidate_id, FleetCandidateRecoverRequest(), **callbacks)
    assert (registry.state_path.read_bytes(), registry.events_path.read_bytes()) == before


@pytest.mark.parametrize("operation", ["accept", "replace", "recover"])
def test_only_the_manually_reviewed_interface_address_is_saved(tmp_path, monkeypatch, operation):
    now = 1_800_000_000_000
    monkeypatch.setattr("fleet_candidates._now_ms", lambda: now)
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    fleet = [] if operation == "accept" else [{"hw_id": 12, "pos_id": 12, "ip": "10.0.0.12"}]
    hw = "12" if operation == "recover" else "101"
    candidate = registry.announce_candidate(
        FleetCandidateAnnounceRequest(node_uuid="companion-a", hw_id=hw, runtime_mode="real"),
        load_config=lambda: fleet,
    )
    observation = registry.observe_heartbeat(_interface_heartbeat(now, hw=hw), load_config=lambda: fleet)
    assert observation.candidate_id == candidate.candidate_id
    assert [(entry.network, entry.ip) for entry in observation.endpoint_report.addresses] == [
        ("lan", "192.168.1.101"), ("vpn", "100.97.0.101"),
    ]
    assert observation.primary_control_ip is None
    save_config = Mock()
    callbacks = dict(load_config=lambda: fleet, save_config=save_config, validate_and_process_config=_validate_stub)
    endpoint_review = dict(node_uuid="companion-a", hw_id=hw, runtime_mode="real", interface="wt0")

    def save(ip, review=endpoint_review):
        if operation == "accept":
            request = FleetCandidateAcceptRequest(pos_id=12, mavlink_port=14550, ip=ip, endpoint_review=review)
            return registry.accept_candidate(candidate.candidate_id, request, **callbacks)
        if operation == "replace":
            request = FleetCandidateReplaceRequest(target_hw_id=12, ip=ip, endpoint_review=review)
            return registry.replace_candidate(
                candidate.candidate_id, request, load_swarm=lambda: [], save_swarm=Mock(), **callbacks,
            )
        request = FleetCandidateRecoverRequest(ip=ip, endpoint_review=review)
        return registry.recover_candidate(candidate.candidate_id, request, **callbacks)

    with pytest.raises(FleetCandidateValidationError, match="Choose a control address"):
        save(None, None)
    with pytest.raises(FleetCandidateConflictError, match="no longer current"):
        save("192.168.1.101")
    with pytest.raises(FleetCandidateConflictError, match="no longer current"):
        save("100.97.0.101", {**endpoint_review, "node_uuid": "other-companion"})
    save_config.assert_not_called()
    accepted, _warnings = save("100.97.0.101")
    assert accepted.primary_control_ip == "100.97.0.101"
    assert accepted.endpoint_report is None
    assert save_config.call_args.args[0][0]["ip"] == "100.97.0.101"
    assert "192.168.1.101" not in str(save_config.call_args)


def test_interface_evidence_expires_and_legacy_or_delayed_heartbeat_cannot_republish_it(tmp_path, monkeypatch):
    now = 1_800_000_000_000
    monkeypatch.setattr("fleet_candidates._now_ms", lambda: now)
    paths = (str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    registry = FleetCandidateRegistry(*paths)
    load = lambda: []
    old = {"hw_id": "101", "ip": "192.168.1.5", "timestamp": now, "runtime_mode": "real"}
    placeholder = registry.observe_heartbeat(old, load_config=load)
    assert placeholder.primary_control_ip == "192.168.1.5"
    assert placeholder.endpoint_observation_supported is False

    first = _interface_heartbeat(now)
    unbound = registry.observe_heartbeat(first, load_config=load)
    assert unbound.node_uuid is None
    assert unbound.endpoint_report is None
    assert unbound.primary_control_ip == placeholder.primary_control_ip
    assert not unbound.endpoint_observation_supported
    asserted = _announce_interface_heartbeat(registry, first, load)
    assert asserted.candidate_id == placeholder.candidate_id
    candidate = registry.observe_heartbeat(first, load_config=load)
    assert candidate.candidate_id == placeholder.candidate_id
    assert candidate.node_uuid == "companion-a"
    assert candidate.endpoint_report is not None
    now += 1000
    refreshed = registry.observe_heartbeat(_interface_heartbeat(now, lan="192.168.1.150"), load_config=load)
    assert refreshed.endpoint_report.addresses[0].ip == "192.168.1.150"
    assert registry.observe_heartbeat(first, load_config=load) is None
    assert registry.get_candidate(candidate.candidate_id, load_config=load).endpoint_report == refreshed.endpoint_report

    now += 25_000
    assert registry.observe_heartbeat({**old, "timestamp": now}, load_config=load) is None
    expired = registry.get_candidate(candidate.candidate_id, load_config=load)
    assert expired.endpoint_observation_supported is True
    assert expired.endpoint_report is None
    assert FleetCandidateRegistry(*paths).get_candidate(candidate.candidate_id, load_config=load).endpoint_report is None
    request = FleetCandidateAcceptRequest(pos_id=12, mavlink_port=14550, ip="100.97.0.101",
        endpoint_review=dict(node_uuid="companion-a", hw_id="101", runtime_mode="real", interface="wt0"))
    save_config = Mock()
    with pytest.raises(FleetCandidateConflictError, match="no longer current"):
        registry.accept_candidate(candidate.candidate_id, request, load_config=load, save_config=save_config,
                                  validate_and_process_config=_validate_stub)
    save_config.assert_not_called()


def test_distinct_candidates_keep_their_own_evidence_and_cannot_claim_the_same_route(tmp_path, monkeypatch):
    now = 1_800_000_000_000
    monkeypatch.setattr("fleet_candidates._now_ms", lambda: now)
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    load = lambda: []
    first_beat = _interface_heartbeat(now)
    second_beat = _interface_heartbeat(now, node="companion-b", hw="102")
    _announce_interface_heartbeat(registry, first_beat, load)
    _announce_interface_heartbeat(registry, second_beat, load)
    primary = registry.observe_heartbeat(first_beat, load_config=load)
    peer = registry.observe_heartbeat(second_beat, load_config=load)
    assert peer.node_uuid == "companion-b"
    candidate = registry.get_candidate(primary.candidate_id, load_config=load)
    assert candidate.endpoint_conflicts["192.168.1.101"] == "H102 (companion-b)"
    save_config = Mock()
    request = FleetCandidateAcceptRequest(pos_id=12, mavlink_port=14550, ip="192.168.1.101",
        endpoint_review=dict(node_uuid="companion-a", hw_id="101", runtime_mode="real", interface="eth0"))
    with pytest.raises(FleetCandidateConflictError, match="also reported by H102"):
        registry.accept_candidate(candidate.candidate_id, request, load_config=load, save_config=save_config,
                                  validate_and_process_config=_validate_stub)
    duplicate_beat = _interface_heartbeat(now, node="companion-c", lan="192.168.2.101")
    assert registry.observe_heartbeat(duplicate_beat, load_config=load) is None
    _announce_interface_heartbeat(registry, duplicate_beat, load)
    duplicate = registry.observe_heartbeat(duplicate_beat, load_config=load)
    assert duplicate.candidate_id != primary.candidate_id
    assert duplicate.node_uuid == "companion-c"
    assert "duplicate_candidate_hw_id" in duplicate.conflict_reasons
    with pytest.raises(FleetCandidateConflictError, match="Another active candidate"):
        registry.accept_candidate(candidate.candidate_id, request, load_config=load, save_config=save_config,
                                  validate_and_process_config=_validate_stub)
    sitl_beat = _interface_heartbeat(now, runtime_mode="sitl")
    _announce_interface_heartbeat(registry, sitl_beat, load)
    paired_sitl = registry.observe_heartbeat(sitl_beat, load_config=load)
    assert paired_sitl.candidate_id != primary.candidate_id
    assert not registry.get_candidate(paired_sitl.candidate_id, load_config=load).endpoint_conflicts
    assert paired_sitl.endpoint_report.runtime_mode == "sitl"
    save_config.assert_not_called()


def test_accepted_peer_can_still_report_a_conflicting_secondary_interface(tmp_path, monkeypatch):
    now = 1_800_000_000_000
    monkeypatch.setattr("fleet_candidates._now_ms", lambda: now)
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    fleet = []
    callbacks = dict(load_config=lambda: fleet, save_config=lambda updated: fleet.__setitem__(slice(None), updated),
                     validate_and_process_config=_validate_stub)
    first_beat = _interface_heartbeat(now)
    second_beat = _interface_heartbeat(now, node="companion-b", hw="102", lan="192.168.1.102")
    _announce_interface_heartbeat(registry, first_beat, lambda: fleet)
    _announce_interface_heartbeat(registry, second_beat, lambda: fleet)
    first = registry.observe_heartbeat(first_beat, load_config=lambda: fleet)
    registry.accept_candidate(first.candidate_id, FleetCandidateAcceptRequest(
        pos_id=12, ip="192.168.1.101", mavlink_port=14550,
        endpoint_review=dict(node_uuid="companion-a", hw_id="101", runtime_mode="real", interface="eth0"),
    ), **callbacks)
    second = registry.observe_heartbeat(second_beat, load_config=lambda: fleet)
    listed = registry.list_candidates(load_config=lambda: fleet)
    assert [candidate.candidate_id for candidate in listed] == [second.candidate_id]
    assert listed[0].endpoint_conflicts == {"100.97.0.101": "H101 (companion-a)"}
    with pytest.raises(FleetCandidateConflictError, match="also reported by H101"):
        registry.accept_candidate(second.candidate_id, FleetCandidateAcceptRequest(
            pos_id=13, ip="100.97.0.101", mavlink_port=14550,
            endpoint_review=dict(node_uuid="companion-b", hw_id="102", runtime_mode="real", interface="wt0"),
        ), **callbacks)
    assert len(fleet) == 1


@pytest.mark.parametrize("field,value", [
    ("hw_id", "999"),
    ("runtime_mode", "sitl"),
    ("addresses", [{"interface": "eth0", "network": "lan", "ip": "127.0.0.1"}]),
    ("addresses", [{"interface": "eth0", "network": "lan", "ip": "192.168.1.5"}] * 17),
])
def test_invalid_metadata_does_not_publish_a_primary_but_a_legacy_heartbeat_can(tmp_path, monkeypatch, field, value):
    now = 1_800_000_000_000
    monkeypatch.setattr("fleet_candidates._now_ms", lambda: now)
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    heartbeat = _interface_heartbeat(now)
    heartbeat["network_info"]["enrollment_endpoints"][field] = value
    candidate = registry.observe_heartbeat(heartbeat, load_config=lambda: [])
    assert candidate.primary_control_ip is None
    assert candidate.endpoint_report is None
    assert candidate.endpoint_observation_supported is False
    del heartbeat["network_info"]
    legacy = registry.observe_heartbeat(heartbeat, load_config=lambda: [])
    assert legacy.candidate_id == candidate.candidate_id
    assert legacy.primary_control_ip == heartbeat["ip"]


@pytest.mark.parametrize("skew_ms", [-3_600_000, 3_600_000])
def test_bad_companion_clock_does_not_make_an_interface_address_current(tmp_path, monkeypatch, skew_ms):
    now = 1_800_000_000_000
    monkeypatch.setattr("fleet_candidates._now_ms", lambda: now)
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    heartbeat = _interface_heartbeat(now + skew_ms)
    unannounced = registry.observe_heartbeat(heartbeat, load_config=lambda: [])
    assert unannounced.primary_control_ip is None
    assert unannounced.endpoint_report is None
    candidate = _announce_interface_heartbeat(registry, heartbeat, lambda: [])
    assert registry.observe_heartbeat(heartbeat, load_config=lambda: []) is None
    candidate = registry.get_candidate(candidate.candidate_id, load_config=lambda: [])
    assert candidate.endpoint_report is None


def test_reports_and_announcements_cannot_overwrite_a_different_identity(tmp_path, monkeypatch):
    now = 1_800_000_000_000
    monkeypatch.setattr("fleet_candidates._now_ms", lambda: now)
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    load = lambda: []
    original_beat = _interface_heartbeat(now)
    original = _announce_interface_heartbeat(registry, original_beat, load)
    wrong_uuid = _interface_heartbeat(now, node="other-node", lan="192.168.1.200")
    assert registry.observe_heartbeat(wrong_uuid, load_config=load) is None
    untouched = registry.get_candidate(original.candidate_id, load_config=load)
    assert untouched.primary_control_ip is None
    assert untouched.endpoint_report is None
    assert untouched.last_heartbeat is None
    assert untouched.node_uuid == "companion-a"

    same_uuid_different_hw = _interface_heartbeat(now, hw="400", lan="192.168.1.40", vpn="100.97.0.40")
    different = _announce_interface_heartbeat(registry, same_uuid_different_hw, load)
    assert different.candidate_id != original.candidate_id
    expected = registry.observe_heartbeat(original_beat, load_config=load)
    changed = registry.observe_heartbeat(same_uuid_different_hw, load_config=load)
    assert (expected.candidate_id, expected.endpoint_report.hw_id) == (original.candidate_id, "101")
    assert (changed.candidate_id, changed.endpoint_report.hw_id) == (different.candidate_id, "400")
    assert expected.conflict_reasons == changed.conflict_reasons == ["duplicate_candidate_node_uuid"]
    assert not registry.get_candidate(expected.candidate_id, load_config=load).endpoint_conflicts
    request = FleetCandidateAcceptRequest(pos_id=12, mavlink_port=14550, ip="192.168.1.101",
        endpoint_review=dict(node_uuid="companion-a", hw_id="101", runtime_mode="real", interface="eth0"))
    save_config = Mock()
    with pytest.raises(FleetCandidateConflictError, match="Another hardware ID uses this companion UUID"):
        registry.accept_candidate(expected.candidate_id, request, load_config=load, save_config=save_config,
                                  validate_and_process_config=_validate_stub)
    save_config.assert_not_called()

    registry.update_candidate_state(different.candidate_id, new_state=FleetCandidateState.REJECTED, load_config=load)
    assert not registry.get_candidate(expected.candidate_id, load_config=load).conflict_reasons
    registry.accept_candidate(expected.candidate_id, request, load_config=load, save_config=save_config,
                              validate_and_process_config=_validate_stub)
    assert save_config.call_args.args[0][0]["hw_id"] == 101


def test_accepted_companion_uuid_blocks_other_hardware_in_its_mode(tmp_path):
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    fleet = []
    load = lambda: fleet
    save = Mock(side_effect=lambda rows: fleet.__setitem__(slice(None), rows))

    def announce(hw_id, address, mode):
        return registry.announce_candidate(FleetCandidateAnnounceRequest(
            node_uuid="companion-a", hw_id=hw_id, primary_control_ip=address, runtime_mode=mode,
        ), load_config=load)

    original = announce("101", "192.168.1.101", "real")
    registry.accept_candidate(original.candidate_id, FleetCandidateAcceptRequest(pos_id=12, mavlink_port=14550),
                              load_config=load, save_config=save, validate_and_process_config=_validate_stub)
    peer = announce("400", "192.168.1.40", "real")
    assert peer.conflict_reasons == ["duplicate_candidate_node_uuid"]
    with pytest.raises(FleetCandidateConflictError, match="Another hardware ID uses this companion UUID"):
        registry.accept_candidate(peer.candidate_id, FleetCandidateAcceptRequest(pos_id=13, mavlink_port=14550),
                                  load_config=load, save_config=save, validate_and_process_config=_validate_stub)
    save.assert_called_once()

    simulation = announce("400", "192.168.1.40", "sitl")
    assert not simulation.conflict_reasons
    registry.accept_candidate(simulation.candidate_id, FleetCandidateAcceptRequest(pos_id=13, mavlink_port=14550),
                              load_config=load, save_config=save, validate_and_process_config=_validate_stub)
    assert [row["hw_id"] for row in fleet] == [101, 400]


def test_recovery_of_existing_hardware_keeps_previous_uuid_history(tmp_path):
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    fleet = []
    callbacks = dict(load_config=lambda: fleet, save_config=lambda rows: fleet.__setitem__(slice(None), rows),
                     validate_and_process_config=_validate_stub)
    original = registry.announce_candidate(FleetCandidateAnnounceRequest(
        node_uuid="old-companion", hw_id="101", primary_control_ip="192.168.1.101", runtime_mode="real",
    ), load_config=lambda: fleet)
    registry.accept_candidate(original.candidate_id, FleetCandidateAcceptRequest(pos_id=12, mavlink_port=14550),
                              **callbacks)
    returning = registry.announce_candidate(FleetCandidateAnnounceRequest(
        node_uuid="new-companion", hw_id="101", primary_control_ip="192.168.1.102", runtime_mode="real",
    ), load_config=lambda: fleet)
    assert returning.conflict_reasons == ["hw_id_already_in_fleet"]
    registry.recover_candidate(returning.candidate_id, FleetCandidateRecoverRequest(), **callbacks)
    assert fleet[0]["ip"] == "192.168.1.102"
    assert registry.get_candidate(original.candidate_id, load_config=lambda: fleet).node_uuid == "old-companion"


@pytest.mark.parametrize("skew", [-86_400_000, 86_400_000])
def test_candidate_contact_uses_station_time(tmp_path, monkeypatch, skew):
    now = 1_800_000_000_000
    monkeypatch.setattr("fleet_candidates._now_ms", lambda: now)
    registry = FleetCandidateRegistry(str(tmp_path / "candidates.json"), str(tmp_path / "events.jsonl"))
    load = lambda: []
    candidate = registry.announce_candidate(FleetCandidateAnnounceRequest(
        node_uuid="companion-a", hw_id="101", runtime_mode="real", timestamp=now + skew,
    ), load_config=load)
    assert candidate.first_seen == candidate.last_seen == candidate.last_announce == now
    now += 1000
    packet = dict(hw_id="101", runtime_mode="real", timestamp=now + skew)
    candidate = registry.observe_heartbeat(packet, load_config=load)
    assert candidate.last_seen == candidate.last_heartbeat == now
    assert candidate.heartbeat_status == "online"
    assert candidate.endpoint_report is None
    now += 86_400_000
    assert registry.get_candidate(candidate.candidate_id, load_config=load).heartbeat_status == "offline"

    now += 1000
    legacy = registry.observe_heartbeat(dict(hw_id="102", runtime_mode="real", timestamp=now + skew), load_config=load)
    assert legacy.first_seen == legacy.last_seen == legacy.last_heartbeat == now


def test_legacy_future_contact_cannot_come_online_after_restart(tmp_path, monkeypatch):
    saved_at = 1_800_000_000_000
    now = saved_at + 86_400_000
    monkeypatch.setattr("fleet_candidates._now_ms", lambda: now)
    path = tmp_path / "candidates.json"
    path.write_text(json.dumps({"version": 1, "updated_at": saved_at, "candidates": [{
        "candidate_id": "real:companion-a", "node_uuid": "companion-a", "hw_id": "101",
        "runtime_mode": "real", "first_seen": now, "last_seen": now,
        "last_announce": now, "last_heartbeat": now,
        "registration_state": "pending_operator_review",
    }]}))
    registry = FleetCandidateRegistry(str(path), str(tmp_path / "events.jsonl"))
    candidate = registry.get_candidate("real:companion-a", load_config=lambda: [])
    assert candidate.heartbeat_status == "unknown"
    assert candidate.last_heartbeat is None
    assert candidate.first_seen == candidate.last_seen == candidate.last_announce == saved_at
    returned = registry.observe_heartbeat(dict(hw_id="101", runtime_mode="real", timestamp=saved_at),
                                          load_config=lambda: [])
    assert returned.last_heartbeat == returned.last_seen == now
    assert returned.heartbeat_status == "online"


def test_accepted_changed_address_uses_fresh_read_evidence_and_recovers_only_the_named_row(tmp_path, monkeypatch):
    now = 1_800_000_000_000
    monkeypatch.setattr("fleet_candidates._now_ms", lambda: now)
    registry = FleetCandidateRegistry(tmp_path / "candidates.json", tmp_path / "events.jsonl")
    fleet = []
    load = lambda: fleet
    callbacks = dict(load_config=load, save_config=lambda rows: fleet.__setitem__(slice(None), rows),
                     validate_and_process_config=_validate_stub)
    ids = []
    for hw, uuid, address in (("101", "companion-a", "192.168.1.101"), ("102", "companion-b", "192.168.1.102")):
        beat = _interface_heartbeat(now, hw=hw, node=uuid, lan=address)
        candidate = _announce_interface_heartbeat(registry, beat, load)
        registry.observe_heartbeat(beat, load_config=load)
        registry.accept_candidate(candidate.candidate_id, FleetCandidateAcceptRequest(
            pos_id=int(hw), mavlink_port=14550, ip=address,
            endpoint_review=dict(hw_id=hw, node_uuid=uuid, runtime_mode="real", interface="eth0")), **callbacks)
        ids.append(candidate.candidate_id)
    original_b = fleet[1].copy()
    assert all(c.endpoint_report is None for c in registry.list_candidates(load_config=load, include_inactive=True))
    now += 1
    assert registry.observe_heartbeat(_interface_heartbeat(now, node="unknown", lan="192.168.1.111"), load_config=load) is None
    assert registry.get_candidate(ids[0], load_config=load).endpoint_report is None
    registry.observe_heartbeat(_interface_heartbeat(now, lan="192.168.1.111"), load_config=load)
    assert registry.list_candidates(load_config=load) == []
    rows = {c.candidate_id:c for c in registry.list_candidates(load_config=load, include_inactive=True)}
    a = registry.get_candidate(ids[0], load_config=load)
    assert a == rows[ids[0]] and rows[ids[1]].endpoint_report is None
    assert a.endpoint_conflicts == {"100.97.0.101": "H102 (companion-b)"}
    assert [r.ip for r in a.endpoint_report.addresses] == ["192.168.1.111","100.97.0.101"]
    for other_address in ("companion.example.test", "2001:db8::101"):
        other_config = [dict(fleet[0], ip=other_address), fleet[1]]
        assert registry.get_candidate(ids[0], load_config=lambda: other_config).endpoint_report is None
    duplicate_rows = [*fleet, dict(fleet[0], ip="192.168.1.120")]
    assert registry.get_candidate(ids[0], load_config=lambda: duplicate_rows).endpoint_report is None
    assert a.primary_control_ip == fleet[0]["ip"] == "192.168.1.101"
    assert all("endpoint_report" not in r for r in json.loads(registry.state_path.read_text())["candidates"])

    def recover(address):
        report = a.endpoint_report
        entry = next(r for r in report.addresses if r.ip == address)
        return registry.recover_candidate(a.candidate_id, FleetCandidateRecoverRequest(
            ip=entry.ip, endpoint_review=dict(node_uuid=report.node_uuid, hw_id=report.hw_id,
            runtime_mode=report.runtime_mode, interface=entry.interface)), **callbacks)

    with pytest.raises(FleetCandidateConflictError, match="also reported"):
        recover("100.97.0.101")
    now += 86_400_000
    assert registry.get_candidate(ids[0], load_config=load).endpoint_report is None
    with pytest.raises(FleetCandidateConflictError, match="no longer current"):
        recover("192.168.1.111")
    registry.observe_heartbeat(_interface_heartbeat(now, lan="192.168.1.111"), load_config=load)
    recover("192.168.1.111")
    assert fleet[0]["ip"] == "192.168.1.111" and fleet[1] == original_b
    assert registry.get_candidate(ids[0], load_config=load).endpoint_report is None
