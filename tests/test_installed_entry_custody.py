"""Installed run ownership persists across shutdown, partial startup and crash."""
import asyncio
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import threading
from uuid import uuid4

import pytest
from src.project_data.companion_commands import prepare_command_storage
from src.project_data.native_run import RunCustody
from src.node_command_history import NodeCommandHistory
from tests.test_installed_companion_entry import installed_process, listening, failure_log
from tests.test_companion_configuration_pull import setup, endpoint, projection


def prepared(setup):
    paths, identity, _ = setup
    code = Path(__file__).resolve().parents[1]
    assignment = prepare_command_storage(paths, identity=identity, code_root=code, environ={}, fresh=True, stopped=True)
    history = NodeCommandHistory(identity['hw_id'], path=assignment.with_name(f"node-command-{identity['hw_id']}.sqlite3"), require_existing=True)
    return history, RunCustody(history)


async def wait_api(child, api, output):
    async with asyncio.timeout(5):
        while not listening(api):
            assert child.poll() is None, failure_log(output)
            await asyncio.sleep(.02)


async def wait_identity(child, station, output, state=None):
    async with asyncio.timeout(5):
        while not any((snapshot := request.get('body', {}).get('network_info', {}).get('native_lifecycle'))
                      and (state is None or snapshot['state'] == state) for request in station['seen']):
            assert child.poll() is None, failure_log(output)
            await asyncio.sleep(.02)


async def test_idle_native_shutdown_marks_exact_generation_clean_before_restarting(setup, tmp_path):
    history, custody = prepared(setup)
    generations = []
    for _ in range(2):
        setup[2]['seen'].clear()
        with installed_process(setup, tmp_path, prepare_storage=False) as (child, api, output):
            await wait_api(child, api, output)
            await wait_identity(child, setup[2], output, 'active')
            state = custody.status()
            assert state['state'] == 'active'
            generations.append(state['generation'])
            child.terminate()
            assert await asyncio.to_thread(child.wait, 8) == 0, failure_log(output)
        state = custody.status()
        assert state['state'] == 'clean' and state['generation'] == generations[-1]
    assert generations[0] != generations[1]


async def test_missing_provisioned_row_remains_visible_without_opening_native_api(setup, tmp_path):
    paths, _, station = setup
    history, custody = prepared(setup)
    history.reserve('consumed-before-loss', 'fingerprint-before-loss')
    with sqlite3.connect(history.path) as db:
        db.execute('DELETE FROM native_run')
    with installed_process(setup, tmp_path, prepare_storage=False) as (child, api, output):
        await wait_identity(child, station, output, 'recovery_required')
        assert not listening(api)
        assert all(row['body']['pos_id'] == 0 for row in station['seen'] if 'body' in row)
        child.terminate()
        assert await asyncio.to_thread(child.wait, 8) == 0
    with sqlite3.connect(history.path) as db:
        assert db.execute('SELECT * FROM native_run').fetchone() is None
        assert db.execute('PRAGMA user_version').fetchone()[0] == 1
    assert history.get('consumed-before-loss')['fingerprint'] == 'fingerprint-before-loss'


async def test_partial_native_failure_keeps_claim_active_and_drains_ports(setup, tmp_path):
    history, custody = prepared(setup)
    with installed_process(setup, tmp_path, occupied_mav=True, prepare_storage=False) as (child, api, output):
        assert await asyncio.to_thread(child.wait, 8) == 1
        assert not listening(api)
    assert custody.status()['state'] == 'active'


async def test_unassigned_exit_leaves_prior_record_unchanged(setup, tmp_path):
    history, custody = prepared(setup)
    before = custody.status()
    setup[2]['status'] = 404
    with installed_process(setup, tmp_path, prepare_storage=False) as (child, api, output):
        await wait_identity(child, setup[2], output)
        assert not listening(api) and custody.status() == before
        child.terminate()
        assert await asyncio.to_thread(child.wait, 8) == 0
    assert custody.status() == before


