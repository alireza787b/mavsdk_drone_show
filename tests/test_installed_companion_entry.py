"""Installed startup owns presence before native construction and listener entry."""
import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from unittest.mock import Mock
from uuid import uuid4

import pytest

from tests.test_companion_configuration_pull import endpoint, setup, projection
from tests.helpers.companion_process import unmanaged_environment


async def test_wait_for_selection_uses_single_native_poll_owner(setup, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    monkeypatch.setattr('src.project_data.companion_runtime.HeartbeatSender', lambda **_: Mock())
    monkeypatch.setattr('src.drone_config.Params.runtime_mode', 'real')
    paths, identity, state = setup
    state['status'] = 404
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        stop = asyncio.Event()
        poll = asyncio.create_task(runtime.poll(stop, interval=.01))
        waiting = None
        try:
            waiting = asyncio.create_task(runtime.wait_configuration())
            async with asyncio.timeout(2):
                while not state['seen']:
                    await asyncio.sleep(.005)
            assert not waiting.done()
            state['status'] = 200
            config = await asyncio.wait_for(waiting, 2)
            assert config.pos_id == 8 and runtime.configuration() is config
        finally:
            stop.set()
            if waiting is not None:
                waiting.cancel()
                await asyncio.gather(waiting, return_exceptions=True)
            await poll


def port(kind):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def listening(number):
    with socket.socket() as sock:
        sock.settimeout(.05)
        return sock.connect_ex(('127.0.0.1', number)) == 0


@contextmanager
def installed_process(setup, tmp_path, *, occupied_mav=False, occupied_api=False, default_logs=False, legacy_log=None,
                      prepare_storage=True, before_entry="", configure_exec=False):
    paths, identity, _ = setup
    if prepare_storage and paths.mode_root.resolve() == paths.mode_root and not (paths.mode_root / 'node').is_symlink():
        from src.project_data.companion_commands import prepare_command_storage
        prepare_command_storage(paths, identity=identity, code_root=Path(__file__).resolve().parents[1],
            environ={}, fresh=True, stopped=True)
    code = Path(__file__).resolve().parents[1]
    api_port, mav_port = port(socket.SOCK_STREAM), port(socket.SOCK_DGRAM)
    occupied = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if occupied_mav:
        occupied.bind(('127.0.0.1', mav_port))
    api_blocker = socket.socket()
    if occupied_api:
        api_blocker.bind(('127.0.0.1', api_port))
    environment = {**os.environ, 'MDS_DATA_ROOT': str(paths.root),
        'MDS_DRONE_API_PORT': str(api_port), 'MDS_LOG_DIR': str(tmp_path / 'installed-logs')}
    if default_logs:
        environment.pop('MDS_LOG_DIR', None)
        environment.pop('DRONE_LOG_FILE', None)
    if legacy_log is not None:
        environment['DRONE_LOG_FILE'] = str(legacy_log)
    # Private no-FC rehearsal: disjoint native ports and no host clock/hardware work.
    program = f'''
import sys, runpy
sys.path.insert(0, {str(code)!r})
from src.params import Params
Params.online_sync_time = False
Params.auto_detection_enabled = False
Params.enable_connectivity_check = False
Params.local_mavlink_port = {mav_port}
Params.LOCAL_MAVLINK_TIMEOUT_SEC = 1
Params.heartbeat_interval = .05
from src.heartbeat_sender import HeartbeatSender
# These entry tests exercise local presence, not the host's VPN/RF discovery.
HeartbeatSender._get_netbird_ip = lambda self: None
HeartbeatSender._get_network_info = lambda self: {{}}
from src.drone_config.config_loader import ConfigLoader
def forbidden(*args, **kwargs):
    raise AssertionError('legacy checkout configuration was read')
ConfigLoader.read_file = forbidden
{before_entry}
'''
    launcher = str(code / 'tools/run_companion.py')
    if configure_exec:
        (tmp_path / 'sitecustomize.py').write_text(program)
        environment["PYTHONPATH"] = str(tmp_path)
        arguments = [sys.executable, launcher]
    else:
        arguments = [sys.executable, '-c', program + f'\nrunpy.run_path({launcher!r}, run_name="__main__")']
    with (tmp_path / 'installed-process.log').open('w+') as output:
        child = subprocess.Popen(arguments, cwd=tmp_path,
            env=unmanaged_environment(environment), stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            start_new_session=True)
        try:
            yield child, api_port, output
        except Exception as exc:
            exc.add_note('Companion process output:\n' + failure_log(output))
            raise
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(10)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait(2)
                pytest.fail('installed owner did not drain on termination')
            finally:
                occupied.close()
                api_blocker.close()
        assert not listening(api_port)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as successor:
            successor.bind(('127.0.0.1', mav_port))


def failure_log(output):
    output.flush()
    output.seek(0)
    return output.read()


async def test_installed_entry_waits_unassigned_then_starts_once_from_selection(setup, tmp_path, monkeypatch):
    paths, _, state = setup
    state['status'] = 404
    # A CI runner can itself be a systemd service. This fixture is an unmanaged
    # child, not that service's dedicated native entry.
    monkeypatch.setenv('INVOCATION_ID', '1' * 32)
    with installed_process(setup, tmp_path, before_entry="import os; assert 'INVOCATION_ID' not in os.environ") as (child, api, output):
        async with asyncio.timeout(7):
            while not any('body' in request for request in state['seen']):
                assert child.poll() is None, failure_log(output)
                await asyncio.sleep(.02)
        assert not listening(api)
        assert all(request['body']['pos_id'] == 0 for request in state['seen'] if 'body' in request)
        state['status'] = 200
        async with asyncio.timeout(7):
            while not listening(api):
                assert child.poll() is None
                await asyncio.sleep(.02)
        await asyncio.sleep(.1)
        assert paths.mode_root.joinpath('node/config-cache.sqlite3').exists()
        state['body'] = json.dumps({'intent_id': str(uuid4()), 'projection': projection(2).model_dump(),
                                    'operational_adoption': False}).encode()
        async with asyncio.timeout(4):
            while True:
                with sqlite3.connect(paths.mode_root / 'node/config-cache.sqlite3') as cache:
                    desired = cache.execute('SELECT selected_revision FROM cache_context').fetchone()[0]
                if desired == 2:
                    break
                await asyncio.sleep(.02)
        import urllib.request
        with urllib.request.urlopen(f'http://127.0.0.1:{api}/api/v1/drone/state', timeout=1) as response:
            assert json.load(response)['pos_id'] == 8
        child.terminate()
        assert await asyncio.to_thread(child.wait, 7) == 0


async def test_installed_cache_starts_before_slow_station_fetch(setup, tmp_path):
    from src.project_data.companion_pull import CompanionConfigurationPull
    paths, identity, state = setup
    async with await CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=str(uuid4())) as pull:
        await pull.refresh()
    state.update(status=503, blocked=True, entered=threading.Event(), release=threading.Event())
    try:
        with installed_process(setup, tmp_path) as (child, api, _):
            started = time.monotonic()
            async with asyncio.timeout(2.5):
                while not listening(api):
                    assert child.poll() is None
                    await asyncio.sleep(.02)
            assert time.monotonic() - started < 2.5
            assert state['entered'].is_set() and not state['release'].is_set()
            state['release'].set()
            child.terminate()
            assert await asyncio.to_thread(child.wait, 7) == 0
    finally:
        state['release'].set()


