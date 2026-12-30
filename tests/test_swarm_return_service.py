import asyncio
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
from swarm_return_plan import ReturnProblem, leader_motion, position, session_evidence
from swarm_return_service import SwarmReturnRequest, SwarmReturnService

from src.smart_swarm_contract import topology_revision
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


@pytest.mark.parametrize("mission, follow, expected", [
    (Mission.PRECISION_MOVE, "0", "leader_moving"),
    (Mission.PRECISION_MOVE, "1", "command_active"),
    (Mission.TAKE_OFF, "0", "command_active"),
])
def test_return_preview_waits_only_for_a_leader_jog_before_ownership_readback(mission, follow, expected):
    command = {"command_id": "pending", "target_drones": ["2"], "mission_type": mission.value}
    with pytest.raises(ReturnProblem) as failure:
        session_evidence([command], ["2"], "revision", {"2": {"follow": follow}},
                         {"2": {"last_control_command_id": "swarm"}})
    assert failure.value.code == expected
    assert failure.value.hw_ids == ["2"]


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
                assert command.swarm_return_guards[hw].formation_phase == "leader_home"
                ref = state["launch_reference"]
                guard = command.swarm_return_guards[hw]
                lon, lat, _ = earth.fwd(
                    ref["longitude"],
                    ref["latitude"],
                    math.degrees(math.atan2(guard.launch_east_m, guard.launch_north_m)),
                    math.hypot(guard.launch_east_m, guard.launch_north_m),
                )
                state.update(position_lat=lat, position_long=lon)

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
    monkeypatch.setattr(module, "SETTLE_SECONDS", .001)
    params.SWARM_RETURN_RECOVERY_SEC = .03
    service = deps.swarm_return_service = SwarmReturnService(deps)
    return service, calls, rows, ids, freshen


async def request(service, ids):
    preview = await service.preview(ids)
    return SwarmReturnRequest(target_drone_ids=ids, plan_id=preview["plan_id"], idempotency_key="attempt")


@pytest.mark.asyncio
@pytest.mark.parametrize("radius, configured_timeout", [(0.8, 30.0), (1.2, 90.0)])
@pytest.mark.parametrize("launch_source", ["GLOBAL_POSITION_INT", "HOME_POSITION"])
async def test_leader_move_uses_reviewed_arrival_radius_and_managed_time_budget(
    tmp_path, monkeypatch, radius, configured_timeout, launch_source,
):
    from src.command_contract import PrecisionMoveRequest

    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    rows["1"]["launch_reference"]["source"] = launch_source
    service.params.SWARM_RETURN_PAD_RADIUS_M = radius
    service.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC = configured_timeout
    distance = math.hypot(*position(rows["1"], (
        rows["1"]["launch_reference"]["latitude"], rows["1"]["launch_reference"]["longitude"],
    )))
    job = await service.start(await request(service, ids))
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task

    move = calls[0].precision_move
    assert move.position_tolerance_m == radius
    assert move.position_tolerance_m != service.params.PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M
    assert move.timeout_sec == pytest.approx(max(60.0, configured_timeout) + distance)
    assert service.get(job["return_id"])["landed_hw_ids"] == ids
    assert [(call.mission_type, call.target_drone_ids) for call in calls] == [(112, ["1"]), (101, ids)]
    # Managed Return supplies explicit limits without changing ordinary moves.
    ordinary = PrecisionMoveRequest(frame="ned", translation_m={"north": 1})
    assert ordinary.position_tolerance_m is None and ordinary.timeout_sec is None
    assert service.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC == configured_timeout


@pytest.mark.asyncio
async def test_managed_move_still_rejects_native_maximum_timeout(tmp_path, monkeypatch):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    plan = await service._plan(ids)
    service.params.PRECISION_MOVE_MAX_TIMEOUT_SEC = 60.0
    with pytest.raises(ValueError, match="precision move timeout"):
        leader_motion(plan, rows["1"], service.params, plan["max_duration_sec"])
    assert calls == []


