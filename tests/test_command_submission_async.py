import asyncio
import time
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from command_submission import submit_tracked_command
from command_submission_coordinator import CommandSubmissionCoordinator
from command_execution_policy import (
    CommandSubmissionAuthority,
    mission_requires_launch_armability_probe,
    resolve_mission_type,
)
from command_tracker import CommandTracker
from src.enums import CommandPhase, Mission
from schemas import SubmitCommandRequest
from tests.helpers.fake_fleet_rpc import FakeFleetRPC


def _submission_deps(*, dispatch=None, estimate=None, preparation=None, fleet_config=None, swarm=None):
    params = SimpleNamespace(
        sim_mode=False,
        GCS_COMMAND_SUBMISSION_CONCURRENCY=4,
        GCS_COMMAND_RECOVERY_SUBMISSION_CONCURRENCY=2,
        GCS_COMMAND_SUBMISSION_SHUTDOWN_GRACE_SEC=0.1,
        GCS_COMMAND_PREPARATION_PROVISIONAL_TIMEOUT_MS=300_000,
    )
    tracker = CommandTracker(max_commands=32, default_timeout_ms=60_000, mission_enum=Mission)
    coordinator = CommandSubmissionCoordinator(params)
    fleet_rpc = FakeFleetRPC(
        dispatch_impl=dispatch,
        preparation_impl=preparation,
    )
    deps = SimpleNamespace(
        Params=params,
        Mission=Mission,
        get_command_tracker=lambda: tracker,
        get_command_submission_coordinator=lambda: coordinator,
        get_fleet_rpc_service=lambda: fleet_rpc,
        load_config=lambda: fleet_config or [{"hw_id": "1", "pos_id": 1, "ip": "127.0.0.1"}],
        load_swarm=lambda: swarm or [],
        load_origin=lambda: None,
        resolve_mission_type=resolve_mission_type,
        mission_requires_launch_armability_probe=mission_requires_launch_armability_probe,
        estimate_command_tracking_timeout_ms=(estimate or (lambda *_args, **_kwargs: 60_000)),
        skybrush_dir="/tmp/skybrush",
        processed_dir="/tmp/processed",
        shapes_dir="/tmp/shapes",
        get_swarm_trajectory_folders=lambda: {"processed": "/tmp/processed"},
        swarm_trajectory_service=SimpleNamespace(
            get_dispatch_package_payload=lambda ids: {'revision': 'test-revision', 'files': {str(i): 'a' * 64 for i in ids}},
            get_validation_payload=lambda: {"success": True, "ready": True, "blockers": []},
            get_processing_status_payload=lambda: {
                "status": {"processed_drones": [], "follow_map": {}}
            },
            validate_target_scope_for_swarm_trajectory=lambda **_kwargs: [],
        ),
        telemetry_lock=nullcontext(),
        telemetry_data_all_drones={},
        log_system_event=lambda *_args, **_kwargs: None,
        log_system_warning=lambda *_args, **_kwargs: None,
        log_system_error=lambda *_args, **_kwargs: None,
    )
    return deps, tracker, coordinator


@pytest.mark.asyncio
@pytest.mark.parametrize("target_ids", [None, ["1"]])
@pytest.mark.parametrize("validation", [
    None,
    {},
    {"success": True, "ready": True, "blockers": None},
    {"success": True, "ready": True, "blockers": ["malformed"]},
    {"success": False, "ready": True, "blockers": []},
    {"success": True, "ready": False, "blockers": []},
    {"success": True, "ready": False, "blockers": [
        {"code": "swarm_trajectory_reprocess_required", "message": "Processing session is stale"}
    ]},
    {"success": True, "ready": True, "blockers": [
        {"code": "swarm_trajectory_missing_processed_drones", "message": "Missing aircraft output"}
    ]},
])
async def test_swarm_trajectory_launch_fails_closed_on_package_validation(target_ids, validation):
    dispatch = AsyncMock()
    prepare = AsyncMock()
    deps, _tracker, _coordinator = _submission_deps(dispatch=dispatch, preparation=prepare)
    deps.swarm_trajectory_service.get_validation_payload = lambda: validation
    with pytest.raises(HTTPException) as error:
        await submit_tracked_command(deps, SubmitCommandRequest(
            mission_type=Mission.SWARM_TRAJECTORY.value, target_drone_ids=target_ids,
            **({"target_scope": "all"} if target_ids is None else {})))
    assert error.value.status_code == 409
    assert "No command was dispatched" in error.value.detail
    dispatch.assert_not_awaited()
    prepare.assert_not_awaited()