@pytest.mark.parametrize('defect', ['missing_identity', 'broken_identity', 'wrong_mode', 'redirected_node',
                                  'orphan_journal', 'orphan_wal', 'orphan_shm'])
async def test_installed_entry_rejects_broken_inputs_without_checkout_fallback(setup, tmp_path, defect):
    paths, identity, state = setup
    manifest = Path(os.environ['MDS_NODE_IDENTITY_FILE'])
    if defect == 'missing_identity':
        manifest.unlink()
    elif defect == 'broken_identity':
        manifest.write_text('{broken')
    elif defect == 'wrong_mode':
        manifest.write_text(json.dumps({**identity, 'runtime_mode': 'sitl'}))
    elif defect == 'redirected_node':
        paths.mode_root.mkdir(parents=True)
        other = tmp_path / 'other-node'
        other.mkdir()
        (paths.mode_root / 'node').symlink_to(other, target_is_directory=True)
    else:
        node = paths.mode_root / 'node'
        node.mkdir(mode=0o700, parents=True)
        suffix = {'orphan_journal': '-journal', 'orphan_wal': '-wal', 'orphan_shm': '-shm'}[defect]
        sidecar = node / ('config-cache.sqlite3' + suffix)
        sidecar.write_bytes(b'preserve-recovery-evidence')
    with installed_process(setup, tmp_path) as (child, api, output):
        assert await asyncio.to_thread(child.wait, 5) != 0
        assert 'Installed companion startup failed' in failure_log(output)
        assert 'legacy checkout configuration was read' not in failure_log(output)
        assert not listening(api)
        assert state['seen'] == []
    if defect.startswith('orphan_'):
        assert sidecar.read_bytes() == b'preserve-recovery-evidence'
        assert not sidecar.with_name('config-cache.sqlite3').exists()


