import asyncio
import cmath
import math
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import swarm_return_service as module
from api_routes.swarm_runtime import create_swarm_runtime_router
from fastapi import FastAPI, HTTPException
from pyproj import Geod
from swarm_return_plan import clear_leg, distance_to_leg, pick_order, session_evidence, transfer_paths
from swarm_return_service import SwarmReturnRequest, SwarmReturnService

from src.smart_swarm_contract import topology_revision
from src.swarm_return_guard import horizontal_offset
from src.enums import Mission


def test_return_uses_live_formation_telemetry_when_station_ack_briefly_disappears():
    now = int(time.time() * 1000)
    ids = ["1", "2", "3"]
    members = {"1": {"follow": "0"}, "2": {"follow": "1"}, "3": {"follow": "1"}}
    rows = {
        hw: {
            "smart_swarm_active": True,
            "last_control_command_id": "swarm-1",
            "follow_mode": int(members[hw]["follow"]),
            "global_position_valid": True,
            "global_position_timestamp_ms": now,
            "attitude_timestamp_ms": now,
            "heartbeat_timestamp_ms": now,
        }
        for hw in ids
    }
    command = {
        "command_id": "swarm-1", "target_drones": ids,
        "mission_type": Mission.SMART_SWARM.value, "swarm_runtime": {"nodes": {}},
        "params": {"_swarm_engaged": True, "smart_swarm": {"assignments": [
            {"hw_id": hw, "follow": members[hw]['follow']} for hw in ids
        ]}},
    }
    revision = topology_revision(command['params']['smart_swarm']['assignments'])
    command['params']['smart_swarm']['revision'] = revision
    assert session_evidence([command], ids, revision, members, rows) == {
        hw: "swarm-1" for hw in ids
    }


def test_return_live_fallback_rejects_a_different_current_command():
    now = int(time.time() * 1000)
    members = {"1": {"follow": "0"}}
    rows = {"1": {"smart_swarm_active": True, "last_control_command_id": "new-command",
                   "follow_mode": 0, "global_position_valid": True,
                   "global_position_timestamp_ms": now, "attitude_timestamp_ms": now,
                   "heartbeat_timestamp_ms": now}}
    command = {"command_id": "old-command", "target_drones": ["1"],
               "mission_type": Mission.SMART_SWARM.value, "swarm_runtime": {"nodes": {}}}
    with pytest.raises(ValueError, match="saved formation"):
        session_evidence([command], ["1"], "revision-1", members, rows)


def test_reorders_to_avoid_waiting_aircraft_and_rejects_swap():
    points = {"2": (0, 0), "3": (5, 0)}
    assert pick_order(points, {"2": (10, 0), "3": (5, 5)}, 3, 0.8) == ["3", "2"]
    with pytest.raises(ValueError, match="blocked"):
        pick_order(points, {"2": (5, 0), "3": (0, 0)}, 3, 0.8)


def make_service(tmp_path, monkeypatch, *, transfer=False):
    params = SimpleNamespace(
        SWARM_RETURN_PAD_RADIUS_M=0.8,
        SWARM_RETURN_MIN_HORIZONTAL_CLEARANCE_M=3.0,
        SWARM_RETURN_SPEED_M_S=1.0,
        SWARM_RETURN_MAX_DURATION_SEC=600,
        ACTION_MAVSDK_SERVER_START_TIMEOUT_SEC=10,
        LAND_ACTION_ASSUMED_DESCENT_RATE_MPS=1.5,
        SMART_SWARM_SOURCE_MAX_AGE_SEC=1.5,
        SMART_SWARM_HARD_STALE_TIMEOUT_SEC=5.0,
        SMART_SWARM_MAX_ACCELERATION_M_S2=1.0,
        SMART_SWARM_MAX_JERK_M_S3=2.0,
        SMART_SWARM_POSITION_DEADBAND_M=0.12,
        PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M=0.15,
        PRECISION_MOVE_MAX_ACCELERATION_MPS2=2.0,
        PRECISION_MOVE_MAX_JERK_MPS3=4.0,
        PRECISION_MOVE_POSITION_GAIN=0.5,
        PRECISION_MOVE_SETTLE_SPEED_MPS=0.1,
        PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC=0.001,
        PRECISION_MOVE_MAX_TRANSLATION_M=100.0,
        PRECISION_MOVE_MAX_TIMEOUT_SEC=180.0,
        PRECISION_MOVE_DEFAULT_TIMEOUT_SEC=30.0,
        PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M=0.3,
        PRECISION_MOVE_MAX_SPEED_MPS=5.0,
        SMART_SWARM_MAX_HORIZONTAL_SPEED_M_S=5.0,
        GCS_COMMAND_STATE_DIR=str(tmp_path),
    )
    assignments = [
        dict(hw_id="1", follow="0"),
        dict(hw_id="2", follow="1", offset_y=5, frame="body"),
        dict(hw_id="3", follow="1", offset_y=-5, frame="body"),
    ]
    ids = ["1", "2", "3"]
    rows = {}
    reports = {}
    calls, statuses = [], {}
    earth = Geod(ellps="WGS84")
    for hw, east in zip(ids, [0, 5, -5]):
        ref = dict(
            hw_id=int(hw),
            latitude=47.0,
            longitude=8.0 + (east + (2 if transfer and hw == "2" else 0)) / 76056,
            altitude_msl_m=480.0,
            flight_id="flight" + hw,
            boot_epoch="boot",
            system_id=int(hw),
            component_id=1,
            datum="MSL",
            source="GLOBAL_POSITION_INT",
            observed_at_ms=101,
            airborne_at_ms=102,
        )
        rows[hw] = dict(
            hw_id=int(hw),
            is_armed=True,
            system_status=4,
            landed_state=2,
            smart_swarm_active=True,
            flight_mode="HOLD" if hw == "1" else "OFFBOARD",
            last_control_command_id="session",
            position_lat=47.0 + 4 / 111170,
            position_long=8.0 + east / 76056,
            position_alt=485.0,
            velocity_north=0,
            velocity_east=0,
            velocity_down=0,
            yaw=0,
            follow_mode=0 if hw == "1" else 1,
            global_position_valid=True,
            launch_reference=ref,
        )
        reports[hw] = dict(
            phase="active" if hw == "1" else "tracking",
            role="leader" if hw == "1" else "follower",
            follow=str(rows[hw]["follow_mode"]),
            revision=topology_revision(assignments),
        )

    def freshen():
        now = int(time.time() * 1000)
        for hw, row in rows.items():
            if row.get("telemetry_available") is False:
                continue
            row.update(
                global_position_timestamp_ms=now,
                heartbeat_timestamp_ms=now,
                landed_state_timestamp_ms=now,
                attitude_timestamp_ms=now,
            )
            if hw in reports:
                reports[hw]["received_at_ms"] = now

    freshen()
    active = [
        dict(
            command_id="session",
            mission_type=2,
            target_drones=ids,
            params=dict(
                smart_swarm=dict(assignments=assignments, revision=topology_revision(assignments)),
                _swarm_runtime=reports,
            ),
            swarm_runtime=dict(nodes=reports),
        )
    ]
    tracker = SimpleNamespace(
        get_control_relevant_commands=AsyncMock(return_value=active),
        get_recovery_progress=AsyncMock(side_effect=lambda cid, **kw: (statuses.get(cid), {})),
        get_return_results=AsyncMock(side_effect=lambda entries: {e["hw_id"]: "landed" for e in entries}),
    )
    deps = SimpleNamespace(
        Params=params,
        telemetry_lock=threading.Lock(),
        telemetry_data_all_drones=rows,
        load_config=lambda: [dict(hw_id=hw) for hw in ids],
        load_swarm=lambda: assignments,
        get_command_tracker=lambda: tracker,
    )

    async def dispatch(_, command):
        calls.append(command)
        cid = f"c{len(calls)}"
        targets = command.target_drone_ids
        for hw in targets:
            state = rows[hw]
            assert (
                command.swarm_return_guards[hw].expected_control_command_id
                == state["last_control_command_id"]
            )
            state.update(last_control_command_id=cid, flight_mode="HOLD")
            if command.mission_type == 112:
                assert command.precision_move.frame.value == "launch"
                ref = state["launch_reference"]
                guard = command.swarm_return_guards[hw]
                lon, lat, _ = earth.fwd(
                    ref["longitude"],
                    ref["latitude"],
                    math.degrees(math.atan2(guard.launch_east_m, guard.launch_north_m)),
                    math.hypot(guard.launch_east_m, guard.launch_north_m),
                )
                state.update(position_lat=lat, position_long=lon)
            elif command.mission_type == 102:
                state["smart_swarm_active"] = False
            elif command.mission_type == 101:
                state.update(flight_mode="LAND", is_armed=False, landed_state=1, launch_reference=None)
        freshen()
        now = int(time.time() * 1000)
        statuses[cid] = dict(
            command_id=cid,
            submitted_at=now,
            status="completed",
            phase="terminal",
            completed_at=now,
            timeout_at=now + 10000,
            executions=dict(details={hw: dict(success=True) for hw in targets}),
        )
        return SimpleNamespace(command_id=cid)

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    monkeypatch.setattr(module, "POLL_SEC", 0.005)
    service = deps.swarm_return_service = SwarmReturnService(deps)
    return service, calls, rows, ids, freshen