async def test_signal_before_claim_preserves_clean_record_without_native_admission(setup, tmp_path):
    _, custody = prepared(setup)
    before = custody.status()
    hook = '''
import asyncio, os, signal
from src.project_data.companion_runtime import CompanionRuntime
original_wait=CompanionRuntime.wait_configuration
async def stop_at_selection(self):
    result=await original_wait(self)
    os.kill(os.getpid(),signal.SIGTERM)
    await asyncio.sleep(.01)
    return result
CompanionRuntime.wait_configuration=stop_at_selection
'''
    with installed_process(setup, tmp_path, prepare_storage=False, before_entry=hook) as (child, api, output):
        assert await asyncio.to_thread(child.wait, 8) == 0, failure_log(output)
        assert not listening(api)
    assert custody.status() == before


async def test_signal_while_claim_worker_waits_preserves_prior_record(setup, tmp_path):
    _, custody = prepared(setup)
    before = custody.status()
    hook = '''
import asyncio, os, signal, threading
import src.companion_service as service
delivered=threading.Event()
register=asyncio.SelectorEventLoop.add_signal_handler
def observe_signal(self,signum,callback,*args):
    def observed():
        callback(*args)
        delivered.set()
    register(self,signum,observed)
asyncio.SelectorEventLoop.add_signal_handler=observe_signal
original_claim=service._claim_native
def signal_before_claim(*args):
    os.kill(os.getpid(),signal.SIGTERM)
    assert delivered.wait(2)
    return original_claim(*args)
service._claim_native=signal_before_claim
'''
    with installed_process(setup, tmp_path, prepare_storage=False, before_entry=hook) as (child, api, output):
        assert await asyncio.to_thread(child.wait, 8) == 0, failure_log(output)
        assert not listening(api)
    assert custody.status() == before


async def test_blob_active_generation_remains_visible_in_recovery(setup, tmp_path):
    history, _ = prepared(setup)
    with sqlite3.connect(history.path) as db:
        db.execute("UPDATE native_run SET state='active',generation=x'0102'")
    with installed_process(setup, tmp_path, prepare_storage=False) as (child, api, output):
        await wait_identity(child, setup[2], output, 'recovery_required')
        assert not listening(api)
        child.terminate()
        assert await asyncio.to_thread(child.wait, 8) == 0, failure_log(output)
    with sqlite3.connect(history.path) as db:
        assert db.execute('SELECT generation,state FROM native_run').fetchone() == (b'\x01\x02', 'active')


async def test_claim_precedes_native_listener_and_retains_exclusive_pull_owner(setup, tmp_path):
    from src.project_data.companion_pull import CompanionConfigurationPull
    _, custody = prepared(setup)
    ready, release = tmp_path / 'claimed', tmp_path / 'release'
    hook = f'''
import time
from pathlib import Path
import src.companion_service as service
original_claim=service._claim_native
def held_claim(*args):
    result=original_claim(*args)
    Path({str(ready)!r}).touch()
    deadline=time.monotonic()+5
    while not Path({str(release)!r}).exists() and time.monotonic()<deadline:
        time.sleep(.01)
    return result
service._claim_native=held_claim
'''
    with installed_process(setup, tmp_path, prepare_storage=False, before_entry=hook) as (child, api, output):
        try:
            async with asyncio.timeout(5):
                while not ready.exists():
                    assert child.poll() is None, failure_log(output)
                    await asyncio.sleep(.01)
            assert custody.status()['state'] == 'active' and not listening(api)
            with pytest.raises(RuntimeError, match='owner|running'):
                await CompanionConfigurationPull.create(setup[0], identity=setup[1], process_boot_id=str(uuid4()))
        finally:
            release.touch()
        await wait_identity(child, setup[2], output, 'active')
        child.terminate()
        assert await asyncio.to_thread(child.wait, 8) == 0, failure_log(output)
    assert custody.status()['state'] == 'clean'