async def test_native_failure_exits_installed_owner_and_releases_cache(setup, tmp_path):
    from src.project_data.companion_pull import CompanionConfigurationPull
    paths, identity, _ = setup
    with installed_process(setup, tmp_path, occupied_mav=True) as (child, api, output):
        assert await asyncio.to_thread(child.wait, 7) == 1, failure_log(output)
        assert not listening(api)
        assert 'Native coordinator failed' in failure_log(output)
    async with await CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=str(uuid4())) as pull:
        assert pull.selected_context().revision == 1


async def test_native_join_cannot_be_abandoned_by_repeated_cancel():
    from src.companion_service import _finish_native
    entered, release, stop = threading.Event(), threading.Event(), threading.Event()
    def native():
        entered.set()
        release.wait(5)
    native_task = asyncio.create_task(asyncio.to_thread(native))
    assert await asyncio.to_thread(entered.wait, 1)
    closing = asyncio.create_task(_finish_native(native_task, stop))
    try:
        async with asyncio.timeout(1):
            while not stop.is_set():
                await asyncio.sleep(.005)
        for _ in range(2):
            closing.cancel()
            await asyncio.sleep(.02)
            assert not closing.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
        await native_task


async def test_installed_log_defaults_are_external_even_for_failed_start(setup, tmp_path):
    paths, _, _ = setup
    Path(os.environ['MDS_NODE_IDENTITY_FILE']).unlink()
    with installed_process(setup, tmp_path, default_logs=True) as (child, _, _):
        assert await asyncio.to_thread(child.wait, 5) == 1
    assert (paths.mode_root / 'logs').is_dir()
    assert not (tmp_path / 'logs').exists()


@pytest.mark.parametrize('redirect', ['mode', 'logs'])
async def test_default_logging_cannot_create_or_prune_redirected_storage(setup, tmp_path, monkeypatch, redirect):
    paths, _, _ = setup
    Path(os.environ['MDS_NODE_IDENTITY_FILE']).unlink()
    other = tmp_path / 'unrelated'
    destination = other / 'logs' if redirect == 'mode' else other
    destination.mkdir(parents=True)
    for name in ('s_20261212_100000', 's_20261212_110000'):
        (destination / (name + '.jsonl')).write_text('preserve\n')
    before = {item.relative_to(other): item.read_bytes() for item in other.rglob('*') if item.is_file()}
    paths.root.mkdir(parents=True)
    if redirect == 'mode':
        paths.mode_root.symlink_to(other, target_is_directory=True)
    else:
        paths.mode_root.mkdir()
        (paths.mode_root / 'logs').symlink_to(other, target_is_directory=True)
    monkeypatch.setenv('MDS_LOG_MAX_SESSIONS', '0')
    with installed_process(setup, tmp_path, default_logs=True) as (child, _, _):
        assert await asyncio.to_thread(child.wait, 5) == 1
    after = {item.relative_to(other): item.read_bytes() for item in other.rglob('*') if item.is_file()}
    assert after == before