async def request(service, ids):
    preview = await service.preview(ids)
    return SwarmReturnRequest(target_drone_ids=ids, plan_id=preview["plan_id"], idempotency_key="attempt")


@pytest.mark.asyncio
async def test_return_preserves_active_pair_in_larger_saved_cluster(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    selected = ['1', '3']
    command = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    command['target_drones'] = selected
    rows['2'].update(is_armed=False, landed_state=1, smart_swarm_active=False)
    preview = await service.preview(selected)
    assert preview['target_drone_ids'] == selected
    assert preview['leader_hw_id'] == '1'
    assert {pad['hw_id'] for pad in preview['pads']} == set(selected)
    assert calls == []


@pytest.mark.asyncio
async def test_partial_return_reports_omitted_follower_without_retargeting(tmp_path, monkeypatch):
    service, calls, *_ = make_service(tmp_path, monkeypatch)
    preview = await service.preview(['1', '3'])
    assert preview["omitted_follower_ids"] == ["2"]
    assert preview["target_drone_ids"] == ["1", "3"]
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("transfer", [False, True])
async def test_exact_pads_and_receipts(tmp_path, monkeypatch, transfer):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch, transfer=transfer)
    req = await request(service, ids)
    job = await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.get(job["return_id"])
    assert final["state"] == "completed", final
    assert final["landed_hw_ids"] == ids
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == (
        [(102, ids), (112, ids)] + ([(112, ["2"])] if transfer else []) + [(101, ids)]
    )
    assert (await service.start(req))["return_id"] == job["return_id"]
    restored = SwarmReturnService(service.deps)
    assert restored.lookup("attempt")["state"] == "completed" and restored.task is None


def unused_slot():
    return dict(
        telemetry_available=False,
        update_time=None,
        timestamp=int(time.time() * 1000),
        global_position_timestamp_ms=0,
        heartbeat_timestamp_ms=0,
        global_position_valid=None,
        is_armed=False,
        position_lat=0.0,
        position_long=0.0,
    )


@pytest.fixture
async def pair_with_unused_slots(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    ids.remove("3")
    assignments = service.deps.load_swarm()
    assignments[2].update(follow="0")
    active = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    for report in active["swarm_runtime"]["nodes"].values():
        report["revision"] = topology_revision(assignments)
        report["applied_revision"] = topology_revision(assignments)
    roster = [*ids, "3", "4", "5"]
    service.deps.load_config = lambda: [dict(hw_id=hw) for hw in roster]
    rows.update({hw: unused_slot() for hw in roster[2:]})

    async def publish_observations():
        while True:
            freshen()
            await asyncio.sleep(0.002)

    publisher = asyncio.create_task(publish_observations())
    try:
        yield service, calls, rows, ids
    finally:
        publisher.cancel()
        await asyncio.gather(publisher, return_exceptions=True)


def parked_aircraft(rows, *, near=False, moving=False):
    return {
        **rows["1"],
        "telemetry_available": True,
        "is_armed": False,
        "landed_state": 1,
        "position_lat": rows["1"]["position_lat"] + (0 if near else 0.001),
        "velocity_east": 1 if moving else 0,
    }


@pytest.mark.asyncio
async def test_unused_roster_slots_do_not_block_return(pair_with_unused_slots):
    service, calls, _, ids = pair_with_unused_slots
    req = await request(service, ids)
    job = await service.start(req)
    await asyncio.wait_for(service.task, 1)
    final = service.get(job["return_id"])
    assert final["state"] == "completed", final
    assert final["landed_hw_ids"] == ["1", "2"]
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(102, ids), (112, ids), (101, ids)]


