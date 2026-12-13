"""One lifecycle owns presence, native pulling and immutable startup inputs."""
import asyncio
import json
import threading
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from tests.test_companion_configuration_pull import endpoint, setup, projection


@pytest.fixture
def heartbeat(monkeypatch):
    sender = Mock()
    monkeypatch.setattr("src.project_data.companion_runtime.HeartbeatSender", lambda **kwargs: sender)
    return sender


async def test_unassigned_runtime_keeps_presence_and_never_uses_checkout(setup, heartbeat, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, state = setup
    state['status'] = 404
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    monkeypatch.setattr("src.drone_config.config_loader.ConfigLoader.read_file", Mock(side_effect=AssertionError("checkout read")))
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        heartbeat.start.assert_called_once()
        assert (await runtime.refresh())['selected'] is None
        assert runtime.configuration() is None
        assert runtime.status()['constructed'] is None
        heartbeat.install_configuration.assert_not_called()
    heartbeat.stop.assert_called_once()


async def test_selection_and_reconnect_never_replace_running_inputs(setup, heartbeat, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, state = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        assert config.pos_id == 8
        assert runtime.configuration() is config
        assert not runtime.status()['pending_activation']
        heartbeat.install_configuration.assert_not_called()
        runtime.native_started(config)
        heartbeat.install_configuration.assert_called_once_with(config, lifecycle=runtime.status()['native_lifecycle'])
        state['body'] = json.dumps({'intent_id': str(uuid4()), 'projection': projection(2).model_dump(), 'operational_adoption': False}).encode()
        await runtime.refresh()
        assert runtime.status()['selected']['revision'] == 2
        assert runtime.status()['constructed']['revision'] == 1
        assert runtime.status()['native_started'] is True
        assert runtime.status()['pending_activation']
        assert runtime.configuration() is config and config.pos_id == 8
        assert runtime.status()['consumers'] == {}
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as reopened:
        assert reopened.status()['state'] == 'offline_cache'
        assert reopened.configuration().pos_id == 9
        assert not reopened.status()['pending_activation']


async def test_idle_handover_requests_only_at_the_coordinator_boundary(setup, heartbeat, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, state = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    requested = []
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        runtime.native_started(config)
        runtime.set_handover_boundary(probe=lambda: True, request=lambda: requested.append(True))
        state['body'] = json.dumps({'intent_id': str(uuid4()), 'projection': projection(2).model_dump(), 'operational_adoption': False}).encode()
        stop = asyncio.Event()
        task = asyncio.create_task(runtime.poll(stop, interval=.01))
        async with asyncio.timeout(2):
            while not requested:
                await asyncio.sleep(.005)
        stop.set(); await task
        assert requested == [True]
        assert runtime.status()['pending_activation']


async def test_handover_reset_requires_verified_drain_and_reconstructs_new_inputs(setup, heartbeat):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, _ = setup
    from unittest.mock import patch
    patcher = patch("src.drone_config.Params.runtime_mode", "real")
    patcher.start()
    try:
        async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
            await runtime.refresh()
            config = runtime.configuration()
            runtime.native_started(config)
            with pytest.raises(RuntimeError):
                runtime.reset_after_handover()
            runtime.native_stopped(config)
            runtime.native_drained(config, spawned_children=False)
            runtime.reset_after_handover()
            assert runtime.configuration() is not None
            assert runtime.status()['native_started'] is False
    finally:
        patcher.stop()


async def test_poll_cancellation_cleans_up_without_late_activation(setup, heartbeat):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, state = setup
    state['status'] = 404
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        stop = asyncio.Event()
        task = asyncio.create_task(runtime.poll(stop, interval=.01))
        async with asyncio.timeout(2):
            while not state['seen']:
                await asyncio.sleep(.005)
        stop.set()
        await task
        assert runtime.status()['constructed'] is None
        heartbeat.install_configuration.assert_not_called()


async def test_failed_runtime_entry_releases_pull_owner(setup, heartbeat):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, _ = setup
    heartbeat.start.side_effect = RuntimeError("could not start")
    with pytest.raises(RuntimeError):
        async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())):
            pass
    heartbeat.start.side_effect = None
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())):
        pass


