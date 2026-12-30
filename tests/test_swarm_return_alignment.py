"""Reviewed Swarm Return geometry, control ownership and station dwell."""

import asyncio
import math
import time
from types import SimpleNamespace

import pytest
import swarm_return_service as service_module
from swarm_return_alignment import DriftWindow, clear_paths, current_offsets
from swarm_return_service import ReturnConflict, SwarmReturnRequest

from smart_swarm_src.assignment_recovery import recovery_assignment
from smart_swarm_src.return_alignment import LocalSlot
from src.smart_swarm_contract import normalize_topology, topology_revision
from src.swarm_return_guard import horizontal_offset
from tests.test_swarm_return_service import make_service, request


def capture(service, heading=0):
    assignments = service.deps.load_swarm()
    for entry in assignments[1:]:
        east = entry["offset_y"]
        entry.update(ground_capture=dict(
            capture_id="bundle", heading_deg=heading, frame="body", follow=entry["follow"],
            north_m=-east*math.sin(math.radians(heading)), east_m=east*math.cos(math.radians(heading)),
        ))
    revision = topology_revision(assignments)
    command = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    command["params"]["smart_swarm"]["revision"] = revision
    for hw, report in command["swarm_runtime"]["nodes"].items():
        report.update(revision=revision, applied_revision=revision, runtime_id="child" + hw)
    return revision


async def finish(service, freshen):
    async with asyncio.timeout(1):
        while not service.task.done():
            freshen()
            await asyncio.sleep(.002)
    await service.task
    return service.latest()


async def test_captured_ground_is_default_and_current_freezes_parent_yaw(tmp_path, monkeypatch):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch, transfer=True)
    rows["1"]["launch_reference"]["source"] = "HOME_POSITION"
    rows["1"]["yaw"], rows["2"]["yaw"] = 90., 179.
    legacy = await service.preview(ids)
    assert legacy["layout"] == "current" and not legacy["captured_available"]
    with pytest.raises(ReturnConflict):
        await service.preview(ids, layout="captured")
    capture(service)
    review = await service.preview(ids)
    assert review["layout"] == "captured" and review["captured_available"]
    assert review["flight_ids"] == {hw: "flight" + hw for hw in ids}
    slot = review["slots"][1]
    assert (slot["north_m"], slot["east_m"]) == (0, 5)
    assert slot["launch_delta_m"] == pytest.approx(2, abs=.01)
    assert horizontal_offset(slot["latitude"], slot["longitude"], 47., 8.) == pytest.approx((0, 5), abs=1e-6)
    current = await service.preview(ids, layout="current")
    assert current["slots"][1]["north_m"] == pytest.approx(-5)
    assert current["slots"][1]["east_m"] == pytest.approx(0)
    rows["1"]["yaw"] = 0.
    started = await service.start(SwarmReturnRequest(plan_id=current["plan_id"], target_drone_ids=ids,
                                                     idempotency_key="rotate"))
    assert started["slots"] == current["slots"]
    await service.cancel(started["return_id"])
    assert not calls


def test_nested_offsets_require_only_the_actual_parent_heading():
    params = SimpleNamespace(SMART_SWARM_SOURCE_MAX_AGE_SEC=1.5)
    assignments = normalize_topology([
        dict(hw_id=1), dict(hw_id=2, follow=1, frame="ned", offset_x=4),
        dict(hw_id=3, follow=2, frame="body", offset_x=3),
    ])
    members = {m["hw_id"]: m for m in assignments}
    rows = {"2": dict(yaw=90, attitude_timestamp_ms=int(time.time()*1000)), "3": dict(yaw=-5)}
    points = current_offsets(members, rows, ["1", "3"], "1", params)
    assert points["3"] == pytest.approx((4, 3)) and "2" not in points
    rows["2"]["attitude_timestamp_ms"] = 0
    assert current_offsets(members, rows, ["1", "3"], "1", params) == {"1": (0., 0.)}