@pytest.mark.asyncio
@pytest.mark.parametrize("moving", [False, True])
async def test_fresh_outside_obstacles_still_require_spacing(pair_with_unused_slots, moving):
    service, calls, rows, ids = pair_with_unused_slots
    rows["3"] = parked_aircraft(rows, near=True, moving=moving)
    with pytest.raises(HTTPException, match="insufficient horizontal separation"):
        await service.preview(ids)
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_speed", [False, True])
async def test_outside_velocity_is_not_a_return_prerequisite(pair_with_unused_slots, missing_speed):
    service, calls, rows, ids = pair_with_unused_slots
    rows["3"] = parked_aircraft(rows, moving=True)
    if missing_speed:
        del rows["3"]["velocity_east"]
    plan = await service._plan(ids)
    assert "3" in plan["outside"]
    assert plan["target_drone_ids"] == ids
    assert not calls


def test_only_selected_rows_require_freshness_after_the_obstacle_snapshot():
    from swarm_return_plan import observation_gaps, return_observations
    params = SimpleNamespace(SMART_SWARM_SOURCE_MAX_AGE_SEC=1.5, SMART_SWARM_HARD_STALE_TIMEOUT_SEC=5)
    row = dict(global_position_timestamp_ms=time.time()*1000, global_position_valid=True,
               position_lat=47, position_long=8)
    rows = return_observations(SimpleNamespace(Params=params), ["1"], rows={
        "1": row, "2": dict(row, position_lat=None), "3": dict(row),
    })
    assert set(rows) == {"1", "3"}
    rows["3"]["global_position_timestamp_ms"] = 1
    assert not observation_gaps(rows, params, required=["1"])
    with pytest.raises(ValueError, match="H3 · flight data stale"):
        observation_gaps(rows, params, required=["1", "3"])


@pytest.mark.asyncio
async def test_selected_pair_ignores_stale_h3_and_absent_h4_after_restart(pair_with_unused_slots):
    service, calls, rows, ids = pair_with_unused_slots
    rows["3"].update(is_armed=True, global_position_valid=True, global_position_timestamp_ms=1)
    del rows["4"]
    commands = service.deps.get_command_tracker().get_control_relevant_commands.return_value
    commands.append(dict(command_id="old", mission_type=2, phase="terminal", target_drones=["3","4"]))
    req = await asyncio.wait_for(request(service, ids), 0.3)
    job = await service.start(req)
    await asyncio.wait_for(service.task, 1)
    assert service.get(job["return_id"])["state"] == "completed"
    assert job["omitted_follower_ids"] == ["3", "4"]
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(102, ids), (112, ids), (101, ids)]


@pytest.mark.asyncio
async def test_pending_omitted_follower_is_advisory_without_a_sample(pair_with_unused_slots):
    service, calls, _, ids = pair_with_unused_slots
    active = service.deps.get_command_tracker().get_control_relevant_commands.return_value
    assignments = [
        {**member, "follow": "1"} if member["hw_id"] == "3" else member
        for member in service.deps.load_swarm()
    ]
    active.append(dict(
        command_id="pending-follower",
        mission_type=2,
        target_drones=["3"],
        params=dict(smart_swarm=dict(assignments=assignments)),
    ))
    preview = await asyncio.wait_for(service.preview(ids), 0.3)
    assert preview["omitted_follower_ids"] == ["3"]
    assert preview["target_drone_ids"] == ids
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", [False, True])
async def test_unavailable_outside_aircraft_does_not_delay_start(pair_with_unused_slots, missing):
    service, calls, rows, ids = pair_with_unused_slots
    rows["3"] = parked_aircraft(rows)
    req = await request(service, ids)
    if missing:
        del rows["3"]
    else:
        rows["3"] = unused_slot()
    job = await asyncio.wait_for(service.start(req), 0.3)
    await asyncio.wait_for(service.task, 1)
    assert service.get(job["return_id"])["state"] == "completed"
    assert all(c.target_drone_ids == ids for c in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["placeholder", "missing", "new_observation", "new_takeoff", "movement"])
async def test_execution_rechecks_outside_aircraft(pair_with_unused_slots, monkeypatch, change):
    service, calls, rows, ids = pair_with_unused_slots
    if change in {"placeholder", "missing", "movement"}:
        rows["3"] = parked_aircraft(rows)
    req = await request(service, ids)
    original = module.submit_tracked_command
    monkeypatch.setattr(service, "_fallback", AsyncMock())
    service.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC = 0.25

    async def dispatch(deps, command):
        result = await original(deps, command)
        if command.mission_type == 102:
            if change == "placeholder":
                rows["3"] = unused_slot()
            elif change == "missing":
                del rows["3"]
            elif change == "new_observation":
                rows["3"] = parked_aircraft(rows)
            elif change == "new_takeoff":
                active = deps.get_command_tracker().get_control_relevant_commands.return_value
                active.append(dict(command_id="outside-takeoff", mission_type=10, target_drones=["3"]))
            else:
                rows["3"] = parked_aircraft(rows, near=True)
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    job = await service.start(req)
    await asyncio.wait_for(service.task, 1)
    final = service.get(job["return_id"])
    if change != "movement":
        assert final["state"] == "completed"
        assert all(c.target_drone_ids == ids for c in calls)
        return
    assert final["state"] == "stopped"
    assert "insufficient horizontal separation" in final["message"]
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(102, ids)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        dict(launch_reference=None),
        dict(flight_mode="RETURN"),
        dict(global_position_timestamp_ms=0),
        dict(velocity_east=float("nan")),
        dict(smart_swarm_active=False),
        dict(position_alt=480.0),
        dict(attitude_timestamp_ms=0),
        dict(landed_state=None),
    ],
)
async def test_no_motion_for_invalid_evidence(tmp_path, monkeypatch, change):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    req = await request(service, ids)
    rows["1" if "attitude_timestamp_ms" in change else "2"].update(change)
    with pytest.raises(HTTPException) as exc:
        await service.start(req)
    assert exc.value.status_code == 409 and calls == []