async def test_completed_child_does_not_fabricate_complete_descendant_coverage(setup, tmp_path):
    _, custody = prepared(setup)
    hook = '''
import asyncio, subprocess
import coordinator
def inert_child_then_stop(**kwargs):
    async def spawn():
        child, cancelled=await coordinator.drone_setup._spawn_mission_process(
            [sys.executable,'-c','pass'],dict(start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL))
        assert cancelled is None
        assert await child.wait()==0
    asyncio.run(spawn())
coordinator.main_loop=inert_child_then_stop
'''
    with installed_process(setup, tmp_path, prepare_storage=False, before_entry=hook) as (child, api, output):
        # A native loop returning before its owner stops is deliberately an error.
        assert await asyncio.to_thread(child.wait, 8) == 1, failure_log(output)
        assert not listening(api)
    assert custody.status()['state'] == 'active'


async def test_cancelled_claim_drains_storage_before_releasing_installation_lock(setup, monkeypatch):
    import src.companion_service as service
    from src.project_data.companion_pull import CompanionConfigurationPull
    # This in-process companion, like installed_process, has no service identity of its own.
    monkeypatch.delenv('INVOCATION_ID', raising=False)
    _, custody = prepared(setup)
    monkeypatch.setenv('MDS_DATA_ROOT', str(setup[0].root))
    monkeypatch.setenv('MDS_SWARM_RUNTIME_ASSIGNMENT_PATH', str(custody.history.path.with_name('smart_swarm_assignment.json')))
    monkeypatch.setattr(service.Params, 'runtime_mode', 'real')
    entered, release = threading.Event(), threading.Event()
    original = service._claim_native
    def held_claim(*args):
        result = original(*args)
        entered.set()
        assert release.wait(5)
        return result
    monkeypatch.setattr(service, '_claim_native', held_claim)
    task = asyncio.create_task(service.run_installed(asyncio.Event()))
    try:
        async with asyncio.timeout(3):
            while not entered.is_set():
                assert not task.done()
                await asyncio.sleep(.01)
        task.cancel()
        await asyncio.sleep(.02)
        task.cancel()
        await asyncio.sleep(.02)
        assert not task.done()
        with pytest.raises(RuntimeError, match='owner|running'):
            await CompanionConfigurationPull.create(setup[0], identity=setup[1], process_boot_id=str(uuid4()))
    finally:
        release.set()
        if not task.done():
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert custody.status()['state'] == 'active'


async def test_api_sdk_spawn_also_prevents_false_clean_custody(setup, tmp_path, unused_udp_port):
    _, custody = prepared(setup)
    probe = tmp_path / 'inert-sdk-helper'
    # Keep the interpreter alive until the SDK verifies executable identity.
    probe.write_text('#!/bin/sh\nexec sleep 30\n')
    probe.chmod(0o700)
    hook = f'''
import asyncio, socket
import coordinator
def inert_probe_then_stop(**kwargs):
    api=coordinator.api_server
    api._find_mavsdk_server_binary=lambda: {str(probe)!r}
    with socket.socket() as vacant:
        vacant.bind(('127.0.0.1',0))
        grpc_port=vacant.getsockname()[1]
    try:
        asyncio.run(api._ensure_live_probe_server(grpc_port,{unused_udp_port}))
    except RuntimeError as error:
        assert 'executable does not match' in str(error)
        assert api.native_helper_spawn_attempted and not api._unreaped_probe_helpers
        print('Rejected and reaped inert SDK helper', flush=True)
    else:
        raise AssertionError('inert helper unexpectedly became a server')
coordinator.main_loop=inert_probe_then_stop
'''
    with installed_process(setup, tmp_path, prepare_storage=False, before_entry=hook) as (child, api, output):
        assert await asyncio.to_thread(child.wait, 8) == 1, failure_log(output)
        assert 'Rejected and reaped inert SDK helper' in failure_log(output)
        assert not listening(api)
    assert custody.status()['state'] == 'active'