async def test_closed_owner_cannot_construct_runtime(setup, heartbeat):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, _ = setup
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
    with pytest.raises(RuntimeError):
        runtime.configuration()


async def test_close_cancels_the_single_poll_task(setup, heartbeat):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, state = setup
    state['status'] = 404
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        task = asyncio.create_task(runtime.poll(asyncio.Event(), interval=60))
        async with asyncio.timeout(2):
            while not state['seen']:
                await asyncio.sleep(.005)
        with pytest.raises(RuntimeError):
            await runtime.poll(asyncio.Event(), interval=60)
    assert task.done() and task.cancelled()


def test_heartbeat_handover_keeps_one_request_snapshot(setup, monkeypatch):
    from src.heartbeat_sender import HeartbeatSender
    from src.project_data.native_context import SelectedNativeContext
    from src.drone_config import DroneConfig
    _, identity, state = setup
    monkeypatch.setattr("src.heartbeat_sender.Params.runtime_mode", "real")
    config = DroneConfig(hw_id=1, native_context=SelectedNativeContext.from_projection(
        projection(), process_boot_id="boot-a", hw_id=1, mode="real"))
    sender = HeartbeatSender(identity=identity)
    monkeypatch.setattr(sender, "_get_netbird_ip", lambda: None)
    def network():
        sender.install_configuration(config)
        return {}
    monkeypatch.setattr(sender, "_get_network_info", network)
    monkeypatch.setattr("src.heartbeat_sender.netifaces.interfaces", lambda: [])
    sender.send_heartbeat()
    assert state['seen'] == []  # The previously unassigned snapshot was superseded.
    sender.send_heartbeat()
    assert state['seen'][0]['body']['pos_id'] == 8
    assert state['seen'][0]['body']['ip'] == '192.0.2.11'
    with pytest.raises(ValueError):
        sender.install_configuration(DroneConfig(hw_id=1, native_context=config.native_context))


async def test_coordinator_uses_lifecycle_configuration_without_second_heartbeat(setup, heartbeat, monkeypatch):
    import coordinator
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, _ = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    monkeypatch.setattr(coordinator, "led_controller", None)
    loops = []
    monkeypatch.setattr(coordinator, "main_loop", lambda **kwargs: loops.append(kwargs))
    monkeypatch.setattr(coordinator, "drones", {})
    monkeypatch.setattr(coordinator.params, "auto_detection_enabled", False)
    monkeypatch.setattr(coordinator.params, "enable_drones_http_server", False)
    seen = []
    api_inputs = []
    def api_factory(params, config, **kwargs):
        api_inputs.append(kwargs)
        return Mock()
    monkeypatch.setattr(coordinator, "DroneAPIServer", api_factory)
    def initialize(name, factory, *args, **kwargs):
        seen.append((name, coordinator.drone_config))
        if name == 'DroneAPIServer':
            return factory()
        component = Mock()
        if name == 'DroneSetup':
            component.schedule_mission = AsyncMock()
            component.drain_command_bookkeeping = AsyncMock()
        elif name == 'DroneCommunicator':
            component._assignment_threads = []
            component.telemetry_thread = component.command_thread = None
        return component
    monkeypatch.setattr(coordinator, "safe_init", initialize)
    monkeypatch.setattr(coordinator, "DroneConfig", Mock(side_effect=AssertionError("checkout constructor")))
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        with monkeypatch.context() as files:
            files.setattr("builtins.open", Mock(side_effect=AssertionError("checkout prerequisite")))
            coordinator.main(runtime=runtime)
        assert all(config is runtime.configuration() for _, config in seen)
        assert "HeartbeatSender" not in [name for name, _ in seen]
        assert coordinator.heartbeat_sender is heartbeat
        assert coordinator.drones is runtime.drones
        assert api_inputs == [{'command_history': runtime.command_history, 'project_paths': paths}]
        assert len(loops) == 1
        assert isinstance(loops[0]['stop_event'], threading.Event)
        assert callable(loops[0]['check_workers'])
        heartbeat.start.assert_called_once()


