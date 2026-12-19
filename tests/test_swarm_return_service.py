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
from swarm_return_plan import clear_leg, distance_to_leg, pick_order, transfer_paths
from swarm_return_service import SwarmReturnRequest, SwarmReturnService

from src.smart_swarm_contract import topology_revision
from src.swarm_return_guard import horizontal_offset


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
        get_active_commands=AsyncMock(return_value=active),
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
    rows["2"].update(change)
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
        assert (await client.post(base + "/preview", json={"target_drone_ids": ids[:2]})).status_code == 409
        req = await request(service, ids)
        rows["2"]["launch_reference"]["flight_id"] = "new"
        assert (await client.post(base, json=req.model_dump())).status_code == 409
        assert not calls


def scout(service, distance=3.0):
    deps = service.deps
    rows = deps.telemetry_data_all_drones
    assignments = deps.load_swarm()
    assignments.clear()
    active = deps.get_command_tracker().get_active_commands.return_value[0]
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
    active = deps.get_command_tracker().get_active_commands.return_value[0]
    active["target_drones"] = ids
    for hw, lat, lon, pad_lat, pad_lon in [
        ("1", 37.427599, -122.1696671, 37.4275997, -122.1696999),
        ("2", 37.4276189, -122.1697166, 37.4275553, -122.1696996),
    ]:
        rows[hw].update(position_lat=lat, position_long=lon, yaw=116.52286331587744)
        rows[hw]["launch_reference"].update(latitude=pad_lat, longitude=pad_lon)
        active["swarm_runtime"]["nodes"][hw]["revision"] = topology_revision(assignments)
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
    service.params.PRECISION_MOVE_MAX_TIMEOUT_SEC = 12.0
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
