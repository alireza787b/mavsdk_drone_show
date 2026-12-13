"""Local execution settlement survives callback and storage failures."""

import asyncio
import sqlite3
import sys
from contextlib import asynccontextmanager, closing, suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.command_execution_contract import DroneExecutionOutcome
from src.drone_setup import DroneSetup, RunningMissionProcess
from src.enums import Mission, State
from src.node_command_history import NodeCommandHistory


@pytest.fixture
def event_loop_policy():
    return asyncio.DefaultEventLoopPolicy()


def make_setup(tmp_path, mission=Mission.TEST):
    history = NodeCommandHistory(1, path=tmp_path / "command-history.sqlite3")
    assert history.reserve("command", "fingerprint") is None
    config = SimpleNamespace(
        mission=mission.value,
        state=State.MISSION_EXECUTING.value,
        trigger_time=0,
        current_command_id="command",
        hw_id=1,
    )
    setup = DroneSetup(SimpleNamespace(trigger_sooner_seconds=4), config, command_history=history)
    setup._report_execution_start_to_gcs = AsyncMock()
    setup._report_execution_to_gcs = AsyncMock()
    return setup, history


def read_history(history, command_id):
    with closing(sqlite3.connect(history.path)) as db:
        db.row_factory = sqlite3.Row
        return db.execute("SELECT phase, response FROM commands WHERE command_id=?", (command_id,)).fetchone()


@asynccontextmanager
async def inert_process(source, **options):
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", source,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **options,
    )
    try:
        yield process
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
        await asyncio.wait_for(process.wait(), 2)


def register_process(setup, process, *, superseded=False):
    record = RunningMissionProcess(
        "inert.py:command", "inert.py", process, command_id="command",
        mission_type=Mission.TEST.value, superseded=superseded,
        process_group_owned=superseded,
    )
    setup.drone_config.current_command_id = None
    setup.running_processes[record.process_key] = record
    setup._active_mission_owner_token = record.ownership_token
    setup._active_mission_command_id = record.command_id
    return record


async def flush_history_until(history, command_id, phase, *, pending_count=0):
    async def settle():
        while True:
            await asyncio.to_thread(history.flush_pending_settlements)
            row = await asyncio.to_thread(read_history, history, command_id)
            if row["phase"] == phase and history.pending_settlement_count == pending_count:
                return row
            await asyncio.sleep(0.01)

    return await asyncio.wait_for(settle(), 1)


async def test_monitor_result_exception_cannot_reclassify_a_successful_exit(tmp_path):
    setup, history = make_setup(tmp_path)
    history.save("command", "pending", {"mission_type": Mission.TEST.value, "trigger_time": 0})
    original_receipt = read_history(history, "command")["response"]
    setup._report_execution_to_gcs.side_effect = [RuntimeError("result transport broke"), None]
    async with inert_process("import sys; sys.exit(0)") as process:
        record = register_process(setup, process)
        await asyncio.wait_for(setup._monitor_script_process(record), 2)

    setup._report_execution_to_gcs.assert_awaited_once()
    assert setup._report_execution_to_gcs.await_args.kwargs["success"] is True
    assert setup.get_recent_command_record("command")["phase"] == "completed"
    assert setup.running_processes == {}
    row = await flush_history_until(history, "command", "completed")
    assert row["response"] == original_receipt


async def test_no_process_success_is_settled_while_start_callback_stalls(tmp_path):
    setup, history = make_setup(tmp_path, Mission.NONE)
    entered = asyncio.get_running_loop().create_future()
    release = asyncio.Event()

    async def stalled_start(**_):
        entered.set_result(asyncio.current_task())
        await release.wait()

    setup._report_execution_start_to_gcs.side_effect = stalled_start
    handler = asyncio.create_task(setup.cancel_active_command())
    callback = None
    try:
        callback = await asyncio.wait_for(entered, 2)
        assert setup.get_recent_command_record("command")["phase"] == "completed"
        assert setup.drone_config.state == State.IDLE.value
        setup._report_execution_to_gcs.assert_not_awaited()
        await flush_history_until(history, "command", "completed")
    finally:
        if callback is not None:
            callback.cancel()
        release.set()
        await asyncio.wait_for(asyncio.gather(handler, return_exceptions=True), 2)
        if callback is not None:
            await asyncio.wait_for(asyncio.gather(callback, return_exceptions=True), 2)

    assert setup.get_recent_command_record("command")["phase"] == "completed"
    assert read_history(history, "command")["phase"] == "completed"