async def test_explicit_legacy_log_destination_is_preserved(setup, tmp_path):
    paths, _, _ = setup
    Path(os.environ['MDS_NODE_IDENTITY_FILE']).unlink()
    legacy = tmp_path / 'previous-logs'
    with installed_process(setup, tmp_path, default_logs=True, legacy_log=legacy) as (child, _, _):
        assert await asyncio.to_thread(child.wait, 5) == 1
    assert legacy.is_dir() and list(legacy.glob('*.jsonl'))
    assert not (paths.mode_root / 'logs').exists()


@pytest.mark.parametrize('interruption', ['cancel_twice', 'stop'])
async def test_interrupted_storage_open_is_drained_before_installed_entry_finishes(setup, tmp_path, monkeypatch, interruption):
    from src.companion_service import run_installed
    from src.project_data.companion_pull import CompanionConfigurationPull
    from src.heartbeat_sender import HeartbeatSender
    paths, identity, state = setup
    monkeypatch.setenv('MDS_DATA_ROOT', str(paths.root))
    monkeypatch.setattr('src.drone_config.Params.runtime_mode', 'real')
    from src.project_data.companion_commands import prepare_command_storage
    monkeypatch.setenv('MDS_SWARM_RUNTIME_ASSIGNMENT_PATH',
                       str(paths.mode_root / 'node/commands/smart_swarm_assignment.json'))
    prepare_command_storage(paths, identity=identity, code_root=Path(__file__).resolve().parents[1],
        fresh=True, stopped=True)
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    instances, senders = [], []
    construct = CompanionConfigurationPull.__init__
    def held(instance, *args, **kwargs):
        construct(instance, *args, **kwargs)
        instances.append(instance)
        entered.set()
        try:
            assert release.wait(5)
        finally:
            finished.set()
    class ObservedSender(HeartbeatSender):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            senders.append(self)
    monkeypatch.setattr(CompanionConfigurationPull, '__init__', held)
    monkeypatch.setattr('src.project_data.companion_runtime.HeartbeatSender', ObservedSender)
    monkeypatch.setattr(HeartbeatSender, '_get_network_info', lambda self: {})
    monkeypatch.setattr(HeartbeatSender, '_get_netbird_ip', lambda self: None)
    monkeypatch.setattr('src.heartbeat_sender.netifaces.interfaces', lambda: [])
    stop = asyncio.Event()
    owner = asyncio.create_task(run_installed(stop))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        if interruption == 'stop':
            stop.set()
        else:
            for _ in range(2):
                owner.cancel()
                await asyncio.sleep(.02)
                assert not owner.done()
        release.set()
        if interruption == 'stop':
            await owner
        else:
            with pytest.raises(asyncio.CancelledError):
                await owner
        assert not [sender for sender in senders if sender.thread is not None]
        async with await CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=str(uuid4())):
            pass
        assert state['seen'] == []
    finally:
        release.set()
        stop.set()
        await asyncio.gather(owner, return_exceptions=True)
        await asyncio.to_thread(finished.wait, 3)
        for instance in instances:
            await instance.aclose()


async def test_storage_failure_does_not_prevent_local_presence_withdrawal(setup, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    from src.heartbeat_sender import HeartbeatSender
    paths, identity, state = setup
    monkeypatch.setattr('src.drone_config.Params.runtime_mode', 'real')
    monkeypatch.setattr(HeartbeatSender, 'start', lambda self: None)
    monkeypatch.setattr(HeartbeatSender, '_get_network_info', lambda self: {})
    monkeypatch.setattr(HeartbeatSender, '_get_netbird_ip', lambda self: None)
    monkeypatch.setattr('src.heartbeat_sender.netifaces.interfaces', lambda: [])
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        runtime.native_started(config)
        lock = paths.mode_root / 'node/pull-owner.lock'
        lock.unlink()
        lock.write_text('replacement')
        with pytest.raises((ValueError, RuntimeError)):
            await runtime.refresh()
        runtime.native_stopped(config)
        runtime.heartbeat.send_heartbeat()
        posts = [request['body'] for request in state['seen'] if 'body' in request]
        assert [post['pos_id'] for post in posts] == [0]