async def test_actual_crash_and_live_detached_helper_block_two_successors(setup, tmp_path):
    history, custody = prepared(setup)
    history.reserve('old-consumed', 'old-fingerprint')
    ready = tmp_path / 'helper-ready.json'
    launches = tmp_path / 'controller-launches'
    helper_source = '''
import json, os, signal, socket
from pathlib import Path
signal.signal(signal.SIGTERM,signal.SIG_IGN)
with socket.socket() as server:
 server.bind(('127.0.0.1',0)); server.listen()
 target=Path(REPLACE)
 staged=target.with_suffix('.tmp')
 staged.write_text(json.dumps({'pid':os.getpid(),'port':server.getsockname()[1]}))
 os.replace(staged,target)
 while True:
  client,_=server.accept()
  with client: client.sendall(client.recv(128))
'''.replace('REPLACE', repr(str(ready)))
    controller_source = f'''
import subprocess, sys, time
from pathlib import Path
with Path({str(launches)!r}).open('a') as output: output.write('controller\\n')
subprocess.Popen([sys.executable,'-c',{helper_source!r}],start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
deadline=time.monotonic()+3
while not Path({str(ready)!r}).exists():
    assert time.monotonic()<deadline
    time.sleep(.01)
'''
    hook = f'''
import os, signal, subprocess
from src.drone_setup import DroneSetup
original_setup=DroneSetup.__init__
def crash_during_setup(self,*args,**kwargs):
    original_setup(self,*args,**kwargs)
    controller=subprocess.Popen([sys.executable,'-c',{controller_source!r}],start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    assert controller.wait(4)==0
    os.kill(os.getpid(),signal.SIGKILL)
DroneSetup.__init__=crash_during_setup
'''
    helper = None
    try:
        with installed_process(setup, tmp_path, prepare_storage=False, before_entry=hook) as (child, api, output):
            assert await asyncio.to_thread(child.wait, 8) == -signal.SIGKILL
        async with asyncio.timeout(3):
            while not ready.exists():
                await asyncio.sleep(.02)
        helper = json.loads(ready.read_text())
        before = custody.status()
        assert before['state'] == 'active'
        for _ in range(2):
            setup[2]['seen'].clear()
            with installed_process(setup, tmp_path, prepare_storage=False) as (child, api, output):
                await wait_identity(child, setup[2], output, 'recovery_required')
                nonce = str(uuid4()).encode()
                with socket.create_connection(('127.0.0.1', helper['port']), timeout=1) as check:
                    check.sendall(nonce)
                    assert check.recv(128) == nonce
                assert not listening(api)
                assert all(row['body']['pos_id'] == 0 for row in setup[2]['seen'] if 'body' in row)
                assert custody.status() == before
                assert launches.read_text().splitlines() == ['controller']
                setup[2]['body'] = json.dumps({'intent_id': str(uuid4()), 'projection': projection(2).model_dump(),
                                             'operational_adoption': False}).encode()
                async with asyncio.timeout(3):
                    while True:
                        with sqlite3.connect(setup[0].mode_root / 'node/config-cache.sqlite3') as cache:
                            selected = cache.execute('SELECT selected_revision FROM cache_context').fetchone()[0]
                        if selected == 2:
                            break
                        await asyncio.sleep(.02)
                assert not listening(api) and custody.status() == before
                child.terminate()
                assert await asyncio.to_thread(child.wait, 8) == 0
            assert custody.status() == before
            assert history.get('old-consumed')['fingerprint'] == 'old-fingerprint'
    finally:
        if helper is None and ready.exists():
            helper = json.loads(ready.read_text())
        if helper is not None:
            try:
                os.killpg(helper['pid'], signal.SIGKILL)
            except ProcessLookupError:
                pass
            async with asyncio.timeout(3):
                while listening(helper['port']):
                    await asyncio.sleep(.02)
            async with asyncio.timeout(3):
                while True:
                    try:
                        state = Path(f"/proc/{helper['pid']}/stat").read_text().rsplit(')', 1)[1].split()[0]
                    except FileNotFoundError:
                        break
                    if state == 'Z':
                        break
                    await asyncio.sleep(.02)