@pytest.mark.parametrize("failure", ["handler", "missing-script", "spawn-error"])
async def test_no_process_failure_is_settled_when_result_callback_raises(tmp_path, failure):
    setup, history = make_setup(tmp_path)
    reported = asyncio.Event()

    async def failed_report(**_):
        reported.set()
        raise RuntimeError("result transport broke")

    setup._report_execution_to_gcs.side_effect = failed_report
    if failure == "handler":
        operation = setup._fail_pending_command("rejected locally")
    else:
        path = tmp_path / "inert.py"
        setup._get_script_path = Mock(return_value=path)
        if failure == "spawn-error":
            path.write_text("pass\n")
            setup._spawn_mission_process = AsyncMock(side_effect=OSError("spawn failed"))
        operation = setup.execute_mission_script("inert.py", "")

    [result] = await asyncio.wait_for(asyncio.gather(operation, return_exceptions=True), 2)
    await asyncio.wait_for(reported.wait(), 2)
    assert setup.get_recent_command_record("command")["phase"] == "failed"
    await flush_history_until(history, "command", "failed")
    assert result[0] is False
    assert setup._report_execution_to_gcs.await_args.kwargs["success"] is False


async def test_surviving_superseded_helper_retains_custody_and_uncertain_outcome(tmp_path):
    setup, history = make_setup(tmp_path)
    setup._stop_process_group_remainders = Mock(return_value=False)
    async with inert_process(
        "import sys; sys.stdin.buffer.read()", process_group=0, stdin=asyncio.subprocess.PIPE,
    ) as parent:
        async with inert_process("import time; time.sleep(20)", process_group=parent.pid) as helper:
            record = register_process(setup, parent, superseded=True)
            parent.stdin.close()
            await asyncio.wait_for(setup._monitor_script_process(record), 2)
            assert parent.returncode == 0
            assert helper.returncode is None
            assert setup.running_processes[record.process_key] is record
            assert setup._active_mission_owner_token == record.ownership_token
            assert setup.get_recent_command_record("command")["phase"] == "superseded_cleanup_unconfirmed"
            assert setup._report_execution_to_gcs.await_args.kwargs["outcome"] == DroneExecutionOutcome.FAILED
            await flush_history_until(history, "command", "superseded_cleanup_unconfirmed")


async def test_held_sqlite_writer_does_not_delay_scheduler_tick(tmp_path):
    setup, history = make_setup(tmp_path, Mission.NONE)
    setup.drone_config.state = State.IDLE.value
    handled = setup.mission_handlers[Mission.NONE.value] = AsyncMock(return_value=(False, "idle"))
    loop = asyncio.get_running_loop()
    with closing(sqlite3.connect(history.path)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        started = loop.time()
        setup._remember_recent_command("command", mission_type=Mission.NONE.value,
                                       phase="completed")
        await asyncio.wait_for(setup.schedule_mission(), 0.5)
        assert loop.time() - started < 0.5
        handled.assert_awaited_once()
        assert setup.get_recent_command_record("command")["phase"] == "completed"
        assert read_history(history, "command")["phase"] == "processing"
        assert history.pending_settlement_count == 1
    await flush_history_until(history, "command", "completed")


async def test_conflicting_settlement_does_not_starve_a_healthy_command(tmp_path):
    setup, history = make_setup(tmp_path)
    history.settle("command", "failed", mission_type=Mission.TEST.value, trigger_time=0)
    assert history.reserve("healthy", "other-fingerprint") is None
    for command_id in ("command", "healthy"):
        setup._remember_recent_command(command_id, mission_type=Mission.TEST.value,
                                       phase="completed")

    await flush_history_until(history, "healthy", "completed", pending_count=1)
    assert read_history(history, "command")["phase"] == "failed"