@pytest.mark.asyncio
async def test_review_is_frozen_and_http_recovery(tmp_path, monkeypatch):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    app = FastAPI()
    app.include_router(create_swarm_runtime_router(service.deps))
    base = "/api/v1/swarm/runtime/swarm-return"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(base)).json() is None
        assert (await client.get(base + "?idempotency_key=unknown")).status_code == 404
        preview = await client.post(base + "/preview", json={"target_drone_ids": ids[:2]})
        assert preview.status_code == 200
        assert preview.json()["target_drone_ids"] == ids[:2]
        assert preview.json()["omitted_follower_ids"] == ["3"]
        req = await request(service, ids)
        rows["2"]["launch_reference"]["flight_id"] = "new"
        assert (await client.post(base, json=req.model_dump())).status_code == 409
        assert not calls


def scout(service, distance=3.0):
    deps = service.deps
    rows = deps.telemetry_data_all_drones
    assignments = deps.load_swarm()
    assignments.clear()
    active = deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    reports = active["swarm_runtime"]["nodes"]
    rows["4"] = dict(
        rows["1"],
        hw_id=4,
        launch_reference=dict(rows["1"]["launch_reference"], hw_id=4, flight_id="flight4", system_id=4),
    )
    ids = list(rows)
    active["target_drones"] = ids
    deps.load_config = lambda: [dict(hw_id=hw) for hw in ids]
    for hw, (x, y) in {"4": (0, 0), "1": (-5, 0), "2": (-10, -5), "3": (-10, 5)}.items():
        follow = "0" if hw == "4" else "4"
        assignments.append(dict(hw_id=hw, follow=follow, offset_x=x, offset_y=y, frame="body"))
        rows[hw].update(
            follow_mode=int(follow),
            flight_mode="HOLD" if hw == "4" else "OFFBOARD",
            position_lat=47.0 + (x + distance) / 111170,
            position_long=8.0 + y / 76056,
        )
        rows[hw]["launch_reference"].update(latitude=47.0 + x / 111170, longitude=8.0 + y / 76056)
        reports[hw] = dict(
            follow=follow,
            role="leader" if hw == "4" else "follower",
            phase="active" if hw == "4" else "tracking",
            received_at_ms=int(time.time() * 1000),
        )
    revision = topology_revision(assignments)
    active["params"]["smart_swarm"]["revision"] = revision
    for report in reports.values():
        report.update(revision=revision)
    return ids


@pytest.mark.asyncio
async def test_inline_four_scout_measured_barrier_before_each_leg(tmp_path, monkeypatch):
    service, calls, rows, _, freshen = make_service(tmp_path, monkeypatch)
    ids = scout(service)
    req = await request(service, ids)
    original = module.submit_tracked_command
    legs = []

    async def dispatch(deps, command):
        if command.mission_type == 112:
            assert command.target_drone_ids == ids
            assert not any(row["smart_swarm_active"] for row in rows.values())
            legs.append(command.swarm_return_guards["4"].launch_north_m)
        return await original(deps, command)

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    job = await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.get(job["return_id"])
    assert final["state"] == "completed", final
    assert 1 < len(legs) <= 5 and legs[-1] == pytest.approx(0.0)
    assert all(0 < previous - following < 2 for previous, following in zip([3] + legs, legs))
    assert final["transfer_order"] == []


@pytest.mark.asyncio
async def test_inline_long_return_declined_before_motion(tmp_path, monkeypatch):
    service, calls, _, _, _ = make_service(tmp_path, monkeypatch)
    with pytest.raises(HTTPException, match="corridor|budget|motion limit"):
        await request(service, scout(service, distance=110.0))
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event", ["pilot", "replacement", "stale", "missing_receipt", "rejected", "partial_land"]
)
async def test_no_later_steps_or_fabricated_completion(tmp_path, monkeypatch, event):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    # Isolate normal return failures from the conditional RTL path tested below.
    monkeypatch.setattr(service, "_fallback", AsyncMock())
    req = await request(service, ids)
    original = module.submit_tracked_command
    tracker = service.deps.get_command_tracker()

    async def dispatch(deps, command):
        result = await original(deps, command)
        if event == "pilot":
            rows["2"]["flight_mode"] = "RETURN"
        if event == "replacement":
            rows["3"]["last_control_command_id"] = "replacement"
        if event == "stale":
            rows["2"]["launch_reference"] = None
        if event == "missing_receipt":
            raise TimeoutError("Lost return receipt")
        if event == "rejected":
            tracker.get_recovery_progress.return_value = ({}, {})
            tracker.get_recovery_progress.side_effect = None
        if event == "partial_land":
            tracker.get_return_results.side_effect = lambda entries: {"1": "landed"}
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.latest()
    assert final["state"] == "stopped"
    assert len(calls) == (3 if event == "partial_land" else 1)
    if event == "partial_land":
        assert final["landed_hw_ids"] == ["1"]

    if event in ("pilot", "replacement"):
        assert "takeover" in final["aircraft_states"].values()
    if event == "missing_receipt":
        assert final["commands"][-1]["command_id"] is None
        await service.start(req)
        assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["restart", "cancel", "override"])
async def test_cancel_remaining_never_resumes_or_retargets(tmp_path, monkeypatch, event):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    req = await request(service, ids)
    held = asyncio.Event()

    async def dispatch(_, command):
        calls.append(command)
        held.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    job = await service.start(req)
    while not held.is_set():
        freshen()
        await asyncio.sleep(0.002)
    await service.supersede(["9"])
    assert service.latest()["state"] == "returning"
    if event == "override":
        await service.supersede(["2"])
    elif event == "cancel":
        await service.cancel(job["return_id"])
    await service.close()
    restored = SwarmReturnService(service.deps)
    assert restored.latest()["state"] == ("interrupted" if event == "restart" else "cancelled")
    await restored.start(req)
    assert restored.task is None and len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["pilot", "replacement", "stale", "land", "failsafe"])