def test_crossing_and_staggered_paths_fail_even_with_safe_endpoints():
    positions = {"1": (0, 0), "2": (0, 5), "3": (6, 5)}
    assert clear_paths(positions, {"2": (-1, 5), "3": (6, 3)}, 3)
    assert not clear_paths(positions, {"2": (6, 5), "3": (0, 5)}, 3)
    assert not clear_paths(positions, {"2": (0, -5)}, 3)
    assert not clear_paths(positions, {"2": (4, 5), "3": (12, 5)}, 3)


def test_drift_uses_advancing_samples_and_separates_vertical_motion(monkeypatch):
    params = SimpleNamespace(SMART_SWARM_SOURCE_MAX_AGE_SEC=1.5, PRECISION_MOVE_SETTLE_SPEED_MPS=.1)
    window = DriftWindow()
    row = dict(velocity_east=0., velocity_down=0., global_position_timestamp_ms=1000)
    now = 1000
    monkeypatch.setattr(time, "time", lambda: now/1000)
    for i in range(9):
        now = 1000 + i*250
        row.update(velocity_north=.18 * (-1)**i, global_position_timestamp_ms=now)
        assert window.observe(row, 2, params) == ("settling" if i < 8 else None)
    for v, d, reason in [(0, .15, "vertical_motion"), (.18, 0, "horizontal_drift")]:
        for _ in range(9):
            now += 250
            row.update(global_position_timestamp_ms=now, velocity_north=v, velocity_down=d)
            result = window.observe(row, 2, params)
        assert result == reason
    now += 1700
    assert window.observe(row, 2, params) == "telemetry"
    row.update(global_position_timestamp_ms=now, velocity_north=0)
    assert window.observe(row, 2, params) == "settling"
    now += 500
    assert window.observe(row, 2, params) == "settling"


@pytest.mark.parametrize("event", ["settled", "land_now", "deadline", "takeover", "crossing"])
async def test_terminal_guidance_stays_in_owned_controller_and_one_deadline(tmp_path, monkeypatch, event):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    revision = capture(service)
    monkeypatch.setattr(service_module, "SETTLE_WARNING_SECONDS", .02)
    service.params.SWARM_RETURN_RECOVERY_SEC = .1
    rows["1"]["position_lat"] = 47.
    rows["3"]["position_lat"] = 47.
    if event == "crossing":
        rows["2"]["position_long"], rows["3"]["position_long"] = rows["3"]["position_long"], rows["2"]["position_long"]
    started = await service.start(await request(service, ids))
    report = SimpleNamespace(hw_id="2", runtime_id="child2", command_id="session", revision=revision,
                             applied_revision=revision, role="follower", phase="tracking", follow="1", sequence=5)
    assert not service.recovery_hint(report)
    async with asyncio.timeout(1):
        while service.latest()["state"] != "rejoining":
            freshen()
            await asyncio.sleep(.002)
    review = service.latest()
    if event == "crossing":
        assert review["waiting_reasons"]["2"] == "separation"
        assert not service.recovery_hint(report)
    else:
        assert review["waiting_reasons"]["2"] == "outside_slot"
        hint = service.recovery_hint(report)
        assert hint["return_id"] == started["return_id"]
        assert hint["return_slot"]["longitude"] == started["slots"][1]["longitude"]
        for key in ["command_id", "runtime_id", "applied_revision", "follow", "revision", "phase", "hw_id"]:
            assert not service.recovery_hint(SimpleNamespace(**{**vars(report), key: "wrong"}))
        state = dict(rows["2"], local_position_ok=True, local_position_north=120., local_position_east=20.,
                     local_position_timestamp_ms=int(time.time()*1000))
        result = dict(hint, engage=True, abort=False)
        now = time.monotonic()
        slot = LocalSlot.from_report(result, vars(report), state, now, 7, service.params)
        assert slot.target == pytest.approx((116., 20.), abs=.02)
        own = dict(pos_n=120., pos_e=20., updated_monotonic=now)
        assert slot.current(own, now, 7, "1", service.params)
        assert not slot.current(own, slot.expires, 7, "1", service.params)
        assert not slot.current(own, now, 8, "1", service.params)
        # Polling the session can leave less than 20 ms of this test's short lease.
        # Exercise movement within the grant, independently of the expiry assertion.
        tick = min(.02, (slot.expires - now) / 4)
        sample = now + tick
        jump = now + 2 * tick
        assert now < sample < jump < slot.expires
        assert slot.current(dict(own, updated_monotonic=sample), sample, 7, "1", service.params)
        assert not slot.current(dict(own, pos_n=123., updated_monotonic=jump), jump, 7, "1", service.params)
        for changes in (dict(flight_mode="POSITION"), dict(last_control_command_id="new"), dict(launch_reference=None),
                        dict(local_position_timestamp_ms=state["global_position_timestamp_ms"] - 500)):
            with pytest.raises(ValueError):
                LocalSlot.from_report(result, vars(report), dict(state, **changes), now, 7, service.params)
        with pytest.raises(ValueError):
            LocalSlot.from_report(result, vars(report), state, now-2, 7, service.params)
        if event == "settled":
            rows["2"]["position_lat"] = 47.
        elif event == "land_now":
            await service.land_now(started["return_id"])
            assert not service.recovery_hint(report)
        elif event == "takeover":
            rows["2"]["flight_mode"] = "POSITION"
            assert not service.recovery_hint(report)
    final = await finish(service, freshen)
    assert not service.recovery_hint(report)
    if event == "takeover":
        assert final["state"] == "stopped" and not calls
    else:
        assert final["state"] == "completed"
        assert [c.mission_type for c in calls] == [101]
        assert final["land_reason"] == ("deadline" if event == "crossing" else event)
        assert final["arrival_at_ms"] <= final["land_requested_at_ms"]