async def test_unassigned_coordinator_starts_no_operational_readers(setup, heartbeat, monkeypatch):
    import coordinator
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, state = setup
    state['status'] = 404
    start = Mock(side_effect=AssertionError("operational startup before assignment"))
    monkeypatch.setattr(coordinator, "safe_init", start)
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        coordinator.main(runtime=runtime)
    start.assert_not_called()


async def test_native_activation_is_one_time_and_requires_constructed_configuration(setup, heartbeat, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, state = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    state['status'] = 404
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        assert runtime.configuration() is None
        with pytest.raises(RuntimeError, match="configuration"):
            runtime.native_started(None)
        state['status'] = 200
        await runtime.refresh()
        config = runtime.configuration()
        runtime.native_started(config)
        runtime.native_started(config)
        assert heartbeat.install_configuration.call_count == 1
        with pytest.raises(ValueError, match="different"):
            runtime.native_started(Mock())


async def test_native_stop_returns_actual_presence_to_identity_only(setup, monkeypatch):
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
        runtime.heartbeat.send_heartbeat()
        runtime.native_stopped(config)
        runtime.native_stopped(config)
        assert not runtime.status()['native_started']
        assert runtime.status()['native_lifecycle']['state'] == 'draining'
        runtime.heartbeat.send_heartbeat()
        posts = [item['body'] for item in state['seen'] if 'body' in item]
        assert [item['pos_id'] for item in posts] == [8, 0]
        assert posts[1]['ip'] is None
        assert runtime.configuration() is config
        with pytest.raises(ValueError):
            runtime.native_stopped(Mock())


@pytest.mark.parametrize('handover', ['start', 'drain', 'stage'])
async def test_heartbeat_discards_prior_lifecycle_snapshot_at_handover(setup, monkeypatch, handover):
    from src.project_data.companion_runtime import CompanionRuntime
    from src.heartbeat_sender import HeartbeatSender
    monkeypatch.setattr(HeartbeatSender, 'start', lambda self: None)
    monkeypatch.setattr('src.heartbeat_sender.Params.runtime_mode', 'real')
    monkeypatch.setattr(HeartbeatSender, '_get_netbird_ip', lambda self: None)
    monkeypatch.setattr('src.heartbeat_sender.netifaces.interfaces', lambda: [])
    async with CompanionRuntime(setup[0], identity=setup[1], process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        if handover == 'drain':
            runtime.native_started(config)
        sender = runtime.heartbeat
        def network():
            if handover == 'start':
                runtime.native_started(config)
            elif handover == 'drain':
                runtime.native_stopped(config)
            else:
                runtime.set_native_lifecycle('starting')
            return {}
        monkeypatch.setattr(sender, '_get_network_info', network)
        sender.send_heartbeat()
        assert not [item for item in setup[2]['seen'] if 'body' in item]
        monkeypatch.setattr(sender, '_get_network_info', lambda: {})
        sender.send_heartbeat()
        posts = [item['body'] for item in setup[2]['seen'] if 'body' in item]
        assert len(posts) == 1
        assert (posts[0]['pos_id'], posts[0]['network_info']['native_lifecycle']['state']) == (
            (8, 'active') if handover == 'start' else (0, 'draining' if handover == 'drain' else 'starting'))


async def test_binding_and_lifecycle_are_published_as_one_heartbeat_snapshot(setup, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    from src.heartbeat_sender import HeartbeatSender
    monkeypatch.setattr(HeartbeatSender, 'start', lambda self: None)
    monkeypatch.setattr('src.heartbeat_sender.Params.runtime_mode', 'real')
    monkeypatch.setattr(HeartbeatSender, '_get_netbird_ip', lambda self: None)
    monkeypatch.setattr(HeartbeatSender, '_get_network_info', lambda self: {})
    monkeypatch.setattr('src.heartbeat_sender.netifaces.interfaces', lambda: [])
    async with CompanionRuntime(setup[0], identity=setup[1], process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        sender = runtime.heartbeat
        install, clear = sender.install_configuration, sender.clear_configuration
        def observed_install(*args, **kwargs):
            install(*args, **kwargs)
            sender.send_heartbeat()
        def observed_clear(*args, **kwargs):
            clear(*args, **kwargs)
            sender.send_heartbeat()
        monkeypatch.setattr(sender, 'install_configuration', observed_install)
        monkeypatch.setattr(sender, 'clear_configuration', observed_clear)
        runtime.set_native_lifecycle('starting')
        runtime.native_started(config)
        runtime.native_stopped(config)
        pairs = [(item['body']['pos_id'], item['body']['network_info']['native_lifecycle']['state'])
                 for item in setup[2]['seen'] if 'body' in item]
        assert pairs == [(8, 'active'), (0, 'draining')]


def test_withdrawn_config_cannot_publish_observation_started_before_stop(setup, monkeypatch):
    from src.heartbeat_sender import HeartbeatSender
    from src.drone_config import DroneConfig
    from src.project_data.native_context import SelectedNativeContext
    _, identity, state = setup
    monkeypatch.setattr('src.drone_config.Params.runtime_mode', 'real')
    config = DroneConfig(hw_id=1, native_context=SelectedNativeContext.from_projection(
        projection(), process_boot_id='withdrawal', hw_id=1, mode='real'))
    sender = HeartbeatSender(identity=identity)
    sender.install_configuration(config)
    monkeypatch.setattr(sender, '_get_netbird_ip', lambda: None)
    monkeypatch.setattr('src.heartbeat_sender.netifaces.interfaces', lambda: [])
    def observe():
        sender.clear_configuration(config)
        return {}
    monkeypatch.setattr(sender, '_get_network_info', observe)
    sender.send_heartbeat()
    assert not [item for item in state['seen'] if 'body' in item]


async def test_cancelled_close_drains_independent_refresh_before_releasing_owner(setup, heartbeat):
    from src.project_data.companion_runtime import CompanionRuntime
    from src.project_data.companion_pull import CompanionConfigurationPull
    paths, identity, state = setup
    entered, release = threading.Event(), threading.Event()
    state.update(blocked=True, entered=entered, release=release)
    runtime = await CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())).__aenter__()
    refreshing = asyncio.create_task(runtime.refresh())
    closing = None
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        closing = asyncio.create_task(runtime.aclose())
        await asyncio.sleep(.05)
        for _ in range(2):
            closing.cancel()
            await asyncio.sleep(.02)
            assert not closing.done(), 'close abandoned ownership while refresh still held the pull'
        release.set()
        await asyncio.gather(refreshing, return_exceptions=True)
        with pytest.raises(asyncio.CancelledError):
            await closing
        await runtime.aclose()
        async with await CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=str(uuid4())):
            pass
    finally:
        release.set()
        await asyncio.gather(refreshing, return_exceptions=True)
        if closing is not None:
            await asyncio.gather(closing, return_exceptions=True)
        await runtime._pull.aclose()


def test_stopped_heartbeat_cannot_post_after_slow_observation(setup, monkeypatch):
    from src.heartbeat_sender import HeartbeatSender
    _, identity, state = setup
    monkeypatch.setattr("src.heartbeat_sender.Params.runtime_mode", "real")
    sender = HeartbeatSender(identity=identity)
    monkeypatch.setattr(sender, "_get_netbird_ip", lambda: None)
    monkeypatch.setattr("src.heartbeat_sender.netifaces.interfaces", lambda: [])
    def network():
        sender.stop()
        return {}
    monkeypatch.setattr(sender, '_get_network_info', network)
    sender.send_heartbeat()
    assert state['seen'] == []


async def test_constructed_configuration_keeps_runtime_peer_map(setup, heartbeat, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, _ = setup
    monkeypatch.setattr('src.drone_config.Params.runtime_mode', 'real')
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        assert config._state.drones is runtime.drones


async def test_runtime_rejects_replaced_installed_identity(setup, heartbeat, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    from pathlib import Path
    import os
    paths, identity, state = setup
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        Path(os.environ['MDS_NODE_IDENTITY_FILE']).write_text(json.dumps({**identity, 'node_uuid': 'replacement'}))
        with pytest.raises((ValueError, RuntimeError)):
            runtime.configuration()
        before = len(state['seen'])
        with pytest.raises((ValueError, RuntimeError)):
            await runtime.refresh()
        assert len(state['seen']) == before


async def test_identity_change_during_response_cannot_create_binding(setup, heartbeat):
    from src.project_data.companion_runtime import CompanionRuntime
    from pathlib import Path
    import os
    import threading
    paths, identity, state = setup
    state.update(blocked=True, entered=threading.Event(), release=threading.Event())
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        task = asyncio.create_task(runtime.refresh())
        await asyncio.to_thread(state['entered'].wait, 2)
        Path(os.environ['MDS_NODE_IDENTITY_FILE']).write_text(json.dumps({**identity, 'node_uuid': 'replacement'}))
        state['release'].set()
        with pytest.raises((ValueError, RuntimeError)):
            await task
        assert not (paths.mode_root / 'node/config-cache.sqlite3').exists()


async def test_effective_identity_mismatch_never_starts_presence(setup, heartbeat, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, _ = setup
    monkeypatch.setenv('MDS_HW_ID', '99')
    with pytest.raises((ValueError, RuntimeError)):
        async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())):
            pass
    heartbeat.start.assert_not_called()


async def test_real_heartbeat_worker_cannot_publish_delayed_observation_after_exit(setup, monkeypatch):
    from src.project_data.companion_runtime import CompanionRuntime
    from src.heartbeat_sender import HeartbeatSender
    import threading
    paths, identity, state = setup
    monkeypatch.setattr('src.heartbeat_sender.Params.runtime_mode', 'real')
    entered, release = threading.Event(), threading.Event()
    def network(self):
        entered.set()
        release.wait(5)
        return {}
    monkeypatch.setattr(HeartbeatSender, '_get_network_info', network)
    monkeypatch.setattr(HeartbeatSender, '_get_netbird_ip', lambda self: None)
    monkeypatch.setattr('src.heartbeat_sender.netifaces.interfaces', lambda: [])
    async def release_when_stopping(sender):
        async with asyncio.timeout(2):
            while not sender._stop_event.is_set():
                await asyncio.sleep(.005)
        release.set()
    releasing = None
    try:
        async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
            assert await asyncio.to_thread(entered.wait, 2)
            releasing = asyncio.create_task(release_when_stopping(runtime.heartbeat))
        assert not runtime.heartbeat.thread.is_alive()
    finally:
        release.set()
        if releasing is not None:
            await releasing
        await asyncio.to_thread(runtime.heartbeat.thread.join, 2)
    assert state['seen'] == []


async def test_real_coordinator_cleanup_does_not_stop_borrowed_presence(setup, heartbeat, monkeypatch):
    import coordinator
    from src.project_data.companion_runtime import CompanionRuntime
    paths, identity, _ = setup
    monkeypatch.setattr(coordinator, 'params', Mock(online_sync_time=True, sim_mode=False))
    monkeypatch.setattr(coordinator, 'led_controller', None)
    monkeypatch.setattr(coordinator, 'heartbeat_sender', heartbeat)
    monkeypatch.setattr(coordinator, 'drone_comms', None)
    monkeypatch.setattr(coordinator, 'pos_id_auto_detector', None)
    monkeypatch.setattr(coordinator, 'connectivity_checker', None)
    def failed_worker():
        raise RuntimeError('fixture ends real loop at worker failure')
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())):
        with pytest.raises(RuntimeError, match='fixture ends real loop'):
            coordinator.main_loop(stop_event=threading.Event(), check_workers=failed_worker)
        heartbeat.stop.assert_not_called()
    heartbeat.stop.assert_called_once()