async def test_fallback_once_for_owned_aircraft_only(tmp_path, monkeypatch, event):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    for row in rows.values():
        row["system_status"] = 4
    req = await request(service, ids)
    original = module.submit_tracked_command
    tracker = service.deps.get_command_tracker()
    tracker.get_return_results.side_effect = lambda entries: {e["hw_id"]: "in_progress" for e in entries}

    async def dispatch(deps, command):
        result = await original(deps, command)
        if command.mission_type == 102:
            if event == "pilot":
                rows["2"]["flight_mode"] = "POSITION"
            if event == "replacement":
                rows["2"]["last_control_command_id"] = "replacement"
            if event == "stale":
                rows["2"]["launch_reference"] = None
            if event == "land":
                rows["2"]["flight_mode"] = "LAND"
            if event == "failsafe":
                rows["2"].update(system_status=5, flight_mode="RETURN")
        elif command.mission_type == 104:
            for hw in command.target_drone_ids:
                rows[hw]["flight_mode"] = "RETURN"
            freshen()
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.latest()
    assert final["state"] == "stopped"
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(102, ids), (104, ["1", "3"])]
    assert final["fallback_results"] == {"1": "confirmed", "2": "skipped", "3": "confirmed"}
    await service.start(req)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_moving_review_stops_before_transit_and_uses_actual_stopped_position(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    for row in rows.values():
        row.update(velocity_north=1.0)
    req = await request(service, ids)
    for row in rows.values():
        row["position_lat"] += 2 / 111170
    original = module.submit_tracked_command

    async def dispatch(deps, command):
        if not calls:
            assert command.mission_type == 102 and all(
                g.initial_hold for g in command.swarm_return_guards.values()
            )
            for row in rows.values():
                row.update(velocity_north=0.0, position_lat=row["position_lat"] + 0.5 / 111170)
        return await original(deps, command)

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.latest()
    assert final["state"] == "completed", final
    assert [c.mission_type for c in calls] == [102, 112, 101]


@pytest.mark.asyncio
async def test_inline_20m_admission_uses_estimated_travel_and_settle_budget(tmp_path, monkeypatch):
    service, calls, _, _, _ = make_service(tmp_path, monkeypatch)
    preview = await service.preview(scout(service, distance=20.0))
    assert 5 < preview["leg_count"] <= 20
    assert calls == []


@pytest.mark.asyncio
async def test_ground_report_away_from_pad_does_not_confirm_return(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    req = await request(service, ids)
    original = module.submit_tracked_command

    async def dispatch(deps, command):
        result = await original(deps, command)
        if command.mission_type == 101:
            rows["2"]["position_lat"] += 5 / 111170
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.latest()
    assert final["state"] == "stopped" and "H2" in final["message"]
    assert final["landed_hw_ids"] == ids
    assert [c.mission_type for c in calls] == [102, 112, 101]


@pytest.mark.asyncio
async def test_fallback_offboard_requires_this_aircraft_execution_start(tmp_path, monkeypatch):
    from command_tracker import CommandTracker

    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    plan = await service._plan(ids)
    tracker = CommandTracker()
    cid = await tracker.create_command(mission_type=112, target_drones=ids)
    await tracker.mark_submitted(cid)
    for hw in ids:
        await tracker.record_ack(cid, hw, category="accepted")
        rows[hw].update(last_control_command_id=cid, flight_mode="OFFBOARD", smart_swarm_active=False)
    capabilities = await tracker.get_callback_capabilities(cid)
    await tracker.record_execution_start(cid, "2", callback_capability=capabilities["2"])
    progress, _ = await tracker.get_recovery_progress(cid)
    stub = service.deps.get_command_tracker()
    previous = stub.get_recovery_progress.side_effect
    stub.get_recovery_progress.side_effect = lambda key, **kw: (
        (progress, {}) if key == cid else previous(key, **kw)
    )
    job = dict(
        return_id="attempt",
        pads=plan["pads"],
        aircraft_states=dict.fromkeys(ids, "returning"),
        fallback_results={},
        landed_hw_ids=[],
        commands=[dict(command_id=cid, idempotency_key="move", mission_type=112, target_drone_ids=ids)],
    )
    freshen()
    await service._fallback(job, plan, "Abort")
    assert [c.target_drone_ids for c in calls] == [["2"]]
    assert set(progress["execution_starts"]) == {"2"}


@pytest.mark.asyncio
async def test_observe_retains_late_land_and_fallback_receipts(tmp_path, monkeypatch):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    tracker = service.deps.get_command_tracker()
    tracker.get_recovery_progress.side_effect = lambda key, **kw: (
        {"command_id": key or kw["idempotency_key"]},
        {},
    )
    tracker.get_return_results.side_effect = lambda entries: {
        e["hw_id"]: "landed"
        for e in entries
        if (e["command_id"], e["hw_id"]) in {("land", "1"), ("rtl", "2")}
    }
    job = dict(
        state="stopped",
        target_drone_ids=ids,
        aircraft_states={"1": "landing", "2": "rtl_confirmed", "3": "landed"},
        fallback_results={"2": "confirmed"},
        landed_hw_ids=["3"],
        commands=[
            dict(command_id=None, idempotency_key="land", mission_type=101, target_drone_ids=ids),
            dict(command_id="rtl", idempotency_key="rtl", mission_type=104, target_drone_ids=["2"]),
        ],
    )
    for _ in range(2):
        observed = await service.observe(job)
        assert sorted(observed["landed_hw_ids"]) == ids
        assert set(observed["aircraft_states"].values()) == {"landed"}
        assert observed["state"] == "stopped"
    assert not calls


@pytest.mark.asyncio
async def test_transfer_decision_uses_measured_arrival(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    rows["2"]["launch_reference"]["longitude"] += 0.7 / 76056
    req = await request(service, ids)
    assert service.reviews[req.plan_id][1]["transfer_order"] == []
    original = module.submit_tracked_command

    async def dispatch(deps, command):
        result = await original(deps, command)
        if command.mission_type == 112 and command.target_drone_ids == ids:
            rows["2"]["position_long"] -= 0.2 / 76056
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    service.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC = 0.25
    await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.latest()
    assert final["state"] == "completed" and final["transfer_order"] == ["2"]
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [
        (102, ids),
        (112, ids),
        (112, ["2"]),
        (101, ids),
    ]


def rotated_pair(service):
    """Body offsets and WGS84 positions captured in the rejected P4 approach."""
    deps = service.deps
    rows = deps.telemetry_data_all_drones
    del rows["3"]
    ids = list(rows)
    assignments = deps.load_swarm()
    assignments[:] = [
        {"hw_id": "1", "follow": "0"},
        {"hw_id": "2", "follow": "1", "offset_x": -5, "frame": "body"},
    ]
    active = deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    active["target_drones"] = ids
    for hw, lat, lon, pad_lat, pad_lon in [
        ("1", 37.427599, -122.1696671, 37.4275997, -122.1696999),
        ("2", 37.4276189, -122.1697166, 37.4275553, -122.1696996),
    ]:
        rows[hw].update(position_lat=lat, position_long=lon, yaw=116.52286331587744)
        rows[hw]["launch_reference"].update(latitude=pad_lat, longitude=pad_lon)
        active["swarm_runtime"]["nodes"][hw]["revision"] = topology_revision(assignments)
        active["swarm_runtime"]["nodes"][hw]["applied_revision"] = topology_revision(assignments)
    return ids


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["success", "drift", "pilot", "premature"])
async def test_rotated_pair_rechecks_each_segment(tmp_path, monkeypatch, event):
    service, calls, rows, _, freshen = make_service(tmp_path, monkeypatch)
    ids = rotated_pair(service)
    req = await request(service, ids)
    original = module.submit_tracked_command
    legs = []

    def point(hw):
        return horizontal_offset(
            rows[hw]["position_lat"], rows[hw]["position_long"], 37.4275997, -122.1696999
        )

    async def dispatch(deps, command):
        start = point("2")
        result = await original(deps, command)
        if command.mission_type == 112 and command.target_drone_ids == ["2"]:
            legs.append((start, point("2")))
            if event == "drift":
                rows["1"]["position_long"] -= 1.0 / 88500
            if event == "pilot":
                rows["2"]["flight_mode"] = "POSITION"
            if event == "premature":
                rows["2"]["velocity_east"] = 1.0
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    monkeypatch.setattr(service, "_fallback", AsyncMock())
    service.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC = 0.25
    await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.latest()
    if event == "success":
        assert final["state"] == "completed", final
        assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(102, ids)] + [(112, ids)] * 3 + [
            (112, ["2"])
        ] * 3 + [(101, ids)]
        assert final["transfer_order"] == ["2"]
        assert min(distance_to_leg((0, 0), a, b) for a, b in legs) == pytest.approx(4.657, abs=0.01)
        assert legs[-1][1] == pytest.approx((-4.928, 0.027), abs=0.01)
    else:
        assert final["state"] == "stopped"
        assert len(legs) == 1 and not any(c.mission_type == 101 for c in calls)
        service._fallback.assert_awaited_once()


@pytest.mark.asyncio
async def test_rotated_pair_budget_rejected_before_motion(tmp_path, monkeypatch):
    service, calls, _, _, _ = make_service(tmp_path, monkeypatch)
    service.params.SWARM_RETURN_MAX_DURATION_SEC = 12
    with pytest.raises(HTTPException, match="budget|motion limit"):
        await service.preview(rotated_pair(service))
    assert not calls


def test_transfer_paths_preserve_clearance_and_reject_swaps(tmp_path, monkeypatch):
    service, _, _, _, _ = make_service(tmp_path, monkeypatch)
    params = service.params
    pads = {"1": (0, 0), "2": (-5, 0)}
    points = {"1": (0, 0), "2": (5, 0)}

    def route(pts):
        paths, _ = transfer_paths(pts, pads, params, 180.0)
        return paths["2"]

    first = route(points)
    assert first == route(points)
    assert len(first) == 4 and first[-1] == pads["2"]
    # One side occupied forces the other direction. Both sides block the maneuver.
    obstacle = (0.0, 5.0 if first[0][1] > 0 else -5.0)
    opposite = route({**points, "8": obstacle})
    assert opposite[0][1] * first[0][1] < 0
    assert all(distance_to_leg(obstacle, a, b) >= 4.6 for a, b in zip([points["2"]] + opposite, opposite))
    with pytest.raises(ValueError, match="blocked"):
        route({**points, "8": obstacle, "9": (0.0, -obstacle[1])})
    with pytest.raises(ValueError, match="blocked"):
        transfer_paths({**points, "3": (-5, 0)}, {**pads, "3": (5, 0)}, params, 180.0)
    assert route({"1": (0, 0), "2": (-5, -1)}) == [pads["2"]]
    assert transfer_paths(pads, pads, params, 180.0)[0] == {}


@pytest.mark.parametrize("angle", [116.52, -116.52])
@pytest.mark.parametrize("offsets", [[0, -5 - 5j, -5 + 5j], [0, -5, -10 - 5j, -10 + 5j]])
def test_body_rotation_checks_each_occupied_hold(tmp_path, monkeypatch, angle, offsets):
    service, _, _, _, _ = make_service(tmp_path, monkeypatch)

    def xy(z):
        return z.real, z.imag

    pads = {str(i): xy(z) for i, z in enumerate(offsets)}
    points = {str(i): xy(z * cmath.exp(1j * math.radians(angle))) for i, z in enumerate(offsets)}
    paths, remaining = transfer_paths(points, pads, service.params, 180.0)
    assert 0 < remaining < 180
    for hw, targets in paths.items():
        for target in targets:
            assert clear_leg(hw, points, target, 4.6)
            assert math.hypot(*target) <= math.hypot(*pads[hw]) + 1e-8
            points[hw] = target
    assert points == pads


@pytest.mark.asyncio
async def test_duration_is_reviewed_independently_of_move_and_token_watchdogs(tmp_path, monkeypatch):
    service, calls, _, _, _ = make_service(tmp_path, monkeypatch)
    service.params.PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC = 1.0
    ids = scout(service, distance=20.0)
    before = time.monotonic()
    preview = await service.preview(ids)
    assert preview["max_duration_sec"] == 600
    assert 180 <= service.reviews[preview["plan_id"]][0] - before < 181
    # 20 short moves fit the operation, not a single action lifecycle.
    service.params.SWARM_RETURN_MAX_DURATION_SEC = 180
    with pytest.raises(HTTPException, match="budget"):
        await service.preview(ids)
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("moving", [False, True])
async def test_reserve_hold_and_altitude_aware_landing_even_before_stop(tmp_path, monkeypatch, moving):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    service.params.SWARM_RETURN_MAX_DURATION_SEC = 210
    if moving:
        rows["1"]["velocity_north"] = 1.0
    assert (await service.preview(ids))["max_duration_sec"] == 210
    for row in rows.values():
        row["position_alt"] += 90
    with pytest.raises(HTTPException, match="budget"):
        await service.preview(ids)
    assert not calls


@pytest.mark.asyncio
async def test_slow_phase_cannot_start_another_move_on_landing_reserve(tmp_path, monkeypatch):
    service, calls, _, _, freshen = make_service(tmp_path, monkeypatch)
    ids = scout(service)
    req = await request(service, ids)
    elapsed = 0.0
    remaining = service._remaining
    monkeypatch.setattr(service, "_remaining", lambda plan: remaining(plan) - elapsed)
    original = module.submit_tracked_command

    async def dispatch(deps, command):
        nonlocal elapsed
        result = await original(deps, command)
        if command.mission_type == 112:
            elapsed = 482.0
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.latest()
    assert final["state"] == "stopped" and "budget" in final["message"]
    assert [c.mission_type for c in calls] == [102, 112, 104]
    assert 30 < calls[1].precision_move.timeout_sec < 32


@pytest.mark.asyncio
async def test_twenty_metre_rotated_scout_counts_all_legs_and_landing(tmp_path, monkeypatch):
    service, calls, rows, _, _ = make_service(tmp_path, monkeypatch)
    ids = scout(service, distance=20.0)
    service.params.PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC = 1.0
    yaw = 116.52
    projection = Geod(ellps="WGS84")
    for member in service.deps.load_swarm():
        x, y = 20 + member["offset_x"], member["offset_y"]
        lon, lat, _ = projection.fwd(8.0, 47.0, yaw + math.degrees(math.atan2(y, x)), math.hypot(x, y))
        rows[member["hw_id"]].update(position_lat=lat, position_long=lon, yaw=yaw)
    preview = await service.preview(ids)
    assert preview["leg_count"] == 20
    assert set(preview["transfer_order"]) == {"1", "2", "3"}
    # Travel, SDK launch, both dwells, Hold and descent together exceed 580s.
    service.params.SWARM_RETURN_MAX_DURATION_SEC = 580
    with pytest.raises(HTTPException, match="budget"):
        await service.preview(ids)
    assert not calls


@pytest.mark.asyncio
async def test_measured_approach_reserves_entire_transfer_before_its_first_leg(tmp_path, monkeypatch):
    service, calls, _, _, freshen = make_service(tmp_path, monkeypatch)
    ids = rotated_pair(service)
    req = await request(service, ids)
    original_remaining = service._remaining

    def remaining(plan):
        # The three planned chords no longer fit, although the first one does.
        if plan.get("leg_start", {}).get("1") == (0.0, 0.0):
            return 140.0
        return original_remaining(plan)

    monkeypatch.setattr(service, "_remaining", remaining)
    await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.latest()
    assert final["state"] == "stopped" and "budget" in final["message"]
    assert [c.mission_type for c in calls] == [102, 112, 112, 112, 104]


@pytest.mark.asyncio
@pytest.mark.parametrize("gap", ["position", "attitude", "lost_poll", "missing"])
async def test_preview_waits_for_current_observations(tmp_path, monkeypatch, gap):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    hw = "1" if gap == "attitude" else "2"
    saved = rows[hw].copy()
    if gap == "missing":
        rows.pop(hw)
    elif gap == "lost_poll":
        rows[hw] = {
            "telemetry_available": False,
            "global_position_timestamp_ms": saved["global_position_timestamp_ms"],
        }
    else:
        field = "global_position_timestamp_ms" if gap == "position" else "attitude_timestamp_ms"
        rows[hw][field] -= 2000
    pending = asyncio.create_task(service.preview(ids))
    await asyncio.sleep(0.02)
    waiting = not pending.done()
    rows[hw] = saved
    freshen()
    preview = await asyncio.wait_for(pending, 0.3)
    assert waiting and preview["pads"][1]["flight_id"] == "flight2" and not calls


@pytest.mark.asyncio
async def test_two_second_poll_gap_and_delayed_fix_do_not_advance_or_fallback(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    req = await request(service, ids)
    original = module.submit_tracked_command
    saved = {}

    async def dispatch(deps, command):
        result = await original(deps, command)
        if command.mission_type == 102:
            saved.update(rows["2"])
            # The poller's unavailable placeholder drops launch and command identity.
            rows["2"] = {
                "telemetry_available": False,
                "global_position_timestamp_ms": saved["global_position_timestamp_ms"],
            }
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    await service.start(req)
    start = time.monotonic()
    while time.monotonic() - start < 2 and not service.task.done():
        await asyncio.sleep(0.02)
        freshen()
        rows["2"]["global_position_timestamp_ms"] = saved["global_position_timestamp_ms"]
    rows["2"] = saved  # Delayed but still too old to act on.
    await asyncio.sleep(0.03)
    assert service.latest()["state"] == "returning" and [c.mission_type for c in calls] == [102]
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    assert service.latest()["state"] == "completed"
    assert [c.mission_type for c in calls] == [102, 112, 101]


@pytest.mark.asyncio
async def test_stale_wait_is_bounded_by_last_fix_not_first_failed_poll(tmp_path, monkeypatch):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    req = await request(service, ids)
    original = module.submit_tracked_command

    async def dispatch(deps, command):
        result = await original(deps, command)
        if command.mission_type == 102:
            rows["2"]["global_position_timestamp_ms"] -= 4880
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    start = time.monotonic()
    await service.start(req)
    await asyncio.wait_for(service.task, 0.6)
    assert 0.09 <= time.monotonic() - start < 0.6
    assert service.latest()["state"] == "stopped"
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(102, ids), (104, ["1", "3"])]


@pytest.mark.asyncio
async def test_new_command_invalidates_pending_start_during_gap(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    req = await request(service, ids)
    rows["1"]["global_position_timestamp_ms"] -= 2000
    start = asyncio.create_task(service.start(req))
    await asyncio.sleep(0.02)
    waiting = not start.done()
    await asyncio.wait_for(service.supersede(["3"]), 0.1)
    freshen()
    with pytest.raises(HTTPException, match="review"):
        await asyncio.wait_for(start, 0.2)
    assert waiting and not calls and not service.jobs


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["pilot", "newer", "flight", "spacing"])
async def test_confirmed_hazard_on_another_member_beats_gap(tmp_path, monkeypatch, change):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    req = await request(service, ids)
    original = module.submit_tracked_command
    monkeypatch.setattr(service, "_fallback", AsyncMock())

    async def dispatch(deps, command):
        result = await original(deps, command)
        rows["1"]["global_position_timestamp_ms"] -= 2000
        if change == "pilot":
            rows["3"]["flight_mode"] = "RETURN"
        elif change == "newer":
            rows["3"]["last_control_command_id"] = "replacement"
        elif change == "flight":
            rows["3"]["launch_reference"]["flight_id"] = "new-flight"
        else:
            rows["3"]["position_long"] = rows["2"]["position_long"]
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    await service.start(req)
    await asyncio.wait_for(service.task, 0.2)
    final = service.latest()
    assert final["state"] == "stopped" and "H3" in final["message"]
    assert [c.mission_type for c in calls] == [102]


@pytest.mark.asyncio
@pytest.mark.parametrize("frame", ["body", "ned"])
async def test_only_body_leader_needs_attitude(tmp_path, monkeypatch, frame):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    assignments = service.deps.load_swarm()
    for member in assignments[1:]:
        member["frame"] = frame
    reports = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]["swarm_runtime"]["nodes"]
    for report in reports.values():
        report["revision"] = topology_revision(assignments)
        report["applied_revision"] = topology_revision(assignments)
    for hw, row in rows.items():
        if hw != "1" or frame == "ned":
            row.pop("attitude_timestamp_ms")
            row.pop("yaw")
    plan = await service._plan(ids)
    assert plan["leg_count"] == 1 and not calls