def test_recovery_drops_old_ground_relationship_without_editing_saved_assignment():
    rows = {"2": dict(hw_id="2", follow=1, ground_capture={"capture_id": "old"})}
    assert "ground_capture" not in recovery_assignment("2", "0", rows)
    assert "ground_capture" in rows["2"]


@pytest.mark.parametrize("terminal", [True, False])
async def test_selected_pair_reports_only_its_own_guidance_loss(tmp_path, monkeypatch, terminal):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    capture(service)
    command = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
    command["phase"] = "terminal" if terminal else "in_progress"
    command["swarm_runtime"]["nodes"].pop("3")
    rows.pop("3")
    rows["1"]["position_lat"] = 47.
    monkeypatch.setattr(service_module, "SETTLE_WARNING_SECONDS", .01)
    service.params.SWARM_RETURN_RECOVERY_SEC = 1.
    preview = await service.preview(ids[:2])
    warnings = [a["hw_ids"] for a in preview["advisories"] if a["code"] == "guidance_unavailable"]
    assert warnings == ([["2"]] if terminal else [])
    job = await service.start(await request(service, ids[:2]))
    async with asyncio.timeout(1):
        while service.latest()["state"] != "rejoining":
            freshen()
            await asyncio.sleep(.002)
    assert service.latest()["waiting_reasons"] == {"2": "guidance_unavailable" if terminal else "outside_slot"}
    await service.land_now(job["return_id"])
    await finish(service, freshen)
    assert [c.target_drone_ids for c in calls] == [ids[:2]]


