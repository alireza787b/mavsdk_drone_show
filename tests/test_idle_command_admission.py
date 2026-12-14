"""Race the scheduler against the real HTTP entry points, without launching a controller."""
import asyncio
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.drone_setup import DroneSetup
from src.drone_api_server import DroneCommandRequest
from src.enums import Mission
from tests.test_launch_preparation_http import _command, _probe

COMMANDS = "/api/v1/drone/commands"
PREPARATIONS = "/api/v1/preflight/launch-preparations"


@pytest.fixture
def scheduler(api_server):
    setup = DroneSetup(api_server.params, api_server.drone_config, command_history=api_server._command_history, api_server=api_server)
    api_server.drone_config.drone_setup = setup
    return setup


@pytest.mark.asyncio
async def test_command_preadmission_wins_race_then_pending_command_keeps_fence_open(
    scheduler, api_server, test_client, monkeypatch,
):
    scheduler.bind_mission_event_loop()
    stop = threading.Event()
    entered, finish = threading.Event(), threading.Event()
    evaluate = api_server._evaluate_launch_commit_admission

    async def hold_admission(*args):
        entered.set()
        assert await asyncio.to_thread(finish.wait, 5)
        return await evaluate(*args)

    monkeypatch.setattr(api_server, "_evaluate_launch_commit_admission", hold_admission)
    post = asyncio.create_task(asyncio.to_thread(test_client.post, COMMANDS,
        json={"command_id": "in-admission", "mission_type": Mission.TEST_LED.value}))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        epoch = api_server._launch_preparation_store.epoch
        assert not await scheduler.try_fence_idle_commands(stop)
        assert api_server._launch_preparation_store.epoch == epoch
    finally:
        finish.set()
        response = await post
    assert response.json()["status"] == "accepted"
    assert not await scheduler.try_fence_idle_commands(stop)
    assert api_server._launch_preparation_store.epoch == epoch


@pytest.mark.asyncio
async def test_fence_wins_before_command_admission_and_preserves_receipts(
    scheduler, api_server, test_client, monkeypatch, mock_drone_communicator,
):
    scheduler.bind_mission_event_loop()
    stop = threading.Event()
    rejected = _command(command_id="remember-rejection")
    first = await asyncio.to_thread(test_client.post, COMMANDS, json=rejected)
    assert first.json()["status"] == "rejected"
    epoch = api_server._launch_preparation_store.epoch

    # Race a submission on another event loop at the epoch transition.
    scheduled, attempted = threading.Event(), threading.Event()
    invalidate = api_server._launch_preparation_store.invalidate
    def mark_claim():
        scheduled.set()
        assert attempted.wait(5)
        return invalidate()
    monkeypatch.setattr(api_server._launch_preparation_store, "invalidate", mark_claim)
    register = api_server._begin_native_work
    def observe_register():
        attempted.set()
        return register()
    monkeypatch.setattr(api_server, "_begin_native_work", observe_register)
    def submit():
        assert scheduled.wait(5)
        return test_client.post(COMMANDS, json=_command(command_id="race-loser"))
    post = asyncio.create_task(asyncio.to_thread(submit))
    try:
        assert await scheduler.try_fence_idle_commands(stop)
    finally:
        scheduled.set()
        attempted.set()
        response = await post
    assert response.status_code == 503
    assert not await scheduler.try_fence_idle_commands(stop)
    assert api_server._launch_preparation_store.epoch == epoch + 1
    assert api_server._command_history.get("race-loser") is None
    monkeypatch.setattr(api_server._launch_preparation_store, "consume", Mock(side_effect=AssertionError))
    monkeypatch.setattr(api_server._command_history, "reserve", Mock(side_effect=AssertionError))
    for payload in (_command(command_id="new"), {"mission_type": Mission.TEST_LED.value}):
        assert (await asyncio.to_thread(test_client.post, COMMANDS, json=payload)).status_code == 503
    assert api_server._command_history.get("new") is None

    for memory in (True, False):
        if not memory:
            api_server._command_idempotency_records.clear()
        replay = await asyncio.to_thread(test_client.post, COMMANDS, json=rejected)
        assert replay.json()["replayed"] and replay.json()["status"] == "rejected"
        assert replay.json()["error_code"] == first.json()["error_code"]
        conflict = await asyncio.to_thread(test_client.post, COMMANDS, json={**rejected, "takeoff_altitude": 14.0})
        assert conflict.json()["command_outcome"] == "conflict"
    api_server._command_history.reserve.assert_not_called()
    api_server._launch_preparation_store.consume.assert_not_called()
    mock_drone_communicator.process_command.assert_not_called()