@pytest.mark.asyncio
async def test_gap_resets_settle_dwell(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    plan = await service._plan(ids)
    for row in rows.values():
        row["smart_swarm_active"] = False
    service.params.PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC = 0.035
    task = asyncio.create_task(service._settle({"state": "returning"}, plan))
    await asyncio.sleep(0.01)
    rows["2"]["global_position_timestamp_ms"] -= 2000
    await asyncio.sleep(0.04)
    freshen()
    await asyncio.sleep(0.05)
    waiting = not task.done()
    freshen()
    await asyncio.wait_for(task, 0.2)
    assert waiting and not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["preview", "start"])
async def test_rejected_return_retains_reason_and_selected_evidence(tmp_path, monkeypatch, caplog, stage):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    rows["2"].update(flight_mode="POSITION", access_token="never-log-this", position_lat=47.123)
    review_id = "review" if stage == "start" else None
    if review_id:
        service.reviews[review_id] = (time.monotonic() + 1, {"outside": []})
    with caplog.at_level("WARNING", logger=module.logger.name):
        with pytest.raises(HTTPException) as rejection:
            await service._plan(ids, review_id=review_id)
    assert rejection.value.status_code == 409
    assert rejection.value.detail == "H2 · wait for stable formation flight and fresh control"
    records = [record for record in caplog.records if getattr(record, "mds_extra", None)]
    assert len(records) == 1
    event = records[0].mds_extra
    assert event["event"] == "plan_rejected"
    assert event["stage"] == stage and event["target_drone_ids"] == ids
    assert event["reason"] == rejection.value.detail and event["exception_type"] == "ValueError"
    assert event["observed_at_ms"] >= rows["2"]["global_position_timestamp_ms"]
    assert event["aircraft"]["2"]["flight_mode"] == "POSITION"
    assert event["aircraft"]["2"]["last_control_command_id"] == "session"
    assert event["aircraft"]["2"]["global_position_timestamp_ms"] == rows["2"]["global_position_timestamp_ms"]
    assert "access_token" not in event["aircraft"]["2"]
    assert "position_lat" not in event["aircraft"]["2"]
    assert not calls


