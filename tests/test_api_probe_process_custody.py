"""Temporary API SDK helpers remain owned through failed startup and cleanup."""
import asyncio
import subprocess
import sys
import threading

import pytest


@pytest.fixture
def inert_probe(api_server, tmp_path, monkeypatch):
    ready = tmp_path / 'helper-ready'
    helper = tmp_path / 'inert-mavsdk-server'
    helper.write_text('#!' + sys.executable + '\nimport os,time\nfrom pathlib import Path\n'
                      + f'target=Path({str(ready)!r})\n'
                      + 'staged=target.with_suffix(".tmp")\nstaged.write_text(str(os.getpid()))\n'
                      + 'os.replace(staged,target)\ntime.sleep(20)\n')
    helper.chmod(0o700)
    monkeypatch.setattr(api_server, '_port_is_open', lambda _: False)
    monkeypatch.setattr(api_server, '_find_mavsdk_server_binary', lambda: str(helper))
    monkeypatch.setattr(api_server.params, 'LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC', 1.0)
    processes = []
    popen = subprocess.Popen
    def observe_spawn(*args, **kwargs):
        child = popen(*args, **kwargs)
        processes.append(child)
        return child
    monkeypatch.setattr('src.drone_api_server.subprocess.Popen', observe_spawn)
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
async def test_failed_probe_startup_reaps_its_actual_helper(inert_probe, interruption):
    api, ready, processes = inert_probe
    task = asyncio.create_task(api._ensure_live_probe_server(1, 1))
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


async def test_repeated_cancel_cannot_abandon_probe_cleanup_worker(inert_probe, monkeypatch):
    api, ready, processes = inert_probe
    monkeypatch.setattr(api.params, 'LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC', 3)
    entered, release = threading.Event(), threading.Event()
    close = api._stop_live_probe_server
    def held_close(process):
        entered.set()
        assert release.wait(5)
        close(process)
    monkeypatch.setattr(api, '_stop_live_probe_server', held_close)
    task = asyncio.create_task(api._ensure_live_probe_server(1, 1))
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


async def test_reused_probe_port_does_not_claim_a_child(inert_probe, monkeypatch):
    api, _, processes = inert_probe
    monkeypatch.setattr(api, '_port_is_open', lambda _: True)
    assert await api._ensure_live_probe_server(1, 1) == (None, False)
    assert not processes and not api.native_helper_spawn_attempted


async def test_ready_probe_hands_live_child_to_caller_before_owned_close(inert_probe, monkeypatch, unused_tcp_port):
    api, ready, processes = inert_probe
    helper = ready.with_name('listening-helper')
    helper.write_text('#!' + sys.executable + '\nimport socket,sys,time\n'
                      + 'with socket.socket() as server:\n'
                      + ' server.bind(("127.0.0.1",int(sys.argv[2]))); server.listen()\n'
                      + ' time.sleep(20)\n')
    helper.chmod(0o700)
    monkeypatch.setattr(api, '_port_is_open', type(api)._port_is_open)
    monkeypatch.setattr(api, '_find_mavsdk_server_binary', lambda: str(helper))
    monkeypatch.setattr(api.params, 'LIVE_ARMABILITY_PROBE_CONNECT_TIMEOUT_SEC', 3)
    child, started = await api._ensure_live_probe_server(unused_tcp_port, 1)
    assert started and child is processes[0] and child.poll() is None
    assert api._port_is_open(unused_tcp_port)
    await api._close_live_probe_server(child)
    assert child.returncode is not None and not api._port_is_open(unused_tcp_port)
