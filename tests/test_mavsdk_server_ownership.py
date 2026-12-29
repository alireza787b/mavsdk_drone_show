import os
import socket
import subprocess
from unittest.mock import Mock

import pytest

from src import mavsdk_server_ownership as ownership
from src.mavsdk_api_ownership import ApiMavsdkAccess


def test_a_boolean_grant_cannot_borrow_a_server(monkeypatch):
    monkeypatch.setenv(ownership.BORROW_SERVER_ENV, "1")
    with pytest.raises(RuntimeError, match="approved leader MAVSDK server"):
        ownership.borrow_mavsdk_server(50040, 14540, binary="/runtime/mavsdk_server")


def test_no_borrow_without_scheduler_grant(monkeypatch):
    monkeypatch.delenv(ownership.BORROW_SERVER_ENV, raising=False)
    assert ownership.borrow_mavsdk_server(50040, 14540, binary="/runtime/mavsdk_server") is None


def test_action_cleanup_releases_only_borrowed_authority():
    from actions import stop_mavsdk_server

    lease = Mock()
    stop_mavsdk_server(ownership.BorrowedMavsdkServer(42, lease))
    lease.release.assert_called_once_with()


def test_motion_authority_is_exclusive_and_released(unused_tcp_port):
    first = ownership.MotionControlLease.acquire(unused_tcp_port)
    assert first is not None
    assert ownership.MotionControlLease.acquire(unused_tcp_port) is None
    first.release()
    first.release()
    second = ownership.MotionControlLease.acquire(unused_tcp_port)
    assert second is not None
    second.release()


@pytest.mark.parametrize("kind", [socket.SOCK_STREAM, socket.SOCK_DGRAM])
def test_foreign_socket_conflicts_leave_owner_intact(monkeypatch, kind, unused_tcp_port, unused_udp_port):
    popen = Mock(side_effect=AssertionError("foreign socket should be detected before launch"))
    monkeypatch.setattr(ownership.subprocess, "Popen", popen)
    with socket.socket(type=kind) as foreign:
        foreign.bind(("127.0.0.1", unused_tcp_port if kind == socket.SOCK_STREAM else unused_udp_port))
        if kind == socket.SOCK_STREAM:
            foreign.listen()
        with pytest.raises(ownership.MavsdkServerBusy, match="in use"):
            ownership.spawn_mavsdk_server("/irrelevant", unused_tcp_port, unused_udp_port)
        assert foreign.fileno() >= 0
    popen.assert_not_called()


def test_owner_exclusion_covers_udp_even_when_tcp_differs(unused_tcp_port, unused_udp_port):
    with socket.socket(socket.AF_UNIX) as claim:
        claim.bind(f"\0mds-mavsdk-udp-{unused_udp_port}")
        with pytest.raises(ownership.MavsdkServerBusy, match="UDP port"):
            ownership.spawn_mavsdk_server("/irrelevant", unused_tcp_port, unused_udp_port)
    # A rejected second claim must leave its first claim free.
    with socket.socket(socket.AF_UNIX) as check:
        check.bind(f"\0mds-mavsdk-tcp-{unused_tcp_port}")


def test_late_foreign_listener_is_not_proof_of_child_readiness(unused_tcp_port, unused_udp_port):
    with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
        tcp.bind(("127.0.0.1", unused_tcp_port))
        tcp.listen()
        udp.bind(("0.0.0.0", unused_udp_port))
        endpoints = ownership._server_endpoints(unused_tcp_port, unused_udp_port)
        same_name = subprocess.Popen(["sleep", "10"])
        try:
            with pytest.raises(ownership.MavsdkServerBusy, match="another process"):
                ownership._socket_ownership_ready(same_name.pid, endpoints)
            assert same_name.poll() is None
        finally:
            same_name.terminate()
            same_name.wait(timeout=3)
        assert ownership._socket_ownership_ready(os.getpid(), endpoints)