@pytest.mark.asyncio
async def test_malformed_return_evidence_still_retains_the_original_rejection(tmp_path, monkeypatch, caplog):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    rows["2"] = None
    with caplog.at_level("WARNING", logger=module.logger.name):
        with pytest.raises(HTTPException) as rejection:
            await service.preview(ids)
    assert rejection.value.status_code == 409
    records = [record for record in caplog.records if getattr(record, "mds_extra", None)]
    assert len(records) == 1
    assert records[0].mds_extra["aircraft"] is None
    assert records[0].mds_extra["exception_type"] == "TypeError"
    assert records[0].mds_extra["reason"] == rejection.value.detail
    assert not calls


@pytest.mark.asyncio
async def test_observation_wait_then_success_does_not_log_rejection(tmp_path, monkeypatch, caplog):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    rows["2"]["global_position_timestamp_ms"] -= 2000
    with caplog.at_level("WARNING", logger=module.logger.name):
        pending = asyncio.create_task(service.preview(ids))
        await asyncio.sleep(0.02)
        assert not pending.done()
        freshen()
        await asyncio.wait_for(pending, 0.3)
    assert not [record for record in caplog.records if getattr(record, "mds_extra", None)]
    assert not calls


@pytest.mark.asyncio
async def test_station_preview_tracks_advancing_skew_without_relaxing_native_guard(tmp_path, monkeypatch):
    from telemetry_observation_order import preserve_observation_order
    from src.swarm_return_guard import check_airborne

    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    now = int(time.time() * 1000)
    monkeypatch.setattr(time, "time", lambda: now / 1000)
    for _ in range(10):
        now += 67
        for hw, row in rows.items():
            current = dict(row)
            for field in ("global_position_timestamp_ms", "attitude_timestamp_ms",
                          "heartbeat_timestamp_ms", "landed_state_timestamp_ms"):
                current[field] = now + 100
            rows[hw] = preserve_observation_order(current, row, now)
        with pytest.raises(ValueError, match="stale"):
            check_airborne(rows["1"], "1", "flight1", service.params)
        assert (await service.preview(ids))["target_drone_ids"] == ids
    assert not calls


def test_frozen_heading_reaches_hard_limit_while_position_advances(monkeypatch):
    import telemetry_observation_order as observations
    from swarm_return_plan import observation_gaps

    params = SimpleNamespace(SMART_SWARM_SOURCE_MAX_AGE_SEC=1.5, SMART_SWARM_HARD_STALE_TIMEOUT_SEC=5)
    tick = 0
    monkeypatch.setattr(observations, "monotonic_ms", lambda: tick)
    row = {}
    for tick in (0, 1501, 5000):
        data = dict(global_position_timestamp_ms=10_100 + tick, attitude_timestamp_ms=10_100)
        row = observations.preserve_observation_order(data, row, 10_000 + tick)
        assert not observation_gaps({"1": row}, params)
        if tick == 5000:
            with pytest.raises(ValueError, match="stale"):
                observation_gaps({"1": row}, params, attitude_hw="1")
        else:
            assert bool(observation_gaps({"1": row}, params, attitude_hw="1")) == (tick > 1500)
