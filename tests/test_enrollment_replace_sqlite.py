"""Crash recovery of station configuration and physical enrollment files, on local fixtures."""
import json
import multiprocessing
import os
import sqlite3
from contextlib import closing

import pytest

from fleet_candidates import FleetCandidateConflictError, FleetCandidateRegistry
from schemas import (
    FleetCandidateAcceptRequest, FleetCandidateAnnounceRequest, FleetCandidateRecoverRequest,
    FleetCandidateReplaceRequest, FleetCandidateState,
)
from src.project_data.active_station import ActiveStationStore, build_staged_database


FLEET = [{"hw_id": 12, "pos_id": 4, "ip": "192.0.2.12", "vendor": "retained"},
         {"hw_id": 30, "pos_id": 5, "ip": "192.0.2.30"}]
SWARM = [{"hw_id": 12, "follow": 0}, {"hw_id": 30, "follow": 12, "offset_x": 7}]
CANDIDATE = "sitl:test-node"


def _open(root):
    store = ActiveStationStore(root / "active.sqlite3", "sitl")
    registry = FleetCandidateRegistry(root / "state.json", root / "events.jsonl", station_store=store)
    return store, registry


def test_missing_registry_after_completed_replacement_does_not_start_an_empty_installation(tmp_path):
    store, registry = _seed(tmp_path)
    _replace(registry, store)
    registry.state_path.unlink()
    registry.events_path.unlink()
    with pytest.raises(FileNotFoundError, match="registry is missing"):
        _open(tmp_path)
    assert not registry.state_path.exists()


def _seed(root):
    path = root / "active.sqlite3"
    path.touch()
    build_staged_database(path, "sitl", FLEET, SWARM)
    store, registry = _open(root)
    registry.announce_candidate(FleetCandidateAnnounceRequest(
        runtime_mode="sitl", node_uuid="test-node", hw_id="18", primary_control_ip="192.0.2.18",
    ), load_config=lambda: store.read("fleet"))
    # Preserve bytes from old writers, including historic formatting and a final record
    # lacking its optional trailing newline.
    with registry.events_path.open("ab") as stream:
        stream.write(b'{ "event_type" : "historic", "extra" : 12 }')
    return store, registry


def _validate(rows):
    return {"updated_config": rows, "summary": {"missing_trajectories_count": 1}}


def _replace(registry, store, validate=_validate, **overrides):
    return registry.replace_candidate(
        CANDIDATE, FleetCandidateReplaceRequest(target_hw_id=12, **overrides),
        load_config=lambda: store.read("fleet"), load_swarm=lambda: store.read("swarm"),
        save_config=lambda rows: store.write("fleet", rows), save_swarm=lambda rows: store.write("swarm", rows),
        validate_and_process_config=validate,
    )


def _interrupt(root, phase):
    store, registry = _open(root)

    def stop(*args):
        os._exit(83)

    if phase == "after_fleet":
        write = store.write

        def stop_after_fleet(domain, rows):
            write(domain, rows)
            if domain == "fleet":
                stop()

        store.write = stop_after_fleet
    elif phase == "before_commit":
        record = store.record_receipt

        def stop_before_commit(*args):
            record(*args)
            stop()

        store.record_receipt = stop_before_commit
    elif phase == "after_commit":
        import formation_watch
        formation_watch.notify_formation_saved = stop
    elif phase == "during_event":
        def interrupt_append(receipt):
            with registry.events_path.open("ab") as stream:
                stream.write(b"\n" + json.dumps(receipt["event"], sort_keys=True).encode()[:31])
            stop()

        registry._deliver_event_locked = interrupt_append
    elif phase == "after_event":
        store.finish_receipt = stop
    _replace(registry, store)
    if phase == "after_delivery":
        stop()


