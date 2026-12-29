"""Formation-only activation on the native scheduler, without an aircraft."""
import asyncio
import json
import os
import sys
import threading
import time
from uuid import uuid4

import httpx
import pytest

from src.drone_api_routes import DRONE_SWARM_CONFIG_ROUTE
from src.drone_communicator import DroneCommunicator
from src.project_data.child_context_transport import PROJECT_CONTEXT_FD_ENV, prepare_child_context
from src.project_data.companion_handover import IdleHandover
from src.project_data.companion_runtime import CompanionRuntime
from src.project_data.contracts import RevisionConflict
from tests.test_companion_configuration_pull import endpoint, projection, setup
from tests.test_companion_runtime_lifecycle import heartbeat
from tests.test_idle_candidate_admission import native, save
from tests.test_installed_companion_entry import installed_process
from tests.test_installed_idle_handover import presence, receipts
from tests.test_project_node_cache import _plan


def publish(station, revision, *, empty=False):
    payload = _plan(offset=float(revision))
    if empty:
        payload["swarm"] = []
    desired = projection(revision, payload=payload, source_catalog_digest=f"{revision:064x}")
    station["body"] = json.dumps({"intent_id": str(uuid4()), "projection": desired.model_dump(),
                                  "operational_adoption": False}).encode()
    return desired


def ground(config):
    config.heartbeat_timestamp_ms = config.landed_state_timestamp_ms = time.time_ns() // 1_000_000
    config.landed_state = 1
    config.base_mode = 0


@pytest.fixture
async def running(setup, heartbeat, monkeypatch, mock_params, tmp_path):
    paths, identity, station = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    monkeypatch.setenv("MDS_SWARM_RUNTIME_ASSIGNMENT_PATH", str(tmp_path / "assignment.json"))
    publish(station, 1, empty=True)
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        scheduler, api = native(runtime, mock_params)
        config = scheduler.drone_config
        comms = DroneCommunicator(config, mock_params, runtime.drones)
        api.set_drone_communicator(comms)
        try:
            publish(station, 2)
            await runtime.refresh()
            ground(config)
            yield runtime, scheduler, api, station
        finally:
            comms.stop_communication()


async def child_revision(scheduler):
    """Read the real supervised descriptor in an isolated, non-flight subprocess."""
    code = """
import os
from src.project_data.child_context_transport import consume_child_context
assert os.getsid(0) == os.getpid()
print(consume_child_context().revision)
"""
    with prepare_child_context(scheduler.drone_config.native_context) as descriptor:
        child, cancelled = await scheduler._spawn_mission_process([sys.executable, "-c", code], {
            "pass_fds": (descriptor.fileno(),), "start_new_session": True,
            "env": {**os.environ, PROJECT_CONTEXT_FD_ENV: str(descriptor.fileno())},
            "stdout": asyncio.subprocess.PIPE, "stderr": asyncio.subprocess.PIPE,
        })
    output, errors = await child.communicate()
    assert cancelled is None and child.returncode == 0, errors
    return int(output.decode().splitlines()[-1])


async def test_idle_formation_updates_peers_api_and_receipts_after_a_previous_flight(running, heartbeat):
    runtime, scheduler, api, station = running
    config = runtime.configuration()
    peer = config.create_peer(runtime.drones, 2)
    first = config.native_context
    stop = threading.Event()
    for revision in (2, 3, 4):
        assert await child_revision(scheduler) == revision - 1
        assert scheduler.controller_spawn_attempted
        ground(config)
        if revision != 2:
            publish(station, revision, empty=revision == 4)
            await runtime.refresh()
        candidate = runtime.pending_candidate()
        assert runtime.status()["consumers"] == {}
        await IdleHandover().consider(runtime, scheduler, stop)
        assert not stop.is_set() and not api.commands_fenced
        assert runtime.configuration() is config and config.native_context == candidate
        assert config.swarm == config.read_swarm() == candidate.swarm_entry(1)
        assert peer.native_context == candidate and peer.read_swarm() == candidate.swarm_entry(2)
        assert api.load_swarm(None)["assignments"] == candidate.payload["swarm"]
        assert api.drone_communicator._get_live_swarm_assignment() == (config.swarm or {})
        status = runtime.status()
        assert not status["pending_activation"]
        assert status["last_working"] == {"revision": revision, "digest": candidate.digest,
                                           "boot_id": first.process_boot_id}
        assert status["native_lifecycle"]["running"] == {**status["last_working"], "scope": status["scope"]}
        heartbeat.set_native_lifecycle.assert_called_with(status["native_lifecycle"])
        assert set(status["consumers"]) == {"fleet", "swarm", "api-origin"}
        assert all(row["verified"]["digest"] == candidate.digest for row in status["consumers"].values())
    assert first.payload["swarm"] == []
    assert not await scheduler.try_fence_idle_commands(stop, candidate=runtime.pending_candidate())