@pytest.mark.asyncio
async def test_swarm_trajectory_validation_exception_prevents_launch():
    deps, _tracker, _coordinator = _submission_deps()
    def unavailable():
        raise OSError("Cannot read package")
    deps.swarm_trajectory_service.get_validation_payload = unavailable
    with pytest.raises(HTTPException, match="readiness could not be verified"):
        await submit_tracked_command(deps, SubmitCommandRequest(mission_type=4, target_scope="all"))


@pytest.mark.asyncio
@pytest.mark.parametrize("target_ids", [None, ["1"]])
async def test_swarm_trajectory_checks_scope_and_validation_for_every_launch(target_ids):
    from unittest.mock import Mock
    deps, tracker, coordinator = _submission_deps()
    validate = Mock(return_value={"success": True, "ready": True, "blockers": [],
                                  "warnings": [{"message": "Plots unavailable"}]})
    scope = Mock(return_value=[])
    deps.swarm_trajectory_service.get_validation_payload = validate
    deps.swarm_trajectory_service.validate_target_scope_for_swarm_trajectory = scope
    await coordinator.start()
    try:
        receipt = await submit_tracked_command(deps, SubmitCommandRequest(
            mission_type=4, target_drone_ids=target_ids,
            **({"target_scope": "all"} if target_ids is None else {})))
        assert (await tracker.get_status(receipt.command_id))["target_drones"] == ["1"]
        validate.assert_called_once_with()
        assert scope.call_args.kwargs["target_drone_ids"] == [1]
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
async def test_smart_swarm_rejects_leader_only_target_scope():
    deps, _tracker, _coordinator = _submission_deps(
        fleet_config=[
            {"hw_id": "1", "pos_id": 1, "ip": "127.0.0.1"},
            {"hw_id": "2", "pos_id": 2, "ip": "127.0.0.2"},
        ],
        swarm=[
            {"hw_id": 1, "follow": 0},
            {"hw_id": 2, "follow": 1, "offset_x": 6},
        ],
    )

    with pytest.raises(HTTPException, match="complete saved cluster"):
        await submit_tracked_command(deps, SubmitCommandRequest(
            mission_type=Mission.SMART_SWARM.value,
            target_drone_ids=["1"],
            idempotency_key="smart-swarm-leader-only",
        ))


@pytest.mark.asyncio
async def test_smart_swarm_accepts_complete_cluster_target_scope():
    deps, tracker, coordinator = _submission_deps(
        fleet_config=[
            {"hw_id": "1", "pos_id": 1, "ip": "127.0.0.1"},
            {"hw_id": "2", "pos_id": 2, "ip": "127.0.0.2"},
        ],
        swarm=[
            {"hw_id": 1, "follow": 0},
            {"hw_id": 2, "follow": 1, "offset_x": 6},
        ],
    )
    await coordinator.start()
    try:
        receipt = await submit_tracked_command(deps, SubmitCommandRequest(
            mission_type=Mission.SMART_SWARM.value,
            target_drone_ids=["1", "2"],
            idempotency_key="smart-swarm-complete-cluster",
        ))
        status = await tracker.get_status(receipt.command_id)
        assert status["target_drones"] == ["1", "2"]
        assert status["params"]["smart_swarm"]["expected_hw_ids"] == ["1", "2"]
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize('excluded,unavailable,accepted', [([], False, False), (['2'], False, True), (['2'], True, True)])
async def test_explicit_session_cannot_bypass_complete_cluster_or_partial_review(excluded, unavailable, accepted):
    from src.smart_swarm_contract import SmartSwarmSession, normalize_topology, topology_revision
    layout = normalize_topology([{'hw_id': 1, 'follow': 0}, {'hw_id': 2, 'follow': 1}])
    deps, tracker, coordinator = _submission_deps(
        fleet_config=[{'hw_id': '1', 'pos_id': 1, 'ip': '127.0.0.1'},
                      {'hw_id': '2', 'pos_id': 2, 'ip': '127.0.0.2'}], swarm=layout)
    deps.telemetry_data_all_drones = {'1': {'telemetry_timestamp_ms': int(time.time() * 1000)}}
    if not unavailable:
        deps.telemetry_data_all_drones['2'] = {'telemetry_timestamp_ms': int(time.time() * 1000)}
    command = SubmitCommandRequest(mission_type=2, target_drone_ids=['1'],
        smart_swarm=SmartSwarmSession(revision=topology_revision(layout), assignments=layout,
                                     expected_hw_ids=['1'], excluded_hw_ids=excluded))
    await coordinator.start()
    try:
        if accepted:
            receipt = await submit_tracked_command(deps, command)
            assert (await tracker.get_status(receipt.command_id))['target_drones'] == ['1']
        else:
            with pytest.raises(HTTPException):
                await submit_tracked_command(deps, command)
    finally:
        await coordinator.stop()