@pytest.mark.parametrize("phase", [
    "after_fleet", "before_commit", "after_commit", "during_event", "after_event", "after_delivery",
])
def test_process_exit_and_lost_reply(tmp_path, phase):
    store, registry = _seed(tmp_path)
    old = registry.state_path.read_bytes(), registry.events_path.read_bytes()
    process = multiprocessing.get_context("fork").Process(target=_interrupt, args=(tmp_path, phase))
    process.start()
    process.join(10)
    assert process.exitcode == 83

    store, registry = _open(tmp_path)
    old_fleet, old_swarm = store.read_pair()
    if phase in ("after_fleet", "before_commit"):
        assert (old_fleet, old_swarm) == (FLEET, SWARM)
        assert (registry.state_path.read_bytes(), registry.events_path.read_bytes()) == old
    else:
        assert old_fleet[0]["hw_id"] == old_swarm[0]["hw_id"] == old_swarm[1]["follow"] == 18
        assert registry.get_candidate(CANDIDATE, load_config=lambda: old_fleet).resolution == "replaced_existing"

    candidate, warnings = _replace(registry, store)
    assert candidate.resolution == "replaced_existing"
    assert warnings == ["1 trajectory file warning(s) remain after replacement"]
    assert store.read_pair() == (
        [{**FLEET[0], "hw_id": 18, "ip": "192.0.2.18"}, FLEET[1]],
        [{**SWARM[0], "hw_id": 18}, {**SWARM[1], "follow": 18}],
    )
    assert not store.pending_receipts()
    journal = registry.events_path.read_bytes()
    assert journal.startswith(old[1] + b"\n")
    assert [json.loads(line)["event_type"] for line in journal.splitlines()] == [
        "candidate.announced", "historic", "candidate.replaced",
    ]
    # A retry must return the original result without erasing a later decision.
    registry.update_candidate_state(CANDIDATE, new_state=FleetCandidateState.IGNORED, reason="later",
                                    load_config=lambda: store.read("fleet"))
    before_retry = registry.state_path.read_bytes(), registry.events_path.read_bytes(), store.read_pair()
    assert _replace(registry, store) == (candidate, warnings)
    with pytest.raises(FleetCandidateConflictError):
        _replace(registry, store, notes="different request")
    assert (registry.state_path.read_bytes(), registry.events_path.read_bytes(), store.read_pair()) == before_retry


@pytest.mark.parametrize("failure", ["append", "finish"])
def test_next_registry_mutation_finishes_pending_event(tmp_path, monkeypatch, failure):
    store, registry = _seed(tmp_path)
    with monkeypatch.context() as patch:
        def fail(receipt):
            raise OSError("storage interrupted")
        if failure == "append":
            patch.setattr(registry, "_deliver_event_locked", fail)
        else:
            patch.setattr(store, "finish_receipt", fail)
        with pytest.raises(OSError, match="storage interrupted"):
            _replace(registry, store)
        with pytest.raises(OSError, match="storage interrupted"):
            registry.update_candidate_state(CANDIDATE, new_state=FleetCandidateState.IGNORED,
                                            load_config=lambda: store.read("fleet"))
    registry.update_candidate_state(CANDIDATE, new_state=FleetCandidateState.IGNORED, reason="later",
                                    load_config=lambda: store.read("fleet"))
    assert not store.pending_receipts()
    assert [json.loads(line)["event_type"] for line in registry.events_path.read_bytes().splitlines()][-2:] == [
        "candidate.replaced", "candidate.ignored",
    ]


@pytest.mark.parametrize("action", ["accept", "recover", "replace"])
def test_enrollment_holds_sqlite_writer_through_validation(tmp_path, action):
    store, registry = _seed(tmp_path)

    def validate(rows):
        with closing(sqlite3.connect(store.path, timeout=0)) as db:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                db.execute("BEGIN IMMEDIATE")
        return _validate(rows)

    callbacks = dict(load_config=lambda: store.read("fleet"), save_config=lambda rows: store.write("fleet", rows),
                     validate_and_process_config=validate)
    if action == "replace":
        _replace(registry, store, validate)
    elif action == "accept":
        registry.accept_candidate(CANDIDATE, FleetCandidateAcceptRequest(pos_id=2, mavlink_port=14550), **callbacks)
    else:
        returning = registry.announce_candidate(FleetCandidateAnnounceRequest(
            runtime_mode="sitl", node_uuid="returning", hw_id="12", primary_control_ip="192.0.2.112",
        ), load_config=callbacks["load_config"])
        registry.recover_candidate(returning.candidate_id, FleetCandidateRecoverRequest(), **callbacks)


def test_clean_registry_reads_skip_outbox_and_malformed_state_survives(tmp_path, monkeypatch):
    store, registry = _seed(tmp_path)
    monkeypatch.setattr(store, "pending_receipts", lambda: pytest.fail("unexpected outbox scan"))
    registry.get_candidate(CANDIDATE, load_config=lambda: store.read("fleet"))
    registry.list_candidates(load_config=lambda: store.read("fleet"))
    registry.observe_heartbeat({"hw_id": "19", "runtime_mode": "sitl"}, load_config=lambda: store.read("fleet"))

    state = json.loads(registry.state_path.read_bytes())
    state["candidates"].append({"candidate_id": "invalid historic row", "first_seen": "broken"})
    corrupt = json.dumps(state).encode()
    registry.state_path.write_bytes(corrupt)
    with pytest.raises(ValueError):
        _open(tmp_path)
    assert registry.state_path.read_bytes() == corrupt