@pytest.mark.asyncio
async def test_managed_move_reserves_landing_time_within_reviewed_return_budget(tmp_path, monkeypatch):
    from command_timeout_policy import estimate_command_tracking_timeout_ms

    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    plan = await service._plan(ids)
    row, params = rows["1"], service.params
    distance = math.hypot(*position(row, plan["origin"]))
    landing = estimate_command_tracking_timeout_ms(
        Mission.LAND, max_relative_altitude_m=row["position_alt"] - plan["launch"]["altitude_msl_m"],
        params=params,
    ) / 1000
    old_move_budget = params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC + distance / plan["speed_m_s"]
    remaining = old_move_budget + params.PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC + landing + 1
    with pytest.raises(ValueError, match="cannot cover the leader move and landing"):
        leader_motion(plan, row, params, remaining)
    assert calls == []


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
    assert preview['leader_destination']['source'] == 'launch_reference'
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
async def test_in_place_landing_and_receipts(tmp_path, monkeypatch, transfer):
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
        [(112, ["1"]), (101, ids)]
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
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(112, ["1"]), (101, ids)]


@pytest.mark.asyncio
@pytest.mark.parametrize("moving", [False, True])
async def test_fresh_outside_obstacles_warn_about_spacing(pair_with_unused_slots, moving):
    service, calls, rows, ids = pair_with_unused_slots
    rows["3"] = parked_aircraft(rows, near=True, moving=moving)
    preview = await service.preview(ids)
    assert any(a["code"] == "separation" for a in preview["advisories"])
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
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(112, ["1"]), (101, ids)]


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
    assert [c.target_drone_ids for c in calls] == [["1"], ids]



@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    dict(launch_reference=None), dict(flight_mode="RETURN"), dict(global_position_timestamp_ms=0),
    dict(velocity_east=float("nan")), dict(smart_swarm_active=False), dict(position_alt=480.0),
    dict(landed_state=None),
])
async def test_no_motion_for_invalid_leader_evidence(tmp_path, monkeypatch, change):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    req = await request(service, ids)
    rows["1"].update(change)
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
@pytest.mark.parametrize("distance", [0.1, 3.0, 20.0])
async def test_four_scout_uses_one_move_for_leader_only_or_lands_when_already_home(tmp_path, monkeypatch, distance):
    service, calls, rows, _, freshen = make_service(tmp_path, monkeypatch)
    ids = scout(service, distance=distance)
    req = await request(service, ids)
    job = await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(.002)
    await service.task
    final = service.get(job["return_id"])
    assert final["state"] == "completed", final
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == (
        ([] if distance < 0.8 else [(112, ["4"])]) + [(101, ids)]
    )


