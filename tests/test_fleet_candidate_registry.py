from pathlib import Path
from unittest.mock import Mock

import pytest

from fleet_candidates import FleetCandidateConflictError, FleetCandidateRegistry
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