async def test_busy_or_unconfirmed_receivers_keep_the_old_formation(running):
    runtime, scheduler, api, station = running
    stop = threading.Event()
    config = runtime.configuration()
    prepared = runtime.pending_candidate()
    scheduler.controller_spawn_attempted = True
    epoch = api._launch_preparation_store.epoch
    for owner, name, value in (
        (config, "current_command_id", "reserved"), (config, "base_mode", 128),
        (config, "landed_state", 2), (config, "heartbeat_timestamp_ms", 0),
        (config, "landed_state_timestamp_ms", 0), (scheduler, "running_processes", {"owned": object()}),
        (scheduler, "_mission_monitor_failures", ["unresolved"]), (runtime.native_admission, "active", 1),
    ):
        previous = getattr(owner, name)
        setattr(owner, name, value)
        assert not await scheduler.try_fence_idle_commands(stop, candidate=prepared, formation_only=True), name
        setattr(owner, name, previous)
    publish(station, 3)
    await runtime.refresh()
    assert not await scheduler.try_fence_idle_commands(stop, candidate=prepared, formation_only=True)
    assert api._launch_preparation_store.epoch == epoch
    assert runtime.status()["last_working"]["revision"] == 1
    assert not api.commands_fenced


@pytest.mark.parametrize("failure", ["api", "origin", "telemetry", "loader", "storage"])
async def test_failed_formation_readback_rolls_back_without_publishing(running, monkeypatch, failure):
    runtime, scheduler, api, _ = running
    stop = threading.Event()
    original = runtime.configuration().native_context
    with monkeypatch.context() as patch:
        if failure == "api":
            patch.setattr(api, "load_swarm", lambda _: {"assignments": []})
        elif failure == "origin":
            patch.setattr(api, "_get_origin_from_gcs", lambda: None)
        elif failure == "loader":
            patch.setattr("src.drone_config.ConfigLoader.read_swarm", lambda *args, **kwargs: None)
        elif failure == "telemetry":
            patch.setattr(api.drone_communicator, "_get_live_swarm_assignment", lambda: {})
        else:
            def failed_write(*args, **kwargs):
                raise OSError("disk full")
            patch.setattr(runtime._pull, "record_running", failed_write)
        await IdleHandover().consider(runtime, scheduler, stop)
    assert not stop.is_set() and not api.commands_fenced
    assert runtime.configuration().native_context is original
    assert api.load_swarm(None)["assignments"] == []
    assert api.drone_communicator._get_live_swarm_assignment() == {}
    status = runtime.status()
    assert status["pending_activation"] and status["consumers"] == {}
    assert status["last_working"]["revision"] == status["native_lifecycle"]["running"]["revision"] == 1
    await IdleHandover().consider(runtime, scheduler, stop)
    assert runtime.status()["last_working"]["revision"] == 2


async def test_provisional_readback_excludes_commands_and_never_leaks_to_telemetry(running, monkeypatch):
    runtime, scheduler, api, _ = running
    entered, release, reading = threading.Event(), threading.Event(), threading.Event()

    def reject_origin():
        entered.set()
        assert release.wait(3)
        return None

    def observe():
        reading.set()
        return api.drone_communicator._get_live_swarm_assignment()

    monkeypatch.setattr(api, "_get_origin_from_gcs", reject_origin)
    updating = asyncio.create_task(IdleHandover().consider(runtime, scheduler, threading.Event()))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        assert not api._begin_native_work() and not runtime.native_admission.begin()
        observing = asyncio.create_task(asyncio.to_thread(observe))
        assert await asyncio.to_thread(reading.wait, 3)
        assert not observing.done()
    finally:
        release.set()
        await updating
    assert await observing == {}
    assert api._begin_native_work()
    api._end_native_work()
    assert runtime.status()["pending_activation"]


