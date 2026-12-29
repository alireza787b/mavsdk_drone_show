"""Temporary API SDK helpers remain owned through failed startup and cleanup."""
import asyncio
import socket
import subprocess
import sys
import threading

import pytest

from src import mavsdk_server_ownership as ownership


@pytest.fixture
def inert_probe(api_server, tmp_path, monkeypatch):
    api_server.drone_config.drone_setup = None
    ready = tmp_path / 'helper-ready'
    helper = tmp_path / 'inert-mavsdk-server'
    helper.write_text('#!' + sys.executable + '\nimport os,time\nfrom pathlib import Path\n'
                      + f'target=Path({str(ready)!r})\n'
                      + 'staged=target.with_suffix(".tmp")\nstaged.write_text(str(os.getpid()))\n'
                      + 'os.replace(staged,target)\ntime.sleep(20)\n')
    helper.chmod(0o700)
    monkeypatch.setattr(api_server, '_find_mavsdk_server_binary', lambda: str(helper))
    monkeypatch.setattr(api_server.params, 'LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC', 1.0)
    processes = []
    popen = subprocess.Popen
    def observe_spawn(*args, **kwargs):
        child = popen(*args, **kwargs)
        processes.append(child)
        return child
    monkeypatch.setattr(ownership.subprocess, "Popen", observe_spawn)
    identity = ownership._file_identity
    def fixture_identity(path):
        # The fake server is a Python script, so its process exe is the interpreter.
        return identity(sys.executable if path == helper else path)
    monkeypatch.setattr(ownership, "_file_identity", fixture_identity)
    try:
        yield api_server, ready, processes
    finally:
        for child in processes:
            if child.poll() is None:
                child.kill()
            child.wait(3)


async def wait_ready(task, ready):
    async with asyncio.timeout(3):
        while not ready.exists():
            assert not task.done()
            await asyncio.sleep(.005)


@pytest.mark.parametrize('interruption', ['cancel', 'timeout'])
async def test_failed_probe_startup_reaps_its_actual_helper(inert_probe, interruption, unused_tcp_port, unused_udp_port):
    api, ready, processes = inert_probe
    task = asyncio.create_task(api._ensure_live_probe_server(unused_tcp_port, unused_udp_port))
    try:
        await wait_ready(task, ready)
        if interruption == 'cancel':
            task.cancel()
        with pytest.raises(asyncio.CancelledError if interruption == 'cancel' else TimeoutError):
            await task
        assert len(processes) == 1 and processes[0].returncode is not None
        assert api.native_helper_spawn_attempted
        assert not api._unreaped_probe_helpers
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_repeated_cancel_cannot_abandon_probe_cleanup_worker(inert_probe, monkeypatch, unused_tcp_port, unused_udp_port):
    api, ready, processes = inert_probe
    monkeypatch.setattr(api.params, 'LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC', 3)
    entered, release = threading.Event(), threading.Event()
    close = api._stop_live_probe_server
    def held_close(process):
        entered.set()
        assert release.wait(5)
        close(process)
    monkeypatch.setattr(api, '_stop_live_probe_server', held_close)
    task = asyncio.create_task(api._ensure_live_probe_server(unused_tcp_port, unused_udp_port))
    try:
        await wait_ready(task, ready)
        task.cancel()
        async with asyncio.timeout(2):
            while not entered.is_set():
                assert not task.done(), 'startup cancellation skipped owned cleanup'
                await asyncio.sleep(.005)
        assert api._unreaped_probe_helpers == {processes[0]}
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(.01)
            assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert processes[0].returncode is not None
        assert not api._unreaped_probe_helpers and api.native_helper_spawn_attempted
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_existing_foreign_tcp_listener_refuses_probe_without_spawning(inert_probe, unused_udp_port):
    api, _, processes = inert_probe
    with socket.socket() as foreign:
        foreign.bind(("127.0.0.1", 0))
        foreign.listen()
        with pytest.raises(RuntimeError, match="MAVSDK.*in use"):
            await api._ensure_live_probe_server(foreign.getsockname()[1], unused_udp_port)
        assert foreign.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 1
    assert not processes and not api.native_helper_spawn_attempted
    assert not api._unreaped_probe_helpers


async def test_handover_fence_rejects_spawn_and_releases_port_claims(inert_probe, unused_tcp_port, unused_udp_port):
    api, _, processes = inert_probe
    with api._native_admission.lock:
        api._native_admission.fenced = True
    with pytest.raises(RuntimeError, match="handover in progress"):
        await api._ensure_live_probe_server(unused_tcp_port, unused_udp_port)
    assert not processes and not api.native_helper_spawn_attempted
    assert not api._unreaped_probe_helpers
    for kind, port in (("tcp", unused_tcp_port), ("udp", unused_udp_port)):
        with socket.socket(socket.AF_UNIX) as claim:
            claim.bind(f"\0mds-mavsdk-{kind}-{port}")


async def test_ready_probe_hands_live_child_to_caller_before_owned_close(
    inert_probe, monkeypatch, unused_tcp_port, unused_udp_port,
):
    api, ready, processes = inert_probe
    helper = ready.with_name("inert-mavsdk-server")
    helper.write_text('#!' + sys.executable + '\nimport socket,sys,time\n'
                      + 'with socket.socket() as server, socket.socket(type=socket.SOCK_DGRAM) as udp:\n'
                      + ' udp.bind(("0.0.0.0",int(sys.argv[3].rsplit(":",1)[1])))\n'
                      + ' server.bind(("127.0.0.1",int(sys.argv[2]))); server.listen()\n'
                      + ' time.sleep(20)\n')
    helper.chmod(0o700)
    monkeypatch.setattr(api, '_find_mavsdk_server_binary', lambda: str(helper))
    monkeypatch.setattr(api.params, 'LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC', 3)
    server, started = await api._ensure_live_probe_server(unused_tcp_port, unused_udp_port)
    assert started and server.process is processes[0] and server.poll() is None
    assert server.ready()
    await api._close_live_probe_server(server)
    assert server.process.returncode is not None
    assert not api._unreaped_probe_helpers and api.native_helper_spawn_attempted
    assert not ownership._endpoint_inodes("tcp", unused_tcp_port)
    assert not ownership._endpoint_inodes("udp", unused_udp_port)
