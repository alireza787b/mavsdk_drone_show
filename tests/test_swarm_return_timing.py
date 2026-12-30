"""One reviewed Land fan-out, including optional aircraft-side timing."""
import asyncio
import time
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from api_routes.swarm_runtime import create_swarm_runtime_router
from command_tracker import CommandTracker
from src import swarm_return_timing as timing
from src.action_result_protocol import decode_terminal_result, encode_terminal_result, make_terminal_result
from src.action_safety import SafetySnapshot
from src.action_runners import precision_move as runner
from src.swarm_return_guard import ReturnGuard
from tests.test_swarm_return_service import make_service


@pytest.mark.parametrize("event", ["settled", "default", "unsupported", "skew", "land_now", "deadline"])
async def test_review_pins_timing_and_preserves_exact_land_scope(tmp_path, monkeypatch, event):
    service, calls, rows, _, freshen = make_service(tmp_path, monkeypatch)
    service.params.SWARM_RETURN_LAND_LEAD_MS = 3500
    service.params.SWARM_RETURN_LAND_MAX_WAIT_MS = 2000
    ids = ["3", "1"]
    for hw in ids:
        rows[hw].update(swarm_land_timing_supported=True, server_time=int(time.time()*1000))
    if event == "unsupported":
        del rows["3"]["swarm_land_timing_supported"]
    if event == "skew":
        rows["1"]["server_time"] += 5000
    if event in {"land_now", "deadline"}:
        rows["3"]["flight_mode"] = "HOLD"
    app = FastAPI()
    app.include_router(create_swarm_runtime_router(service.deps))
    base = "/api/v1/swarm/runtime/swarm-return"
    payload = dict(target_drone_ids=ids)
    if event != "default":
        payload["landing_timing"] = "best_effort"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        bad = await client.post(base + "/preview", json={**payload, "landing_timing": "strict"})
        assert bad.status_code == 422
        review = (await client.post(base + "/preview", json=payload)).json()
        assert review["landing_timing"] == payload.get("landing_timing", "independent")
        assert review["land_lead_ms"] == 3500 and review["land_max_wait_ms"] == 2000
        request = dict(target_drone_ids=ids, plan_id=review["plan_id"], idempotency_key="land")
        response = await client.post(base, json=request)
        assert response.status_code == 202
        rid = response.json()["return_id"]
        tracker = service.deps.get_command_tracker()

        def report(entries, *, timing_results=None):
            if timing_results is not None:
                target = service.latest()["land_target_at_ms"]
                timing_results["3"] = dict(target_at_ms=target, status="late", invoked_at_ms=target + 500)
                timing_results["1"] = dict(target_at_ms=1, status="on_time", invoked_at_ms=2)
            return {entry["hw_id"]: "landed" for entry in entries}

        tracker.get_return_results.side_effect = report
        async with asyncio.timeout(2):
            while not service.task.done():
                freshen()
                if event == "land_now" and service.latest()["state"] == "rejoining":
                    await service.land_now(rid)
                await asyncio.sleep(.002)
        await service.task
        final = service.get(rid)
        assert final["state"] == "completed", final
        assert (await client.post(base, json=request)).json()["return_id"] == rid
    assert [(c.mission_type, c.target_drone_ids) for c in calls] == [(112, ["1"]), (101, ids)]
    assert calls[0].swarm_return_guards["1"].land_timing is None
    wire = calls[1].to_drone_payload()["swarm_return_guards"]
    if event == "settled":
        target = final["land_target_at_ms"]
        assert final["landing_timing_results"] == {
            "3": dict(target_at_ms=target, status="late", invoked_at_ms=target + 500)
        }
        for hw in ids:
            assert wire[hw]["land_timing"] == dict(issued_at_ms=target-3500, target_at_ms=target, max_wait_ms=2000)
            assert target < wire[hw]["expires_at_ms"]
    else:
        assert final["land_target_at_ms"] is None
        assert all("land_timing" not in wire[hw] for hw in ids)
        if event != "default":
            assert {hw: value["status"] for hw, value in final["landing_timing_results"].items()} == {
                hw: "independent" for hw in ids
            }


def test_hint_never_creates_motion_authority_or_extends_expiry():
    hint = dict(issued_at_ms=1000, target_at_ms=4000, max_wait_ms=2000)
    with pytest.raises(ValidationError):
        ReturnGuard(formation_phase="leader_home", flight_id="flight", latitude=0, longitude=0, radius_m=1,
                    expected_control_command_id="session", expected_mode="HOLD", expires_at_ms=9000, land_timing=hint)
    with pytest.raises(ValidationError):
        timing.LandTimingHint(**{**hint, "max_wait_ms": timing.MAX_WAIT_MS + 1})
    job = dict(land_reason="settled", target_drone_ids=["1", "3"], land_lead_ms=3000, land_max_wait_ms=2000)
    rows = {hw: dict(server_time=1000, swarm_land_timing_supported=True) for hw in ("1", "3")}
    guards = {hw: dict(expires_at_ms=4000, flight_id=hw) for hw in rows}
    assert timing.landing_hint(job, rows, guards, 1000, source_max_age_sec=1.5) == (None, "short_budget")
    for guard in guards.values():
        guard["expires_at_ms"] = 12000
    assert timing.landing_hint(job, rows, guards, 2400, source_max_age_sec=1.5)[0] is not None
    assert timing.landing_hint(job, rows, guards, 2400, source_max_age_sec=1.3) == (None, "clock_unconfirmed")
    del guards["1"]
    assert timing.landing_hint(job, rows, guards, 1000, source_max_age_sec=1.5) == (None, "missing_session")