async def _wait_for_phase(tracker, command_id, phase, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = await tracker.get_status(command_id)
        if status and status["phase"] == phase:
            return status
        await asyncio.sleep(0.01)
    raise AssertionError(f"command {command_id} did not reach phase {phase}")


@pytest.mark.asyncio
async def test_show_deadline_uses_selected_slots_without_retargeting_aircraft(tmp_path, monkeypatch):
    from command_timeout_policy import estimate_command_tracking_timeout_ms

    for slot, duration in ((1, 125_000), (2, 172_750), (3, 900_000)):
        (tmp_path / f"Drone {slot}.csv").write_text(f"t,x,y,z\n0,0,0,0\n{duration},0,0,0\n")
    monkeypatch.setattr("command_submission.selected_skybrush", lambda _: SimpleNamespace(raw=tmp_path))
    deps, tracker, coordinator = _submission_deps(
        estimate=estimate_command_tracking_timeout_ms,
        fleet_config=[dict(hw_id="91", pos_id=2, ip="127.0.0.1"),
                      dict(hw_id="92", pos_id=1, ip="127.0.0.2"),
                      dict(hw_id="93", pos_id=3, ip="127.0.0.3")],
    )
    await coordinator.start()
    try:
        receipt = await submit_tracked_command(deps, SubmitCommandRequest(
            mission_type=Mission.DRONE_SHOW_FROM_CSV.value, target_drone_ids=["91", "92"],
        ))
        status = await _wait_for_phase(tracker, receipt.command_id, CommandPhase.PENDING_EXECUTION.value)
        assert 292_750 <= status["timeout_at"] - status["created_at"] < 900_000
        assert status["target_drones"] == ["91", "92"]
        dispatched = deps.get_fleet_rpc_service().dispatch_calls[0]["drones"]
        assert [row["hw_id"] for row in dispatched] == ["91", "92"]
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
async def test_submit_returns_tracker_id_before_slow_dispatch_completes():
    async def slow_dispatch(*_args, **_kwargs):
        await asyncio.sleep(0.25)
        return {
            "success": 1,
            "offline": 0,
            "rejected": 0,
            "errors": 0,
            "results": {
                "1": {
                    "success": True,
                    "category": "accepted",
                    "delivery_state": "accepted",
                }
            },
        }

    deps, tracker, coordinator = _submission_deps(dispatch=slow_dispatch)
    await coordinator.start()
    command = SubmitCommandRequest(
        mission_type=Mission.HOLD.value,
        trigger_time=0,
        target_drone_ids=["1"],
        idempotency_key="prompt-return",
    )

    started = time.monotonic()
    response = await submit_tracked_command(deps, command)
    elapsed = time.monotonic() - started

    assert elapsed < 0.1
    assert response.command_id
    assert response.accepted_for_tracking is True
    assert response.replayed is False
    assert response.tracking_url == f"/api/v1/commands/{response.command_id}"
    assert "accepted for tracked preparation" in response.message.lower()
    assert {
        "success",
        "status",
        "submitted_count",
        "tracking_phase",
        "tracking_timeout_ms",
        "results_summary",
    }.isdisjoint(response.model_dump())

    status = await _wait_for_phase(
        tracker,
        response.command_id,
        CommandPhase.PENDING_EXECUTION.value,
    )
    assert status["acks"]["accepted"] == 1
    assert status["timeout_at"] > status["created_at"]
    assert status["observed_at"] >= status["updated_at"]
    await coordinator.stop()


@pytest.mark.asyncio
async def test_explicit_flight_command_supersedes_return_queue_but_owned_dispatch_does_not():
    deps, _, coordinator = _submission_deps()
    deps.sequential_return_service = SimpleNamespace(
        owns_current_task=lambda: False, supersede=AsyncMock(),
    )
    await coordinator.start()
    try:
        await submit_tracked_command(deps, SubmitCommandRequest(
            mission_type=Mission.HOLD.value, target_drone_ids=["1"],
            idempotency_key="sequential-return:operator-cannot-spoof-ownership",
        ))
        deps.sequential_return_service.supersede.assert_awaited_once_with(["1"])
        deps.sequential_return_service.supersede.reset_mock()
        deps.sequential_return_service.owns_current_task = lambda: True
        await submit_tracked_command(deps, SubmitCommandRequest(
            mission_type=Mission.RETURN_RTL.value, target_drone_ids=["1"],
            idempotency_key="owned-return",
        ))
        deps.sequential_return_service.supersede.assert_not_awaited()
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
async def test_cancelled_submission_releases_its_reserved_slot_without_dispatch():
    dispatch = AsyncMock()
    deps, tracker, coordinator = _submission_deps(dispatch=dispatch)
    blocked_before_launch = asyncio.Event()

    async def block_before_launch(_targets):
        blocked_before_launch.set()
        await asyncio.Future()

    deps.sequential_return_service = SimpleNamespace(owns_current_task=lambda: False, supersede=block_before_launch)
    await coordinator.start()
    try:
        task = asyncio.create_task(submit_tracked_command(deps, SubmitCommandRequest(
            mission_type=Mission.HOLD.value, target_drone_ids=['1'], idempotency_key='cancel-before-launch',
        )))
        await asyncio.wait_for(blocked_before_launch.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        reservations = [await coordinator.reserve(recovery=True) for _ in range(2)]
        for reservation in reservations:
            await coordinator.release(reservation)
        tracked = await tracker.lookup_command_by_idempotency_key('cancel-before-launch')
        assert tracked['phase'] == 'terminal'
        assert tracked['submitted_at'] is None
        dispatch.assert_not_awaited()
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
async def test_fleet_ops_update_code_alone_enables_legacy_bridge_and_postcondition_owner():
    deps, tracker, coordinator = _submission_deps()
    await coordinator.start()

    response = await submit_tracked_command(
        deps,
        SubmitCommandRequest(
            mission_type=Mission.UPDATE_CODE.value,
            trigger_time=0,
            update_branch="main",
            target_drone_ids=["1"],
            idempotency_key="fleet-update-bridge",
        ),
        authority=CommandSubmissionAuthority.FLEET_OPS_GIT_SYNC,
    )

    status = await _wait_for_phase(
        tracker,
        response.command_id,
        CommandPhase.PENDING_EXECUTION.value,
    )
    dispatch = deps.get_fleet_rpc_service().dispatch_calls[0]
    assert dispatch["allow_legacy_update_envelope"] is True
    assert status["completion_authority"] == "fleet_git_postcondition"
    await coordinator.stop()


@pytest.mark.asyncio
async def test_idempotent_replay_during_preparation_keeps_same_command_id():
    gate = asyncio.Event()

    async def blocked_dispatch(*_args, **_kwargs):
        await gate.wait()
        return {
            "success": 1,
            "offline": 0,
            "rejected": 0,
            "errors": 0,
            "results": {"1": {"success": True, "category": "accepted"}},
        }

    deps, _tracker, coordinator = _submission_deps(dispatch=blocked_dispatch)
    await coordinator.start()
    command = SubmitCommandRequest(
        mission_type=Mission.HOLD.value,
        trigger_time=0,
        target_drone_ids=["1"],
        idempotency_key="same-request",
    )

    first = await submit_tracked_command(deps, command)
    replay = await submit_tracked_command(deps, command)

    assert replay.command_id == first.command_id
    assert replay.accepted_for_tracking is True
    assert replay.replayed is True
    assert replay.tracking_url == first.tracking_url
    gate.set()
    await coordinator.stop()


@pytest.mark.asyncio
async def test_pre_dispatch_background_failure_terminalizes_with_reason():
    def broken_estimate(*_args, **_kwargs):
        raise RuntimeError("show metadata unreadable")

    deps, tracker, coordinator = _submission_deps(estimate=broken_estimate)
    await coordinator.start()
    response = await submit_tracked_command(
        deps,
        SubmitCommandRequest(
            mission_type=Mission.HOLD.value,
            trigger_time=0,
            target_drone_ids=["1"],
            idempotency_key="broken-estimate",
        ),
    )

    status = await _wait_for_phase(
        tracker,
        response.command_id,
        CommandPhase.TERMINAL.value,
    )
    assert status["status"] == "failed"
    assert "show metadata unreadable" in status["error_summary"]
    assert status["acks"]["received"] == 0
    await coordinator.stop()


@pytest.mark.asyncio
async def test_post_submit_orchestration_failure_is_delivery_unknown_not_definite_failure():
    async def broken_dispatch(*_args, **_kwargs):
        raise RuntimeError("transport adapter crashed after submission boundary")

    deps, tracker, coordinator = _submission_deps(dispatch=broken_dispatch)
    await coordinator.start()
    response = await submit_tracked_command(
        deps,
        SubmitCommandRequest(
            mission_type=Mission.HOLD.value,
            trigger_time=0,
            target_drone_ids=["1"],
            idempotency_key="uncertain-dispatch",
        ),
    )

    status = await _wait_for_phase(
        tracker,
        response.command_id,
        CommandPhase.PENDING_EXECUTION.value,
    )
    detail = status["acks"]["details"]["1"]
    assert detail["delivery_state"] == "delivery_unknown"
    assert status["outcome"] is None
    await coordinator.stop()


@pytest.mark.asyncio
async def test_failed_all_target_launch_barrier_sends_zero_command_posts():
    async def blocked_preparation(*_args, **_kwargs):
        return {
            "all_prepared": False,
            "blocked_ids": ["1"],
            "unavailable_ids": [],
            "preparation_tokens": {},
            "results": {
                "1": {
                    "success": False,
                    "ready": False,
                    "summary": "waiting for PX4 armability",
                    "category": "blocked",
                    "prepare_state": "blocked",
                    "error_code": "E202",
                    "error_detail": "PX4 armability",
                    "details": {
                        "observation": {
                            "schema_version": 1,
                            "ready": False,
                            "blockers": ["PX4 armability"],
                        }
                    },
                }
            },
        }

    deps, tracker, coordinator = _submission_deps(
        preparation=blocked_preparation,
        fleet_config=[dict(hw_id=str(i), pos_id=i, ip="127.0.0.1") for i in (1, 2)],
    )
    await coordinator.start()
    response = await submit_tracked_command(
        deps,
        SubmitCommandRequest(
            mission_type=Mission.TAKE_OFF.value,
            trigger_time=0,
            target_drone_ids=["1", "2"],
            takeoff_mode="coordinated",
            idempotency_key="blocked-barrier",
        ),
    )

    status = await _wait_for_phase(
        tracker,
        response.command_id,
        CommandPhase.TERMINAL.value,
    )
    fleet_rpc = deps.get_fleet_rpc_service()
    assert len(fleet_rpc.preparation_calls) == 1
    assert fleet_rpc.dispatch_calls == []
    assert status["preparations"]["blocked"] == 1
    assert status["acks"]["received"] == 0
    assert "not dispatched" in status["error_summary"].lower()
    await coordinator.stop()


@pytest.mark.asyncio
async def test_strict_sync_zero_trigger_is_finalized_only_after_prepare_barrier():
    deps, tracker, coordinator = _submission_deps()
    deps.Params.GCS_FLEET_DISPATCH_DEADLINE_SEC = 2.0
    deps.Params.trigger_sooner_seconds = 1.0
    deps.Params.COMMAND_SYNC_DISPATCH_GUARD_SEC = 1.0
    await coordinator.start()
    response = await submit_tracked_command(
        deps,
        SubmitCommandRequest(
            mission_type=Mission.HOVER_TEST.value,
            trigger_time=0,
            target_drone_ids=["1"],
            idempotency_key="post-barrier-trigger",
        ),
    )

    status = await _wait_for_phase(
        tracker,
        response.command_id,
        CommandPhase.PENDING_EXECUTION.value,
    )
    fleet_rpc = deps.get_fleet_rpc_service()
    assert fleet_rpc.preparation_calls[0]["command_data"]["trigger_time"] == 0
    dispatch = fleet_rpc.dispatch_calls[0]
    committed_trigger = dispatch["command_data"]["trigger_time"]
    assert committed_trigger > int(time.time())
    assert dispatch["launch_preparation_tokens"] == {
        "1": "prepare-1-" + ("x" * 48)
    }
    assert status["params"]["trigger_time"] == committed_trigger
    await coordinator.stop()


@pytest.mark.asyncio
async def test_generic_swarm_start_rechecks_revision_inside_shared_apply_lock():
    from swarm_configuration_guard import configuration_lock

    saved = [{'hw_id': 1, 'follow': 0}, {'hw_id': 2, 'follow': 1, 'offset_x': 5}]
    deps, tracker, coordinator = _submission_deps(swarm=saved, fleet_config=[
        {'hw_id': '1', 'pos_id': 1, 'ip': '127.0.0.1'},
        {'hw_id': '2', 'pos_id': 2, 'ip': '127.0.0.2'}])
    reviewed = asyncio.Event()
    rpc = deps.get_fleet_rpc_service()
    original_review = rpc.review_swarm_start

    async def review(drones):
        result = await original_review(drones)
        reviewed.set()
        return result

    rpc.review_swarm_start = review
    await coordinator.start()
    task = None
    try:
        async with configuration_lock(deps):
            task = asyncio.create_task(submit_tracked_command(deps, SubmitCommandRequest(
                mission_type=2, target_drone_ids=['1', '2'], idempotency_key='capture-apply-race')))
            await asyncio.wait_for(reviewed.wait(), timeout=1)
            await asyncio.sleep(0)
            assert await tracker.get_active_commands() == []
            # Equivalent to a canonical Apply completing while this Start was
            # still reviewing: it must not register its old implicit snapshot.
            saved[1]['offset_x'] = 9
        with pytest.raises(HTTPException) as error:
            await task
        assert error.value.status_code == 409
        assert 'changed during Start review' in error.value.detail
        assert await tracker.get_active_commands() == []
        assert rpc.dispatch_calls == []
    finally:
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await coordinator.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("mission", [Mission.TAKE_OFF, Mission.LAND, Mission.RETURN_RTL])
async def test_selected_three_of_four_do_not_wait_for_cached_presence_or_unselected_aircraft(mission):
    deps, tracker, coordinator = _submission_deps(
        fleet_config=[dict(hw_id=str(i), pos_id=i, ip="127.0.0.1") for i in (1, 2, 3, 4)],
    )
    # No selected or unselected telemetry is cached on the station. Actual node
    # preparation/dispatch remains authoritative and gets only the reviewed IDs.
    assert deps.telemetry_data_all_drones == {}
    await coordinator.start()
    try:
        response = await submit_tracked_command(deps, SubmitCommandRequest(
            mission_type=mission.value, trigger_time=0, target_drone_ids=["1", "2", "3"],
            idempotency_key=f"selected-three-cached-gap-{mission.value}",
        ))
        status = await _wait_for_phase(tracker, response.command_id, CommandPhase.PENDING_EXECUTION.value)
        rpc = deps.get_fleet_rpc_service()
        assert len(rpc.dispatch_calls) == 1
        assert [row["hw_id"] for row in rpc.dispatch_calls[0]["drones"]] == ["1", "2", "3"]
        assert status["acks"]["accepted"] == 3
        assert len(rpc.preparation_calls) == (1 if mission is Mission.TAKE_OFF else 0)
        if rpc.preparation_calls:
            assert [row["hw_id"] for row in rpc.preparation_calls[0]["drones"]] == ["1", "2", "3"]
    finally:
        await coordinator.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["", "leader-session"])
async def test_manual_move_preserves_observed_control_owner_at_dispatch(owner):
    deps, tracker, coordinator = _submission_deps()
    await coordinator.start()
    try:
        receipt = await submit_tracked_command(deps, SubmitCommandRequest(
            mission_type=Mission.PRECISION_MOVE.value, target_drone_ids=["1"],
            expected_move_owner=owner, precision_move={"frame": "body", "translation_m": {"up": 5}},
        ))
        await _wait_for_phase(tracker, receipt.command_id, CommandPhase.PENDING_EXECUTION.value)
        dispatch = deps.get_fleet_rpc_service().dispatch_calls
        assert len(dispatch) == 1
        assert dispatch[0]["command_data"]["expected_move_owner"] == owner
    finally:
        await coordinator.stop()