@pytest.mark.asyncio
async def test_preparation_blocks_fence_and_fence_blocks_new_probes(scheduler, api_server, test_client):
    scheduler.bind_mission_event_loop()
    stop = threading.Event()
    entered, finish = threading.Event(), threading.Event()
    async def probe(**kwargs):
        entered.set()
        assert await asyncio.to_thread(finish.wait, 5)
        return _probe()
    api_server._probe_live_armability = AsyncMock(side_effect=probe)
    payload = {"schema_version": 1, "command": _command(), "require_global_position": True}
    request = asyncio.create_task(asyncio.to_thread(test_client.post, PREPARATIONS, json=payload))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        assert not await scheduler.try_fence_idle_commands(stop)
    finally:
        finish.set()
        result = await request
    assert result.json()["preparation_token"]
    assert await scheduler.try_fence_idle_commands(stop)
    assert (await asyncio.to_thread(test_client.post, PREPARATIONS, json=payload)).status_code == 503
    assert api_server._probe_live_armability.await_count == 1

@pytest.mark.asyncio
async def test_old_unknown_receipt_does_not_block_idle_or_regain_authority(
    scheduler, api_server, test_client, monkeypatch, mock_drone_communicator,
):
    scheduler.bind_mission_event_loop()
    payload = _command(command_id="crashed-before-outcome")
    canonical = DroneCommandRequest.model_validate(payload).model_dump(mode="json", exclude_none=True)
    identity = api_server._command_semantic_identity(canonical)
    history = api_server._command_history
    assert history.reserve(payload["command_id"], identity.fingerprint) is None
    before = history.get(payload["command_id"])
    monkeypatch.setattr(history, "reserve", Mock(side_effect=AssertionError))
    monkeypatch.setattr(api_server._launch_preparation_store, "consume", Mock(side_effect=AssertionError))
    assert await scheduler.try_fence_idle_commands(threading.Event())
    replay = await asyncio.to_thread(test_client.post, COMMANDS, json=payload)
    assert replay.status_code == 503
    assert replay.json()["detail"]["command_outcome"] == "unknown"
    assert replay.json()["detail"]["replayed"] is True
    assert history.get(payload["command_id"]) == before
    mock_drone_communicator.process_command.assert_not_called()
    api_server._launch_preparation_store.consume.assert_not_called()
    history.reserve.assert_not_called()


@pytest.mark.asyncio
async def test_native_task_holds_admission_through_cleanup(scheduler, api_server, monkeypatch):
    scheduler.bind_mission_event_loop()
    entered, finish = asyncio.Event(), asyncio.Event()
    async def hold(*args, **kwargs):
        entered.set()
        await finish.wait()
    monkeypatch.setattr(api_server, "_run_ulog_download_job", hold)
    monkeypatch.setattr(api_server, "_report_pending_command_superseded", hold)
    api_server._start_ulog_download_task("held")
    api_server._schedule_pending_command_superseded(command_id="retired", override_mission_type=0)
    await asyncio.wait_for(entered.wait(), 1)
    stop = threading.Event()
    assert not await scheduler.try_fence_idle_commands(stop)
    await api_server._shutdown_ulog_download_tasks()
    assert not await scheduler.try_fence_idle_commands(stop)
    finish.set()
    await asyncio.gather(*api_server._command_followup_tasks)
    assert await scheduler.try_fence_idle_commands(stop)


@pytest.mark.asyncio
@pytest.mark.parametrize("disconnect", [True, False])
async def test_staged_file_admission_until_stream_exits(
    scheduler, api_server, tmp_path, monkeypatch, disconnect,
):
    scheduler.bind_mission_event_loop()
    path = tmp_path / "test.ulg"
    path.write_bytes(b"fixture")
    entered, finish = asyncio.Event(), asyncio.Event()
    leased = []
    @asynccontextmanager
    async def lease(_job):
        with path.open("rb") as stream:
            leased.append(stream)
            try:
                yield stream, path, SimpleNamespace(download_filename="test.ulg", log_id=1)
            finally:
                leased.remove(stream)

    monkeypatch.setattr(api_server, "_require_ulog_machine_credential", lambda *args, **kwargs: None)
    monkeypatch.setattr(api_server, "_assert_ulog_job_access", AsyncMock())
    monkeypatch.setattr(api_server._ulog_service, "lease_ready_file", lease)
    async def send(message):
        if message["type"] == "http.response.start":
            entered.set()
            await finish.wait()
            if disconnect:
                raise OSError("disconnected before body")
    async def receive():
        await asyncio.Future()
    url = "/api/v1/ulog/downloads/staged/content"
    scope = dict(type="http", asgi={"version":"3.0", "spec_version":"2.4"}, method="GET",
                 path=url, raw_path=url.encode(), scheme="http", root_path="", query_string=b"",
                 headers=[], client=("test", 0), server=("node", 80), http_version="1.1")
    request = asyncio.create_task(api_server.app(scope, receive, send))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert leased
        assert not await scheduler.try_fence_idle_commands(threading.Event())
    finally:
        finish.set()
        result, = await asyncio.gather(request, return_exceptions=True)
    if not disconnect:
        assert result is None
    assert not leased
    assert await scheduler.try_fence_idle_commands(threading.Event())