@pytest.mark.parametrize("ready_ms,event", [
    (4145, "normal"), (6095, "normal"), (6110, "normal"), (7200, "late"),
    (4000, "too_early"), (4500, "clock_step"), (4500, "unconfirmed"),
    (4500, "takeover"), (4500, "superseded"), (4500, "expired"),
    (4500, "stale"), (4500, "offboard"),
])
async def test_land_invoked_only_after_sdk_and_current_guard(monkeypatch, ready_ms, event):
    import actions

    epoch = int(time.time()*1000)
    elapsed = 0
    shift = 0
    calls = []
    state = dict(hw_id="2", flight_mode="HOLD", last_control_command_id="land", launch_reference=dict(flight_id="flight"),
                 is_armed=True, landed_state=2, system_status=4)
    hint = timing.LandTimingHint(issued_at_ms=epoch, target_at_ms=epoch+6100, max_wait_ms=2000)
    guard = ReturnGuard(formation_phase="land", flight_id="flight", expected_mode="OFFBOARD",
                        expected_control_command_id="session", expires_at_ms=epoch+9000, land_timing=hint)
    clock = SimpleNamespace(time_ns=lambda: (epoch + elapsed + shift)*10**6, monotonic_ns=lambda: elapsed*10**6)
    monkeypatch.setattr(timing, "time", clock)
    elapsed = 800 if event == "unconfirmed" else 10
    step = dict(hw_id="2", command_id="land", guard=guard.model_dump(),
                land_deadline_monotonic_ms=timing.local_land_deadline(hint))
    elapsed = ready_ms
    shift = 1000 if event == "clock_step" else 0

    async def advance(seconds):
        nonlocal elapsed
        elapsed += round(seconds*1000)
        state["heartbeat_timestamp_ms"] = epoch + elapsed
        if event == "stale":
            state["heartbeat_timestamp_ms"] -= 5000
        if event == "offboard":
            state["flight_mode"] = "OFFBOARD"
        if event == "takeover":
            state["flight_mode"] = "MANUAL"
        if event == "superseded":
            state["last_control_command_id"] = "new"
        if event == "expired":
            step["guard"]["expires_at_ms"] = 1

    monkeypatch.setattr(timing, "asyncio", SimpleNamespace(sleep=advance))
    mode = AsyncMock(side_effect=["HOLD", AssertionError("Reopened SDK subscription at Land target")])
    monkeypatch.setattr(runner, "_observed_mode", mode)
    monkeypatch.setattr(runner, "_local_get_json", lambda route: state)
    monkeypatch.setattr(actions, "_optional_led_controller", lambda: None)
    monkeypatch.setattr(actions, "_LAST_FINAL_VEHICLE_STATE", None)
    monkeypatch.setattr(actions, "wait_until_landed_state", AsyncMock())
    monkeypatch.setattr(actions, "wait_until_armed_state", AsyncMock())
    monkeypatch.setattr(actions, "_get_current_relative_altitude", AsyncMock(return_value=4))
    monkeypatch.setattr(actions, "finish_grounded_recovery", AsyncMock(return_value={
        "observation": SafetySnapshot.from_values(
            armed=False, landed_state="ON_GROUND", relative_altitude_m=0.0,
        ).as_dict(),
    }))
    drone = SimpleNamespace(action=SimpleNamespace(land=AsyncMock(side_effect=lambda: calls.append(elapsed))))
    if event in {"takeover", "superseded", "expired", "stale", "offboard"}:
        with pytest.raises(ValueError):
            await actions.land(drone, return_step=step)
        assert not calls
        return
    await actions.land(drone, return_step=step)
    mode.assert_awaited_once_with(drone)
    assert calls == [max(6100, ready_ms) if event == "normal" else ready_ms]
    result = make_terminal_result(success=True, code="ACTION_COMPLETED", phase="completed",
                                  operator_message="test", retryable=False,
                                  final_vehicle_state=actions._LAST_FINAL_VEHICLE_STATE)
    receipt = decode_terminal_result(encode_terminal_result(result)).final_vehicle_state
    assert receipt["armed"] is False and receipt["landed_state"] == "ON_GROUND"
    status = {"normal": "on_time", "late": "late"}.get(event, "independent")
    assert receipt["landing_timing"]["status"] == status
    assert receipt["landing_timing"]["ready_at_ms"] == epoch + ready_ms + shift
    assert receipt["landing_timing"]["invoked_at_ms"] == epoch + elapsed + shift


async def test_timing_evidence_alone_never_confirms_landing():
    tracker = CommandTracker()
    cid = await tracker.create_command(101, ["2"], {})
    await tracker.mark_submitted(cid)
    await tracker.record_ack(cid, "2", category="accepted")
    record = dict(target_at_ms=1000, invoked_at_ms=1050, status="on_time")
    result = make_terminal_result(success=True, code="ACTION_COMPLETED", phase="completed",
                                  operator_message="test", retryable=False, final_vehicle_state={"landing_timing": record})
    await tracker.record_execution(cid, "2", success=True, action_result=asdict(result),
                                   callback_capability=(await tracker.get_callback_capabilities(cid))["2"])
    observed = {}
    assert await tracker.get_return_results([dict(command_id=cid, hw_id="2")], timing_results=observed) == {
        "2": "completed"
    }
    assert observed == {"2": record}