@pytest.mark.asyncio
async def test_inline_long_return_declined_before_motion(tmp_path, monkeypatch):
    service, calls, _, _, _ = make_service(tmp_path, monkeypatch)
    with pytest.raises(HTTPException, match="move limit|budget"):
        await request(service, scout(service, distance=110.0))
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event", ["pilot", "replacement", "stale", "missing_receipt", "rejected", "partial_land"]
)
async def test_no_later_steps_or_fabricated_completion(tmp_path, monkeypatch, event):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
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
            rows["1"]["launch_reference"] = None
        if event == "missing_receipt":
            raise TimeoutError("Lost return receipt")
        if event == "rejected":
            tracker.get_recovery_progress.return_value = ({"phase": "terminal", "status": "failed"}, {})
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
    assert len(calls) == (2 if event == "partial_land" else 1)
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
@pytest.mark.parametrize("event", ["pilot", "replacement", "flight", "land", "failsafe"])
async def test_interrupted_move_never_splits_group_into_individual_rtl(tmp_path, monkeypatch, event):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    for row in rows.values():
        row["system_status"] = 4
    req = await request(service, ids)
    original = module.submit_tracked_command
    tracker = service.deps.get_command_tracker()
    tracker.get_return_results.side_effect = lambda entries: {e["hw_id"]: "in_progress" for e in entries}

    async def dispatch(deps, command):
        result = await original(deps, command)
        if command.mission_type == 112:
            if event == "pilot":
                rows["2"]["flight_mode"] = "POSITION"
            if event == "replacement":
                rows["2"]["last_control_command_id"] = "replacement"
            if event == "flight":
                rows["2"]["launch_reference"]["flight_id"] = "new-flight"
            if event == "land":
                rows["2"]["flight_mode"] = "LAND"
            if event == "failsafe":
                rows["2"].update(system_status=5, flight_mode="RETURN")
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    final = service.latest()
    assert final["state"] == "stopped"
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(112, ["1"])]
    assert final["fallback_results"] == {}
    await service.start(req)
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["timeout", "land", "recover", "hold", "takeover"])
async def test_fixed_rejoin_window_and_override(tmp_path, monkeypatch, event):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    service.params.SWARM_RETURN_RECOVERY_SEC = .15
    rows["3"]["flight_mode"] = "HOLD"
    job = await service.start(await request(service, ids))
    rid = job["return_id"]
    async with asyncio.timeout(2):
        while service.latest()["state"] != "rejoining":
            freshen()
            await asyncio.sleep(.002)
        first = service.latest()
        assert first["waiting_hw_ids"] == ["3"]
        observed = await service.observe(first)
        assert observed["aircraft_states"] == {"1": "holding", "2": "following", "3": "holding"}
        assert first["aircraft_states"]["3"] == "following"
        assert [c.mission_type for c in calls] == [112]
        report = SimpleNamespace(hw_id="3", role="follower", runtime_id="child", command_id="session",
                                 phase="holding", follow="1", revision=job["revision"])
        assert 0 < service.recovery_hint(report)["return_rejoin_ms"] <= 150
        report.runtime_id = "new-child"
        assert not service.recovery_hint(report)
        report.runtime_id = "child"
        report.command_id = "other"
        assert not service.recovery_hint(report)
        if event == "land":
            await asyncio.gather(service.land_now(rid), service.land_now(rid))
        if event == "hold":
            await service.supersede(ids)
            with pytest.raises(HTTPException):
                await service.land_now(rid)
        if event == "takeover":
            rows["3"]["flight_mode"] = "RETURN"
        if event == "recover":
            rows["3"]["flight_mode"] = "OFFBOARD"
        while not service.task.done():
            freshen()
            await asyncio.sleep(.002)
    assert service.latest()["rejoin_until_ms"] == first["rejoin_until_ms"]
    if event in {"hold", "takeover"}:
        assert len(calls) == 1
        assert service.latest()["state"] in {"cancelled", "stopped"}
    else:
        assert [c.mission_type for c in calls] == [112, 101]
        assert calls[-1].target_drone_ids == ids
        assert service.latest()["state"] == "completed"
        assert (module.now_ms() >= first["rejoin_until_ms"]) == (event == "timeout")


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
@pytest.mark.parametrize("gap", ["position", "lost_poll", "missing"])
async def test_preview_waits_for_current_observations(tmp_path, monkeypatch, gap):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    hw = "1"
    saved = rows[hw].copy()
    if gap == "missing":
        rows.pop(hw)
    elif gap == "lost_poll":
        rows[hw] = {
            "telemetry_available": False,
            "global_position_timestamp_ms": saved["global_position_timestamp_ms"],
        }
    else:
        field = "global_position_timestamp_ms"
        rows[hw][field] -= 2000
    pending = asyncio.create_task(service.preview(ids))
    await asyncio.sleep(0.02)
    waiting = not pending.done()
    rows[hw] = saved
    freshen()
    preview = await asyncio.wait_for(pending, 0.3)
    assert waiting and preview["leader_hw_id"] == "1" and not calls


