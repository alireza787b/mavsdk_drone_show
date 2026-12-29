"""Supervisor and Smart Swarm share one bounded release for planned Return steps."""

import asyncio
import os
import signal
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.command_execution_contract import DroneExecutionOutcome
from src.control_release_protocol import (
    CONTROL_RELEASE_COMMAND_ENV,
    CONTROL_RELEASE_FD_ENV,
    CONTROL_RELEASE_OWNER_ENV,
    ControlReleaseResult,
)
from src.drone_setup import DroneSetup, RunningMissionProcess
from src.enums import Mission, State
from src.mission_process_group import MISSION_PROCESS_ENV

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.asyncio


def pending_hold():
    config = SimpleNamespace(
        hw_id="1",
        state=State.MISSION_READY.value,
        mission=Mission.HOLD.value,
        trigger_time=0,
        current_command_id="planned",
        last_control_command_id="planned",
        swarm_return_step={
            "hw_id": "1",
            "command_id": "planned",
            "guard": {
                "initial_hold": True,
                "expected_control_command_id": "swarm",
                "expected_mode": "OFFBOARD",
                "expires_at_ms": int(time.time() * 1000) + 30000,
            },
        },
    )
    setup = DroneSetup(
        SimpleNamespace(
            trigger_sooner_seconds=4, MISSION_PROCESS_STOP_GRACE_SEC=5.0, RECOVERY_PROCESS_STOP_GRACE_SEC=0.2
        ),
        config,
    )
    setup.execute_mission_script = AsyncMock(return_value=(True, "started"))
    setup._report_execution_to_gcs = AsyncMock()
    read, write = os.pipe()
    os.set_blocking(read, False)
    process = Mock(returncode=None)
    process.communicate = AsyncMock(return_value=(b"", b""))
    process.wait = AsyncMock(return_value=0)
    record = RunningMissionProcess(
        "old",
        "smart_swarm.py",
        process,
        command_id="swarm",
        mission_type=Mission.SMART_SWARM.value,
        control_release_read_fd=read,
    )
    setup.running_processes["old"] = record
    setup._active_mission_owner_token = record.ownership_token
    asyncio.get_running_loop().add_reader(read, setup._read_control_release, record)
    return setup, record, write


def planned_setup(mission):
    setup, record, write = pending_hold()
    if mission == Mission.LAND:
        setup.drone_config.mission = Mission.LAND.value
        guard = setup.drone_config.swarm_return_step["guard"]
        guard.pop("initial_hold")
        guard["formation_phase"] = "land"
    return setup, record, write


@pytest.mark.parametrize("planned", [Mission.HOLD, Mission.LAND])
async def test_real_child_waits_for_a_post_decision_mode_then_releases_before_step(tmp_path, planned):
    setup, record, write = planned_setup(planned)
    record.process_marker = "planned-handoff-test"
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        str(ROOT / "tests/helpers/smart_swarm_signal_harness.py"),
        str(tmp_path),
        "1.0",
        cwd=ROOT,
        start_new_session=True,
        pass_fds=(write,),
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT),
            CONTROL_RELEASE_FD_ENV: str(write),
            CONTROL_RELEASE_COMMAND_ENV: record.command_id,
            CONTROL_RELEASE_OWNER_ENV: record.ownership_token,
            MISSION_PROCESS_ENV: record.process_marker,
        },
    )
    os.close(write)
    record.process, record.process_group_owned = child, True
    try:
        async with asyncio.timeout(6):
            while not (tmp_path / "started").exists():
                assert child.returncode is None
                await asyncio.sleep(0.01)
        await setup.schedule_mission()
        setup.execute_mission_script.assert_not_awaited()
        assert not setup.command_state_transaction_lock.locked()
        assert setup.drone_config.state == State.MISSION_READY.value
        await asyncio.sleep(0.25)
        await setup.schedule_mission()
        setup.execute_mission_script.assert_not_awaited()
        assert child.returncode is None
        await asyncio.wait_for(setup._monitor_script_process(record), 4)
        report = setup._report_execution_to_gcs.await_args.kwargs
        assert report["outcome"] == DroneExecutionOutcome.SUPERSEDED
        assert record.control_release.released and record.control_release.hold_accepted
        assert record.control_release.offboard_stop_completed and not record.teardown_forced
        await setup.schedule_mission()
        setup.execute_mission_script.assert_awaited_once()
    finally:
        if child.returncode is None:
            child.kill()
        await child.wait()
        setup._close_control_release_reader(record)