@pytest.mark.parametrize("reviewed_session", [True, False])
async def test_return_recovers_missing_flight_only_for_the_original_follower(tmp_path, monkeypatch, reviewed_session):
    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    service.params.SWARM_RETURN_RECOVERY_SEC = 1.
    revision = capture(service)
    rows["1"]["position_lat"] = rows["3"]["position_lat"] = 47.
    missing = rows.pop("2")
    if not reviewed_session:
        command = service.deps.get_command_tracker().get_control_relevant_commands.return_value[0]
        command["target_drones"] = ["1", "3"]
        missing["last_control_command_id"] = "new-session"
    job = await service.start(await request(service, ids))
    assert "2" not in job["flight_ids"]
    report = SimpleNamespace(hw_id="2", runtime_id="child2", command_id=missing["last_control_command_id"], revision=revision,
                             applied_revision=revision, role="follower", phase="tracking", follow="1", sequence=5)
    async with asyncio.timeout(1):
        while service.latest()["state"] != "approaching":
            await asyncio.sleep(.001)
        assert not service.recovery_hint(report)
        rows["2"] = dict(missing, global_position_valid=False)
        freshen()
        await asyncio.sleep(.01)
        assert not service.recovery_hint(report)
        assert "2" not in service.latest()["flight_ids"]
        rows["2"]["global_position_valid"] = True
        while "2" not in service.latest()["flight_ids"]:
            freshen()
            await asyncio.sleep(.002)
    if reviewed_session:
        assert service.recovery_hint(report)["return_slot"]["flight_id"] == "flight2"
    else:
        assert not service.recovery_hint(report)
    rows["2"]["launch_reference"]["flight_id"] = "replacement"
    assert not service.recovery_hint(report)
    final = await finish(service, freshen)
    assert final["state"] == "stopped" and final["flight_ids"]["2"] == "flight2"
    assert not calls


async def test_report_installs_reviewed_slot_and_land_does_not_extend_it(tmp_path, monkeypatch):
    from contextlib import asynccontextmanager
    import logging
    from smart_swarm_src import session_runtime
    from src.drone_api_routes import DRONE_STATE_ROUTE

    service, calls, rows, ids, freshen = make_service(tmp_path, monkeypatch)
    revision = capture(service)
    rows["1"]["position_lat"] = 47.
    rows["2"].update(local_position_ok=True, local_position_north=21., local_position_east=5.,
                     local_position_timestamp_ms=int(time.time()*1000))
    job = await service.start(await request(service, ids))
    runtime = session_runtime.SwarmSessionRuntime(service.params, logging.getLogger(__name__))
    runtime.snapshot = object()
    runtime.runtime_id = "child2"
    runtime.command_id = "session"
    runtime.phase = "tracking"
    service.params.GCS_IP, service.params.gcs_api_port, service.params.drone_api_port = "station", 5001, 5002
    received = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        @asynccontextmanager
        async def post(self, url, *, json, headers):
            async def response():
                result = service.recovery_hint(SimpleNamespace(**json))
                received.append(result)
                return dict(engage=True, abort=False, **result)
            yield SimpleNamespace(raise_for_status=lambda: None, json=response)

        @asynccontextmanager
        async def get(self, url):
            assert url == "http://127.0.0.1:5002" + DRONE_STATE_ROUTE
            async def response():
                return rows["2"]
            yield SimpleNamespace(raise_for_status=lambda: None, json=response)

    monkeypatch.setattr(session_runtime.aiohttp, "ClientSession", lambda **kwargs: Client())
    async def report():
        await runtime.report("2", "1", revision, applied_revision=revision, version=9)
    original = service_module.submit_tracked_command

    async def land(deps, command):
        assert command.mission_type == 101
        await report()
        return await original(deps, command)

    monkeypatch.setattr(service_module, "submit_tracked_command", land)
    async with asyncio.timeout(1):
        while service.latest()["state"] != "approaching":
            await asyncio.sleep(.001)
    await report()
    assert runtime.return_slot.target == pytest.approx((17., 5.), abs=.02)
    assert runtime.return_alignment_id == job["return_id"]
    for hw in ids:
        rows[hw]["position_lat"] = 47.
    await finish(service, freshen)
    assert received[-1] == {"return_landing_id": job["return_id"]}
    assert runtime.return_landing_id == job["return_id"]
    assert runtime.return_slot is None
    await report()
    assert runtime.return_slot is None
    assert runtime.return_alignment_id == job["return_id"]
    assert len(calls) == 1