@pytest.mark.asyncio
async def test_two_second_poll_gap_and_delayed_fix_do_not_advance_or_fallback(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    req = await request(service, ids)
    original = module.submit_tracked_command
    saved = {}

    async def dispatch(deps, command):
        result = await original(deps, command)
        if command.mission_type == 112:
            saved.update(rows["1"])
            # The poller's unavailable placeholder drops launch and command identity.
            rows["1"] = {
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
        rows["1"]["global_position_timestamp_ms"] = saved["global_position_timestamp_ms"]
    rows["1"] = saved  # Delayed but still too old to act on.
    await asyncio.sleep(0.03)
    assert service.latest()["state"] == "returning" and [c.mission_type for c in calls] == [112]
    while not service.task.done():
        freshen()
        await asyncio.sleep(0.002)
    await service.task
    assert service.latest()["state"] == "completed"
    assert [c.mission_type for c in calls] == [112, 101]


@pytest.mark.asyncio
async def test_stale_wait_is_bounded_by_last_fix_not_first_failed_poll(tmp_path, monkeypatch):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    req = await request(service, ids)
    original = module.submit_tracked_command

    async def dispatch(deps, command):
        result = await original(deps, command)
        if command.mission_type == 112:
            rows["1"]["global_position_timestamp_ms"] -= 4880
        return result

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    start = time.monotonic()
    await service.start(req)
    await asyncio.wait_for(service.task, 0.6)
    assert 0.09 <= time.monotonic() - start < 0.6
    assert service.latest()["state"] == "stopped"
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(112, ["1"])]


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
async def test_gap_resets_settle_dwell(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    plan = await service._plan(ids)
    rows["1"]["position_lat"] = 47.0
    monkeypatch.setattr(module, "SETTLE_SECONDS", .035)
    task = asyncio.create_task(service._settle({"state": "returning"}, plan, arrival=True))
    await asyncio.sleep(0.01)
    rows["1"]["global_position_timestamp_ms"] -= 2000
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
    assert rejection.value.detail == "H2 · flight control changed"
    records = [record for record in caplog.records if getattr(record, "mds_extra", None)]
    assert len(records) == 1
    event = records[0].mds_extra
    assert event["event"] == "plan_rejected"
    assert event["stage"] == stage and event["target_drone_ids"] == ids
    assert event["reason"] == rejection.value.detail and event["exception_type"] == "ReturnProblem"
    assert event["reason_code"] == "control_changed"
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
    rows["1"]["global_position_timestamp_ms"] -= 2000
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


@pytest.mark.asyncio
async def test_leader_returns_while_followers_keep_the_same_session_then_land_in_place(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    # Their original takeoff positions have no bearing on the final group landing.
    rows["2"]["launch_reference"]["longitude"] = rows["1"]["launch_reference"]["longitude"]
    rows["2"]["position_alt"] += 1.2
    selected = ["2", "1"]
    preview = await service.preview(selected)
    assert preview["target_drone_ids"] == selected
    assert preview["destination"] == "formation_at_leader_launch"
    assert preview["phases"] == ["returning", "landing"]
    assert preview["leader_destination"] == {"latitude": 47.0, "longitude": 8.0, "source": "launch_reference"}
    assert "pads" not in preview and "transfer_order" not in preview
    original = module.submit_tracked_command
    observed = []

    async def dispatch(deps, command):
        observed.append((command.mission_type, command.target_drone_ids))
        if command.mission_type == 101:
            assert rows["2"]["last_control_command_id"] == "session"
            assert rows["2"]["flight_mode"] == "OFFBOARD"
            assert rows["2"]["smart_swarm_active"] is True
            guard = command.swarm_return_guards["2"]
            assert guard.latitude is None and guard.longitude is None
            assert guard.formation_phase == "land"
            assert guard.expected_control_command_id == "session" and guard.expected_mode == "OFFBOARD"
            assert command.swarm_return_guards["1"].expected_control_command_id == "c1"
        return await original(deps, command)

    monkeypatch.setattr(module, "submit_tracked_command", dispatch)
    req = SwarmReturnRequest(target_drone_ids=selected, plan_id=preview["plan_id"], idempotency_key="single-return")
    job = await service.start(req)
    while not service.task.done():
        freshen()
        await asyncio.sleep(.002)
    await service.task
    assert service.get(job["return_id"])["state"] == "completed"
    assert observed == [(112, ["1"]), (101, selected)]
    assert rows["3"]["last_control_command_id"] == "session"


@pytest.mark.asyncio
@pytest.mark.parametrize("event", [
    "already_holding", "hold_after_move", "changed_owner", "position", "takeover",
    "stale_report", "stale_heartbeat", "unowned_hold", "pilot_hold", "wrong_follow",
    "wrong_revision", "review_required", "released", "recovered_before_land", "holding_before_land",
])
async def test_land_guard_uses_current_native_owner_not_a_station_mode(tmp_path, monkeypatch, event):
    from contextlib import ExitStack
    from src.swarm_return_guard import admit_return_guard
    from src.swarm_runtime_state import publish_swarm_follower_mode
    from tests.test_swarm_return_formation_guard import native_follower_record

    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    original = module.submit_tracked_command
    session = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    reports = session["swarm_runtime"]["nodes"]
    follower = rows["2"]
    admitted = {}
    with ExitStack() as stack:
        records = {hw: stack.enter_context(native_follower_record(hw=hw, mode="OFFBOARD", command_id="session"))
                   for hw in ("2", "3")}

        def prove(mode):
            publish_swarm_follower_mode(records["2"].swarm_reentry_context.fileno(),
                hw_id="2", follow="1", mode=mode, observed_at=time.monotonic())

        if event == "already_holding":
            follower["flight_mode"] = "HOLD"
            reports["2"]["phase"] = "holding"
            prove("HOLD")

        async def dispatch(deps, command):
            if command.mission_type == 101:
                for hw, guard in command.swarm_return_guards.items():
                    admitted[hw] = admit_return_guard(rows[hw], hw, guard,
                        records=[records[hw]] if hw in records else [])
            receipt = await original(deps, command)
            if command.mission_type == 112:
                follower["flight_mode"] = "HOLD"
                reports["2"]["phase"] = "holding"
                prove("HOLD")
                if event == "changed_owner":
                    follower["last_control_command_id"] = "replacement"
                elif event == "position":
                    follower["flight_mode"] = "POSITION"
                elif event == "takeover":
                    reports["2"]["phase"] = "takeover"
                    prove(None)
                elif event == "stale_report":
                    session["swarm_runtime"]["nodes"] = {**reports, "2": {**reports["2"], "received_at_ms": 1}}
                elif event == "stale_heartbeat":
                    follower.update(heartbeat_timestamp_ms=1, telemetry_available=False)
                elif event == "unowned_hold":
                    follower["last_control_command_id"] = None
                elif event == "pilot_hold":
                    reports["2"]["phase"] = "tracking"
                    prove(None)
                elif event == "wrong_follow":
                    follower["follow_mode"] = 3
                elif event == "wrong_revision":
                    reports["2"]["applied_revision"] = "different"
                elif event == "released":
                    records["2"].control_release = object()
                elif event == "review_required":
                    reports["2"]["phase"] = "review_required"
                    follower["smart_swarm_active"] = False
                    records["2"].process.returncode = 0
                elif event == "recovered_before_land":
                    prove("OFFBOARD")
                elif event == "holding_before_land":
                    follower["flight_mode"] = "OFFBOARD"
            return receipt

        monkeypatch.setattr(module, "submit_tracked_command", dispatch)
        await service.start(await request(service, ids))
        while not service.task.done():
            freshen()
            await asyncio.sleep(.002)
        await service.task
    allowed = {"already_holding", "hold_after_move", "stale_report", "stale_heartbeat",
               "wrong_revision", "recovered_before_land", "holding_before_land"}
    if event in allowed:
        assert service.latest()["state"] == "completed", service.latest()
        assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(112, ["1"]), (101, ids)]
        guards = calls[-1].swarm_return_guards
        assert guards["2"].expected_mode == "OFFBOARD"
        assert admitted["2"].expected_mode == ("OFFBOARD" if event == "recovered_before_land" else "HOLD")
        assert guards["2"].expected_control_command_id == "session"
        assert guards["3"].expected_mode == "OFFBOARD"
    else:
        assert service.latest()["state"] == "stopped"
        assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(112, ["1"])]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,phase", [("HOLD", "tracking"), ("OFFBOARD", "holding")])
async def test_return_marks_unconfirmed_followers_only(tmp_path, monkeypatch, mode, phase):
    service, calls, rows, _, _ = make_service(tmp_path, monkeypatch)
    session = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    for hw in ("2", "3"):
        rows[hw]["flight_mode"] = mode
        session["swarm_runtime"]["nodes"][hw]["phase"] = phase
    review = await service.preview(["1", "2"])
    assert [a["hw_ids"] for a in review["advisories"] if a["code"] == "follower_data"] == [["2"]]
    assert not calls


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["expiry", "hold", "takeover", "recover"])
async def test_unsettled_leader_uses_one_warning_deadline_after_verified_arrival(tmp_path, monkeypatch, event):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    monkeypatch.setattr(module, "SETTLE_WARNING_SECONDS", .02)
    service.params.SWARM_RETURN_RECOVERY_SEC = .12
    rows["1"].update(position_lat=47.0, velocity_north=.18)
    job = await service.start(await request(service, ids))
    async with asyncio.timeout(2):
        while service.latest()["state"] != "rejoining":
            freshen()
            await asyncio.sleep(.002)
        warning = service.latest()
        assert warning["waiting_for_settle"] and not warning["waiting_hw_ids"] and not calls
        if event == "hold":
            await service.supersede(ids)
        elif event == "takeover":
            rows["1"]["flight_mode"] = "RETURN"
        elif event == "recover":
            rows["1"]["velocity_north"] = 0
        else:
            rows["3"]["flight_mode"] = "HOLD"
        while not service.task.done():
            freshen()
            await asyncio.sleep(.002)
    final = service.get(job["return_id"])
    assert final["rejoin_until_ms"] == warning["rejoin_until_ms"]
    if event in {"hold", "takeover"}:
        assert not calls and final["state"] in {"cancelled", "stopped"}
        if event == "takeover":
            rows["1"]["flight_mode"] = "HOLD"
            assert (await service.observe(final))["aircraft_states"]["1"] == "takeover"
    else:
        assert (module.now_ms() >= warning["rejoin_until_ms"]) == (event == "expiry")
        assert [(cmd.mission_type, cmd.target_drone_ids) for cmd in calls] == [(101, ids)]