@pytest.mark.parametrize(("recovery", "read_only"), [(True, False), (False, True)])
async def test_mission_fences_interruptible_api_work_until_helper_is_reaped(recovery, read_only):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    access = ApiMavsdkAccess()
    started, cleaned = Event(), Event()

    async def api_job():
        started.set()
        try:
            await asyncio.Future()
        finally:
            await asyncio.sleep(0)
            cleaned.set()

    async def api_loop():
        with pytest.raises(ownership.MavsdkServerBusy, match="interrupted"):
            await access.run(api_job, read_only=read_only)

    with ThreadPoolExecutor() as executor:
        future = asyncio.get_running_loop().run_in_executor(executor, asyncio.run, api_loop())
        try:
            assert await asyncio.to_thread(started.wait, 2)
            async with access.mission_launch(recovery=recovery):
                assert cleaned.is_set()
                with pytest.raises(ownership.MavsdkServerBusy, match="in use"):
                    await access.run(api_job)
            await asyncio.wait_for(future, 2)
        finally:
            # Release the worker even if an earlier assertion fails.
            if not future.done():
                async with access.mission_launch(recovery=True):
                    pass
                await asyncio.wait_for(future, 2)


async def test_normal_mission_does_not_interrupt_mutating_api_work():
    import asyncio

    access = ApiMavsdkAccess()
    started = asyncio.Event()
    release = asyncio.Event()

    async def api_job():
        started.set()
        await release.wait()
        return "mutation receipt"

    task = asyncio.create_task(access.run(api_job))
    try:
        await started.wait()
        with pytest.raises(ownership.MavsdkServerBusy, match="node API operation"):
            async with access.mission_launch(timeout=0):
                pytest.fail("A mission cannot claim the SDK during a mutation")
        assert not task.done()
    finally:
        release.set()
        assert await task == "mutation receipt"


def test_scheduler_grant_names_exact_controller_and_sdk_child(monkeypatch):
    sender = ownership.LeaderServerGrant(os.getppid(), 100, 8, 200, 9, 300)
    fd = sender.to_fd()
    monkeypatch.setenv(ownership.BORROW_SERVER_ENV, str(fd))
    assert ownership.LeaderServerGrant.from_env() == sender


async def test_empty_vehicle_connection_never_passes():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    async def states():
        if False:
            yield

    drone = SimpleNamespace(connect=AsyncMock(), core=SimpleNamespace(connection_state=states))
    with pytest.raises(RuntimeError, match="ended before PX4"):
        await ownership.connect_to_owned_vehicle(drone, Mock(), 14540, {}, timeout=0.1)


async def test_delayed_grpc_start_is_bounded():
    import asyncio
    from types import SimpleNamespace

    async def stalled(**_kwargs):
        await asyncio.Future()

    drone = SimpleNamespace(connect=stalled)
    with pytest.raises(TimeoutError):
        await ownership.connect_to_owned_vehicle(drone, Mock(), 14540, {}, timeout=0.02)


@pytest.mark.parametrize("module_name", ["drone_show", "swarm_trajectory_mission"])
@pytest.mark.parametrize("expected_id", [42, 43])
async def test_mission_entry_checks_explicit_mavlink_id_from_local_identity(monkeypatch, module_name, expected_id):
    from importlib import import_module
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    module = import_module(module_name)
    async def states():
        yield SimpleNamespace(is_connected=True)

    async def heartbeat(name):
        assert name == "HEARTBEAT"
        yield SimpleNamespace(system_id=42, component_id=1, fields_json='{"autopilot": 12}')

    drone = SimpleNamespace(connect=AsyncMock(), core=SimpleNamespace(connection_state=states),
                            mavlink_direct=SimpleNamespace(message=heartbeat))
    monkeypatch.setattr(module, "NATIVE_CONTEXT", None)
    monkeypatch.setattr(module, "System", Mock(return_value=drone))
    monkeypatch.setattr(module.LEDController, "get_instance", Mock())
    monkeypatch.setattr(module.ConfigLoader, "get_hw_id", lambda: 1)
    read = Mock(return_value={"mav_sys_id": expected_id})
    monkeypatch.setattr(module.ConfigLoader, "read_config", read)
    setup = module.initial_setup_and_connection.retry_with(wait=lambda _: 0, stop=lambda state: state.attempt_number >= 2)
    if expected_id == 42:
        assert await setup(Mock()) is drone
    else:
        with pytest.raises(ownership.MavsdkOwnershipLost, match="different PX4 system"):
            await setup(Mock())
    read.assert_called_once_with(1)