@pytest.mark.asyncio
async def test_stop_and_all_tracked_scheduler_work_keep_admission_open(scheduler, api_server):
    scheduler.bind_mission_event_loop()
    epoch = api_server._launch_preparation_store.epoch
    stop = threading.Event()
    stop.set()
    assert not await scheduler.try_fence_idle_commands(stop)
    stop.clear()
    config = api_server.drone_config
    for target, name, value in (
        (config, "mission", 1), (config, "state", 1), (config, "trigger_time", 100),
        (config, "current_command_id", "accepted"), (scheduler, "_active_scheduler_claim", object()),
        (scheduler, "_active_mission_owner_token", "claim"), (scheduler, "_active_mission_command_id", "active"),
        (scheduler, "running_processes", {"owned": object()}), (scheduler, "controller_spawn_attempted", True),
        (api_server, "native_helper_spawn_attempted", True), (scheduler, "pending_command_reports", ["report"]),
        (scheduler, "_mission_monitor_failures", ["failed"]), (scheduler, "_mission_monitor_tasks", {"work": 1}),
    ):
        original = getattr(target, name)
        setattr(target, name, value)
        assert not await scheduler.try_fence_idle_commands(stop), name
        setattr(target, name, original)
    assert api_server._launch_preparation_store.epoch == epoch
    assert await scheduler.try_fence_idle_commands(stop)
    scheduler._capture_current_command_claim = Mock(side_effect=AssertionError)
    await scheduler.schedule_mission()
    scheduler._capture_current_command_claim.assert_not_called()


@pytest.mark.asyncio
async def test_stop_arriving_while_claim_waits_for_process_lock_wins(scheduler, api_server, monkeypatch):
    scheduler.bind_mission_event_loop()
    stop = threading.Event()
    entered = asyncio.Event()
    acquire = scheduler._acquire_command_state_transaction_lock

    async def observe_acquisition():
        await acquire()
        entered.set()

    monkeypatch.setattr(scheduler, "_acquire_command_state_transaction_lock", observe_acquisition)
    epoch = api_server._launch_preparation_store.epoch
    async with scheduler.process_lock:
        claim = asyncio.create_task(scheduler.try_fence_idle_commands(stop))
        await asyncio.wait_for(entered.wait(), 2)
        stop.set()
    assert not await claim
    assert api_server._launch_preparation_store.epoch == epoch
    assert not api_server.commands_fenced


@pytest.mark.asyncio
async def test_settled_receipt_survives_fence_without_becoming_new_work(
    scheduler, api_server, test_client, monkeypatch, mock_drone_communicator,
):
    scheduler.bind_mission_event_loop()
    cmd = {"command_id": "already-completed", "mission_type": Mission.TEST_LED.value}
    response = await asyncio.to_thread(test_client.post, COMMANDS, json=cmd)
    assert response.json()["status"] == "accepted"
    history = api_server._command_history
    assert history.settle(cmd["command_id"], "completed", mission_type=cmd["mission_type"], trigger_time=0)
    # Model an earlier completed command from a prior boot. Only its actual
    # SQLite consumption and settlement survive into the new idle scheduler.
    api_server._command_idempotency_records.clear()
    api_server.drone_config.mission = Mission.NONE.value
    api_server.drone_config.state = 0
    api_server.drone_config.current_command_id = None
    assert await scheduler.try_fence_idle_commands(threading.Event())
    before = history.get(cmd["command_id"])
    replay = await asyncio.to_thread(test_client.post, COMMANDS, json=cmd)
    assert replay.json()["status"] == "accepted" and replay.json()["replayed"] is True
    assert replay.json()["command_outcome"] == "completed"
    assert history.get(cmd["command_id"]) == before
    assert not api_server._command_idempotency_records
    monkeypatch.setattr(history, "get", Mock(side_effect=OSError("unavailable")))
    unavailable = await asyncio.to_thread(test_client.post, COMMANDS, json=cmd)
    assert unavailable.status_code == 503
    mock_drone_communicator.process_command.assert_called_once()