async def test_override_at_countdown_expiry_preempts_land(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    rows["3"]["flight_mode"] = "HOLD"
    check_followers = service._waiting_followers
    expiry = asyncio.Event()

    async def final_check(plan):
        waiting = await check_followers(plan)
        if "rejoin_until" in plan:
            await asyncio.sleep(max(0, plan["rejoin_until"] - time.monotonic()))
            expiry.set()
            await asyncio.Future()  # Hold supersedes the pending final status lookup.
        return waiting

    monkeypatch.setattr(service, "_waiting_followers", final_check)
    await service.start(await request(service, ids))
    async with asyncio.timeout(2):
        while not expiry.is_set():
            freshen()
            await asyncio.sleep(.001)
        await service.supersede(ids)
        await asyncio.gather(service.task, return_exceptions=True)
    assert service.latest()["state"] == "cancelled"
    assert [cmd.mission_type for cmd in calls] == [112]


@pytest.mark.parametrize("stage", ["preview", "start"])
async def test_return_after_takeoff_and_jog_has_no_swarm_to_return(tmp_path, monkeypatch, stage):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    app = FastAPI()
    app.include_router(create_swarm_runtime_router(service.deps))
    path = "/api/v1/swarm/runtime/swarm-return"
    payload = (await request(service, ids)).model_dump() if stage == "start" else {"target_drone_ids": ids}
    for hw, row in rows.items():
        row.update(smart_swarm_active=False, flight_mode="HOLD",
                   last_control_command_id="jog" if hw == "1" else "takeoff")
    service.deps.get_command_tracker().get_control_relevant_commands.return_value = [
        dict(command_id="jog", mission_type=112, target_drones=["1"], status="completed",
             phase="terminal", completed_at=rows["1"]["heartbeat_timestamp_ms"] - 10),
    ]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(path if stage == "start" else path + "/preview", json=payload)
    assert response.status_code == 409
    body = response.json()
    assert isinstance(body["detail"], str)
    assert body["recovery"] == dict(code="swarm_inactive", message="Swarm is off.", hw_ids=["1"],
                                    actions=["start", "rtl", "land", "holdAll"])
    assert not calls and not service.jobs


@pytest.mark.parametrize("change,code", [
    ({"smart_swarm_active": None}, "session_unknown"),
    ({"smart_swarm_active": False, "heartbeat_timestamp_ms": 1}, "telemetry_delayed"),
    ({"smart_swarm_active": False, "flight_mode": "RETURN"}, "mode_changed"),
    ({"launch_reference": None}, "launch_unavailable"),
    ({"follow_mode": 2}, "configuration_changed"),
    ({"velocity_north": float("nan")}, "telemetry_delayed"),
])
async def test_return_reasons_distinguish_inactive_from_unknown_or_overridden(tmp_path, monkeypatch, change, code):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    rows["1"].update(change)
    with pytest.raises(module.ReturnConflict) as rejection:
        await service.preview(ids)
    assert rejection.value.problem.code == code
    assert rejection.value.problem.hw_ids == ["1"]
    assert not calls


async def test_return_progress_does_not_infer_follower_tracking_from_the_plan(tmp_path, monkeypatch):
    service, calls, rows, ids, _ = make_service(tmp_path, monkeypatch)
    job = dict(state="approaching", commands=[], leader_hw_id="1", target_drone_ids=ids,
               aircraft_states={"1": "returning", "2": "following", "3": "following"})
    rows["2"].update(flight_mode="HOLD")
    rows["3"].update(telemetry_available=False)
    observed = await service.observe(job)
    assert observed["aircraft_states"] == {"1": "approaching", "2": "holding", "3": "unconfirmed"}
    assert job["aircraft_states"]["2"] == "following"
    assert not calls


@pytest.mark.asyncio
async def test_ground_contact_does_not_confirm_disarm_or_survive_missing_heartbeat(tmp_path, monkeypatch):
    service, _, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    tracker = service.deps.get_command_tracker()
    tracker.get_return_results = AsyncMock(return_value={})
    job = dict(target_drone_ids=ids, aircraft_states=dict.fromkeys(ids, "land_requested"), landed_hw_ids=[])
    command = dict(target_drone_ids=ids, command_id="land")
    rows["1"].update(last_control_command_id="land", flight_mode="LAND", landed_state=1)
    rows["2"].update(last_control_command_id="land", flight_mode="LAND")
    freshen()
    await service._landing_reports(job, command)
    assert job["aircraft_states"] == {"1": "grounded", "2": "landing", "3": "land_requested"}
    assert not job["landed_hw_ids"]
    rows["1"]["heartbeat_timestamp_ms"] = 0
    await service._landing_reports(job, command)
    assert job["aircraft_states"]["1"] == "unconfirmed"
    tracker.get_return_results.return_value = {"1": "landed"}
    await service._landing_reports(job, command)
    assert job["landed_hw_ids"] == ["1"]


@pytest.mark.asyncio
async def test_return_uses_all_reviewed_members_in_larger_group(tmp_path, monkeypatch):
    service, calls, rows, _, freshen = make_service(tmp_path, monkeypatch)
    ids = scout(service)
    ids.append("5")
    rows["5"] = dict(rows["1"], hw_id=5, position_lat=47.0 - 12 / 111170,
                     launch_reference=dict(rows["1"]["launch_reference"], hw_id=5, system_id=5,
                                           flight_id="flight5", latitude=47.0 - 15 / 111170))
    assignments = service.deps.load_swarm()
    assignments.append(dict(hw_id="5", follow="4", offset_x=-15, offset_y=0, frame="body"))
    active = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    reports = active["swarm_runtime"]["nodes"]
    reports["5"] = reports["1"].copy()
    active["params"]["smart_swarm"]["revision"] = revision = topology_revision(assignments)
    for report in reports.values():
        report.update(revision=revision)
    freshen()
    job = await service.start(await request(service, ids))
    while not service.task.done():
        freshen()
        await asyncio.sleep(.002)
    await service.task
    final = service.get(job["return_id"])
    assert final["state"] == "completed", final
    assert calls[-1].target_drone_ids == ids
    assert list(calls[-1].swarm_return_guards) == ids
