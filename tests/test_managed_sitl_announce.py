"""Managed simulators retry canonical enrollment without another polling owner."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import subprocess
import sys
import threading
from uuid import uuid4

import pytest

from src.project_data import companion_announce


@pytest.fixture
def station(tmp_path, monkeypatch):
    state = {'posts': [], 'code': 503}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            state['posts'].append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
            self.send_response(state['code']); self.end_headers(); self.wfile.write(b'{"accepted":true}')
        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    identity = {'runtime_mode': 'sitl', 'hw_id': 3, 'node_uuid': str(uuid4())}
    manifest = tmp_path / 'identity.json'; manifest.write_text(json.dumps(identity))
    token = tmp_path / 'token'; token.write_text('fixture-drone-token')
    monkeypatch.setenv('MDS_CONTAINER_LAUNCH_FILE', '/run/mds-container/launch.json')
    monkeypatch.setenv('MDS_NODE_IDENTITY_FILE', str(manifest))
    monkeypatch.setenv('MDS_LOCAL_ENV_FILE', str(tmp_path / 'empty.env'))
    monkeypatch.setenv('MDS_GCS_API_BASE_URL', f'http://127.0.0.1:{server.server_port}')
    monkeypatch.setenv('MDS_GCS_API_TOKEN_FILE', str(token))
    yield state, identity
    server.shutdown(); server.server_close(); thread.join()


async def test_real_canonical_announce_retries_once_due_then_stops_after_success(station, monkeypatch):
    state, identity = station
    clock = [10.0]
    monkeypatch.setattr(companion_announce, 'monotonic', lambda: clock[0])
    announce = companion_announce.ManagedSITLAnnounce.from_environment(identity)
    assert announce.status == 'pending'
    await announce.attempt()
    assert announce.status == 'retrying' and len(state['posts']) == 1
    await announce.attempt()
    assert len(state['posts']) == 1
    state['code'] = 200; clock[0] += 31
    await announce.attempt()
    assert announce.status == 'announced' and len(state['posts']) == 2
    for path, headers, body in state['posts']:
        assert path == '/api/v1/fleet/candidates/announce'
        assert headers['Authorization'] == 'Bearer fixture-drone-token'
        assert all(body[key] == value for key, value in identity.items())
    clock[0] += 100
    await announce.attempt()
    assert len(state['posts']) == 2


@pytest.mark.parametrize('mode,managed', [('real', True), ('sitl', False)])
def test_physical_and_unmanaged_entries_keep_their_existing_enrollment(monkeypatch, mode, managed):
    if managed:
        monkeypatch.setenv('MDS_CONTAINER_LAUNCH_FILE', '/run/mds-container/launch.json')
    else:
        monkeypatch.delenv('MDS_CONTAINER_LAUNCH_FILE', raising=False)
    assert companion_announce.ManagedSITLAnnounce.from_environment({'runtime_mode': mode}) is None


async def test_repeated_cancellation_keeps_helper_worker_owned_until_completion(station, monkeypatch):
    _, identity = station
    started, release, ended = threading.Event(), threading.Event(), threading.Event()
    def run(self):
        started.set(); release.wait(2); ended.set(); return False
    monkeypatch.setattr(companion_announce.ManagedSITLAnnounce, '_run', run)
    announce = companion_announce.ManagedSITLAnnounce.from_environment(identity)
    task = asyncio.create_task(announce.attempt())
    assert await asyncio.to_thread(started.wait, 1)
    task.cancel(); await asyncio.sleep(.01); task.cancel(); await asyncio.sleep(.01)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ended.is_set() and announce.status == 'pending'


async def test_hung_helper_is_killed_and_reaped_before_retry(station, monkeypatch):
    _, identity = station
    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)
    monkeypatch.setattr(companion_announce.subprocess, 'Popen', lambda *args, **kwargs: process)
    monkeypatch.setattr(companion_announce, '_HELPER_TIMEOUT_SEC', .05)
    announce = companion_announce.ManagedSITLAnnounce.from_environment(identity)
    try:
        await announce.attempt()
        assert process.returncode == -9
        assert announce.status == 'retrying'
    finally:
        if process.poll() is None:
            process.kill(); process.wait()


async def test_existing_runtime_poll_owns_announcement_and_withdraws_only_after_worker_finishes(tmp_path, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    from src.project_data.native_admission import NativeWorkAdmission
    from unittest.mock import AsyncMock, Mock
    identity = {'runtime_mode': 'sitl'}
    announcement = companion_announce.ManagedSITLAnnounce()
    started, release, ended = threading.Event(), threading.Event(), threading.Event()
    def run():
        started.set(); release.wait(2); ended.set(); return False
    monkeypatch.setattr(announcement, '_run', run)
    monkeypatch.setattr(companion_announce.ManagedSITLAnnounce, 'from_environment', lambda _: announcement)
    runtime = CompanionRuntime(None, identity=identity, process_boot_id=str(uuid4()))
    runtime._entered = True
    # Keep the pull-owner contract: shutdown clears its real admission lock.
    runtime._pull = Mock(aclose=AsyncMock(), admission=NativeWorkAdmission(str(uuid4())))
    runtime.heartbeat = Mock()
    runtime.refresh = AsyncMock()
    polling = asyncio.create_task(runtime.poll(asyncio.Event(), interval=.1))
    assert await asyncio.to_thread(started.wait, 1)
    closing = asyncio.create_task(runtime.aclose())
    await asyncio.sleep(.02)
    assert not closing.done()
    runtime.heartbeat.stop.assert_not_called()
    release.set(); await closing
    assert ended.is_set() and polling.cancelled()
    runtime.refresh.assert_not_awaited()
    runtime.heartbeat.stop.assert_called_once()