async def test_cache_refuses_nonformation_and_stale_same_boot_receipts(running):
    runtime, scheduler, api, station = running
    original = runtime.configuration().native_context
    prepared = runtime.pending_candidate()
    save(station, 3)
    await runtime.refresh()
    for candidate in (prepared, runtime.pending_candidate()):
        with pytest.raises(RevisionConflict):
            runtime._pull.record_running(candidate, verified_consumers=["fleet", "swarm", "api-origin"],
                                         previous_formation=(original.revision, original.digest))
    stop = threading.Event()
    scheduler.controller_spawn_attempted = True
    await IdleHandover().consider(runtime, scheduler, stop)
    assert not stop.is_set() and not api.commands_fenced
    scheduler.controller_spawn_attempted = False
    handover = IdleHandover()
    try:
        await handover.consider(runtime, scheduler, stop)
        assert stop.is_set() and api.commands_fenced and handover.candidate.revision == 3
        runtime.activate_idle_formation(api, stop, prepared)
        assert api.commands_fenced
    finally:
        handover.close()


async def test_installed_formation_activation_keeps_native_listener_and_generation(setup, tmp_path):
    paths, _, station = setup
    publish(station, 1, empty=True)
    # This fixture has a real companion, HTTP listener and SQLite ledger, but no FC.
    observations = """
import time
from src.drone_config import DroneConfig
for name in ('heartbeat_timestamp_ms', 'landed_state_timestamp_ms'):
    setattr(DroneConfig, name, property(lambda self: time.time_ns() // 1_000_000))
DroneConfig.base_mode = property(lambda self: 0)
DroneConfig.landed_state = property(lambda self: 1)
"""
    with installed_process(setup, tmp_path, before_entry=observations) as (child, port, output):
        previous = await presence(station, child, output, lambda s: s["running"]["revision"] == 1)
        desired = publish(station, 2)
        active = asyncio.create_task(presence(station, child, output, lambda s: s["running"]["revision"] == 2))
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=1) as client:
            while not active.done():
                response = await client.get("/api/v1/drone/state")
                assert response.status_code == 200 and response.json()["pos_id"] == 1
                await asyncio.sleep(.05)
            generation = previous["generation"]
            assert (await active)["generation"] == generation
            response = await client.get(DRONE_SWARM_CONFIG_ROUTE)
            assert response.json()["assignments"] == desired.payload["swarm"]
        assert receipts(paths) == [("running", 1, generation), ("running", 2, generation)]


async def test_live_probe_blocks_formation_only_until_exact_child_is_reaped(
    running, monkeypatch, tmp_path, unused_tcp_port_factory, unused_udp_port_factory,
):
    runtime, scheduler, api, _ = running
    helper = tmp_path / "inert-probe"
    helper.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    helper.chmod(0o700)
    monkeypatch.setattr(api, "_find_mavsdk_server_binary", lambda: str(helper))
    monkeypatch.setattr("src.mavsdk_server_ownership.OwnedMavsdkServer.ready", lambda self: self.poll() is None)
    stop = threading.Event()
    candidate = runtime.pending_candidate()
    child, _ = await api._ensure_live_probe_server(unused_tcp_port_factory(), unused_udp_port_factory())
    try:
        assert not await scheduler.try_fence_idle_commands(stop, candidate=candidate, formation_only=True)
        with monkeypatch.context() as patch:
            patch.setattr(api, "_stop_live_probe_server", lambda process: None)
            await api._close_live_probe_server(child)
        assert child.poll() is None
        other, _ = await api._ensure_live_probe_server(unused_tcp_port_factory(), unused_udp_port_factory())
        await api._close_live_probe_server(other)
        assert not await scheduler.try_fence_idle_commands(stop, candidate=candidate, formation_only=True)
    finally:
        await api._close_live_probe_server(child)
    assert child.process.returncode is not None
    assert not await scheduler.try_fence_idle_commands(stop, candidate=candidate)
    scheduler.controller_spawn_attempted = True
    await IdleHandover().consider(runtime, scheduler, stop)
    assert runtime.status()["last_working"]["revision"] == candidate.revision
    assert api.native_helper_spawn_attempted and not stop.is_set() and not api.commands_fenced


async def test_unknown_probe_spawn_outcome_keeps_formation_pending(running, monkeypatch, unused_tcp_port, unused_udp_port):
    runtime, scheduler, api, _ = running
    monkeypatch.setattr(api, "_find_mavsdk_server_binary", lambda: sys.executable)

    def unknown_spawn(*args, **kwargs):
        raise OSError("no process receipt")

    monkeypatch.setattr("src.mavsdk_server_ownership.subprocess.Popen", unknown_spawn)
    with pytest.raises(OSError, match="no process receipt"):
        await api._ensure_live_probe_server(unused_tcp_port, unused_udp_port)
    for formation in (True, False):
        assert not await scheduler.try_fence_idle_commands(
            threading.Event(), candidate=runtime.pending_candidate(), formation_only=formation)
    assert runtime.status()["pending_activation"]
