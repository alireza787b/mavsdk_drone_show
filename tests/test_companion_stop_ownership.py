"""Closing a managed owner waits for its heartbeat thread without blocking the loop."""
import asyncio
import threading
from uuid import uuid4

import pytest
from tests.test_companion_configuration_pull import setup, endpoint  # noqa: F401


@pytest.mark.parametrize('close_mode', ['normal', 'cancel', 'repeated_cancel', 'overlap'])
async def test_close_drains_slow_presence_before_releasing_native_owner(setup, monkeypatch, close_mode):
    from src.heartbeat_sender import HeartbeatSender
    from src.project_data.companion_runtime import CompanionRuntime
    from src.project_data.companion_pull import CompanionConfigurationPull
    paths, identity, state = setup
    cancel_close = close_mode in {'cancel', 'repeated_cancel'}
    overlapping = None
    monkeypatch.setattr('src.heartbeat_sender.Params.runtime_mode', 'real')
    entered, release = threading.Event(), threading.Event()
    def network(self):
        entered.set()
        assert release.wait(5)
        return {}
    monkeypatch.setattr(HeartbeatSender, '_get_network_info', network)
    monkeypatch.setattr(HeartbeatSender, '_get_netbird_ip', lambda self: None)
    monkeypatch.setattr('src.heartbeat_sender.netifaces.interfaces', lambda: [])
    runtime = await CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())).__aenter__()
    assert await asyncio.to_thread(entered.wait, 2)
    await runtime.refresh()
    assert runtime._pull.selected_context() is not None
    closing = asyncio.create_task(runtime.aclose())
    try:
        # The previous stop() timed out after two seconds, then falsely released the cache owner.
        await asyncio.sleep(2.1)
        assert not closing.done()
        with pytest.raises(RuntimeError, match='already running'):
            await CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=str(uuid4()))
        if close_mode == 'overlap':
            overlapping = asyncio.create_task(runtime.aclose())
            await asyncio.sleep(.02)
            assert not overlapping.done()
        if cancel_close:
            closing.cancel()
            await asyncio.sleep(.02)
            assert not closing.done()
            if close_mode == 'repeated_cancel':
                closing.cancel()
                await asyncio.sleep(.02)
                assert not closing.done()
    finally:
        release.set()
        if cancel_close:
            with pytest.raises(asyncio.CancelledError):
                await closing
        else:
            await closing
        if overlapping is not None:
            await overlapping
        if runtime.heartbeat.thread.is_alive():
            await asyncio.to_thread(runtime.heartbeat.thread.join, 2)
    assert not runtime.heartbeat.thread.is_alive()
    assert not any(event['path'] == '/api/v1/fleet/heartbeats' for event in state['seen'])
    async with await CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=str(uuid4())):
        pass


async def test_cancelled_close_preserves_cancellation_after_poll_storage_drains(setup, monkeypatch):
    import json
    from unittest.mock import Mock
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, state = setup
    state['headers']['ETag'] = '"configuration:' + json.loads(state['body'])['intent_id'] + '"'
    monkeypatch.setattr('src.project_data.companion_runtime.HeartbeatSender', lambda **kwargs: Mock())
    runtime = await CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())).__aenter__()
    await runtime.refresh()
    entered, release = threading.Event(), threading.Event()
    original = runtime._pull._verify_selected
    def slow_verification():
        entered.set()
        assert release.wait(5)
        return original()
    monkeypatch.setattr(runtime._pull, '_verify_selected', slow_verification)
    state['status'], state['body'] = 304, b''
    polling = asyncio.create_task(runtime.poll(asyncio.Event(), interval=60))
    assert await asyncio.to_thread(entered.wait, 2)
    closing = asyncio.create_task(runtime.aclose())
    try:
        await asyncio.sleep(.02)
        closing.cancel()
        await asyncio.sleep(.02)
        assert not closing.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
        with pytest.raises(asyncio.CancelledError):
            await polling