@pytest.mark.parametrize("release", ["early", "wrong", "late", "missing", "incomplete"])
async def test_deadline_and_receipt_are_owner_bound_even_when_monitor_wins(release):
    setup, record, write = pending_hold()
    try:
        await setup.schedule_mission()
        deadline = record.control_release_deadline_monotonic
        assert 4 < deadline - time.monotonic() <= 5
        await setup.schedule_mission()
        assert record.control_release_deadline_monotonic == deadline
        record.process.send_signal.assert_called_once_with(signal.SIGINT)
        setup.execute_mission_script.assert_not_awaited()
        if release == "late":
            record.control_release_deadline_monotonic = time.monotonic() - 0.1
        if release != "missing":
            proof = ControlReleaseResult(
                command_id=record.command_id,
                hw_id="1",
                ownership_token="wrong" if release == "wrong" else record.ownership_token,
                producers_stopped=True,
                offboard_stop_completed=release != "incomplete",
                hold_accepted=release != "incomplete",
                external_control_preserved=False,
            )
            os.write(write, proof.model_dump_json().encode() + b"\n")
    finally:
        os.close(write)
    record.process.returncode = 0
    await setup._monitor_script_process(record)
    outcome = setup._report_execution_to_gcs.await_args.kwargs["outcome"]
    assert outcome == (
        DroneExecutionOutcome.SUPERSEDED if release == "early" else DroneExecutionOutcome.FAILED
    )
    await setup.schedule_mission()
    setup.execute_mission_script.assert_awaited_once()


@pytest.mark.parametrize("mission", [Mission.KILL_TERMINATE, Mission.HOLD, Mission.RETURN_RTL, Mission.LAND])
@pytest.mark.parametrize("planned", [Mission.HOLD, Mission.LAND])
async def test_new_override_interrupts_wait_without_replaying_planned_step(mission, planned):
    setup, record, write = planned_setup(planned)
    try:
        await setup.schedule_mission()
        setup.execute_mission_script.assert_not_awaited()
        assert not setup.command_state_transaction_lock.locked()
        config = setup.drone_config
        config.current_command_id = config.last_control_command_id = "pilot"
        config.swarm_return_step = None
        config.mission = mission.value
        setup._wait_for_process = AsyncMock(return_value=0)
        await setup.schedule_mission()
        if mission == Mission.KILL_TERMINATE:
            record.process.kill.assert_called_once()
            setup._wait_for_process.assert_not_awaited()
        else:
            assert setup._wait_for_process.await_args.kwargs["timeout"] == pytest.approx(0.2)
        await setup.schedule_mission()
        setup.execute_mission_script.assert_awaited_once()
        assert "--request-json" not in setup.execute_mission_script.await_args.args[1]
        assert config.current_command_id == "pilot"
    finally:
        os.close(write)
        setup._close_control_release_reader(record)


async def test_stalled_release_cannot_extend_grace_or_block_guarded_hold():
    setup, record, write = pending_hold()
    try:
        await setup.schedule_mission()
        setup.execute_mission_script.assert_not_awaited()
        record.control_release_deadline_monotonic = time.monotonic() - 0.1
        await setup.schedule_mission()
        record.process.kill.assert_called_once()
        assert record.teardown_forced and record.control_release_unconfirmed
        setup.execute_mission_script.assert_awaited_once()
        assert "--request-json" in setup.execute_mission_script.await_args.args[1]
    finally:
        os.close(write)
        setup._close_control_release_reader(record)


async def test_valid_release_allows_next_tick_even_while_helper_is_tearing_down():
    setup, record, write = pending_hold()
    try:
        await setup.schedule_mission()
        proof = ControlReleaseResult(
            command_id=record.command_id,
            hw_id="1",
            ownership_token=record.ownership_token,
            producers_stopped=True,
            offboard_stop_completed=True,
            hold_accepted=True,
            external_control_preserved=False,
        )
        os.write(write, proof.model_dump_json().encode() + b"\n")
        setup._read_control_release(record)
        setup._wait_for_process = AsyncMock(side_effect=asyncio.TimeoutError)
        await setup.schedule_mission()
        record.process.kill.assert_called_once()
        assert record.teardown_forced and not record.control_release_unconfirmed
        assert setup._control_release_confirmed(record)
        setup.execute_mission_script.assert_awaited_once()
    finally:
        os.close(write)
        setup._close_control_release_reader(record)


@pytest.mark.parametrize("role, expected", [
    ({"hw_id": 1, "follow": 0, "session_id": "swarm"}, True),
    ({"hw_id": 1, "follow": 0, "session_id": "other"}, False),
    ({"hw_id": 1, "follow": 2, "session_id": "swarm"}, False),
    ({"hw_id": 2, "follow": 0, "session_id": "swarm"}, False),
    (None, False),
])
async def test_land_after_leader_move_matches_supervised_role_once(monkeypatch, role, expected):
    setup, record, write = planned_setup(Mission.LAND)
    record.role_session = True
    guard = setup.drone_config.swarm_return_step["guard"]
    guard.update(expected_mode="HOLD", expected_control_command_id="home-move")
    read = Mock(return_value=role)
    monkeypatch.setattr("src.drone_setup.read_runtime_swarm_assignment", read)
    try:
        assert setup._waiting_for_planned_swarm_release() is expected
        read.assert_called_once_with(active_only=True)
        if expected:
            read.return_value = None
            assert setup._waiting_for_planned_swarm_release()
            record.process.send_signal.assert_called_once_with(signal.SIGINT)
            assert guard["expected_control_command_id"] == "home-move"
            setup.drone_config.current_command_id = "pilot"
            assert not setup._waiting_for_planned_swarm_release()
        else:
            record.process.send_signal.assert_not_called()
    finally:
        os.close(write)
        setup._close_control_release_reader(record)
