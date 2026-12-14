"""Native owners must release actual listeners and finish work before returning."""
import asyncio
from contextlib import asynccontextmanager
import socket
import threading
from types import SimpleNamespace
import urllib.request
import time

import pytest

from src.drone_api_server import DroneAPIServer
from src.project_data.native_admission import NativeWorkAdmission
from src.drone_communicator import DroneCommunicator
from src.local_mavlink_controller import LocalMavlinkController
from src.pos_id_auto_detector import PosIDAutoDetector
from src.connectivity_checker import ConnectivityChecker


def unused_port(kind):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def test_local_mavlink_close_releases_listener_without_reopening(mock_drone_config):
    port = unused_port(socket.SOCK_DGRAM)
    params = SimpleNamespace(local_mavlink_port=port, local_mavlink_refresh_interval=.01,
                             LOCAL_MAVLINK_TIMEOUT_SEC=1,
                             LOCAL_MAVLINK_RECONNECT_AFTER_TIMEOUTS=1)
    controller = LocalMavlinkController(mock_drone_config, params)
    original = controller.mav
    try:
        controller.close()
        controller.close()
        assert not controller.telemetry_thread.is_alive()
        assert controller.mav is original
        assert original.port.fileno() == -1
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as successor:
            successor.bind(('127.0.0.1', port))
    finally:
        controller.run_telemetry_thread.clear()
        controller.telemetry_thread.join(3)
        controller.mav.close()


def test_communicator_partial_start_closes_its_actual_udp_socket(mock_drone_config, monkeypatch):
    port = unused_port(socket.SOCK_DGRAM)
    mock_drone_config.config = {'ip': '127.0.0.1', 'mavlink_port': port}
    monkeypatch.setattr('src.drone_communicator.Params.enable_udp_telemetry', True)
    params = SimpleNamespace(enable_udp_telemetry=True, enable_default_subscriptions=False)
    comms = DroneCommunicator(mock_drone_config, params, {})
    try:
        # Constructor succeeded, but startup failed before any thread was started.
        comms.stop_communication()
        comms.stop_communication()
        assert comms.sock.fileno() == -1
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as successor:
            successor.bind(('127.0.0.1', port))
    finally:
        comms.stop_flag.set()
        comms.executor.shutdown()
        comms.sock.close()


def test_communicator_stop_waits_for_inflight_saved_observation(mock_drone_config, monkeypatch):
    params = SimpleNamespace(enable_udp_telemetry=False, enable_default_subscriptions=False)
    comms = DroneCommunicator(mock_drone_config, params, {})
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    def observe(**_):
        entered.set()
        release.wait(10)
    monkeypatch.setattr(comms, '_refresh_saved_swarm_assignment', observe)
    comms.start_communication()
    def close():
        comms.stop_communication()
        stopped.set()
    closing = threading.Thread(target=close)
    workers = tuple(comms._assignment_threads)
    try:
        assert entered.wait(2)
        closing.start()
        assert not stopped.wait(2.8)
    finally:
        release.set()
        closing.join(3)
        comms.stop_communication()
    assert stopped.is_set()
    assert all(not thread.is_alive() for thread in workers)


def test_communicator_stop_drains_existing_peer_subscriptions(mock_drone_config, monkeypatch):
    from src.telemetry_subscription_manager import TelemetrySubscriptionManager
    entered, release = threading.Event(), threading.Event()
    original = TelemetrySubscriptionManager._poll_drone_state
    def observe(manager, hw_id, rate):
        entered.set()
        release.wait(5)
        original(manager, hw_id, rate)
    monkeypatch.setattr(TelemetrySubscriptionManager, '_poll_drone_state', observe)
    # An empty peer record avoids network traffic once the held observation drains.
    comms = DroneCommunicator(mock_drone_config, SimpleNamespace(
        enable_udp_telemetry=False, enable_default_subscriptions=True), {'2': {}})
    assert not comms.subscription_manager.polling_threads
    comms.start_communication()
    workers = tuple(comms.subscription_manager.polling_threads.values())
    stopped = threading.Event()
    closing = threading.Thread(target=lambda: (comms.stop_communication(), stopped.set()))
    try:
        assert entered.wait(1)
        closing.start()
        assert not stopped.wait(.1)
        release.set()
        closing.join(2)
        assert stopped.is_set()
        assert all(not worker.is_alive() for worker in workers)
    finally:
        release.set()
        comms.subscription_manager.stop_all()
        comms.stop_communication()
        if closing.ident is not None:
            closing.join(2)


def test_api_start_and_stop_own_tcp_listener_and_lifespan(mock_params, mock_drone_config):
    mock_params.drone_api_port = unused_port(socket.SOCK_STREAM)
    server = DroneAPIServer(mock_params, mock_drone_config)
    observed = []
    @asynccontextmanager
    async def lifespan(app):
        async with server._lifespan(app):
            observed.append(('start', type(asyncio.get_running_loop()).__module__))
            yield
        observed.append(('stop', None))
    server.app.router.lifespan_context = lifespan
    try:
        server.start()
        with urllib.request.urlopen(f'http://127.0.0.1:{mock_params.drone_api_port}/openapi.json', timeout=2) as response:
            assert response.status == 200
        server.stop()
        server.stop()
        assert observed[0][0] == 'start'
        assert 'uvloop' not in observed[0][1]
        assert observed[-1] == ('stop', None)
        with socket.socket() as successor:
            successor.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            successor.bind(('127.0.0.1', mock_params.drone_api_port))
    finally:
        if hasattr(server, 'stop'):
            server.stop()


def test_api_bind_failure_reaches_starting_owner(mock_params, mock_drone_config):
    with socket.socket() as occupied:
        occupied.bind(('0.0.0.0', 0))
        occupied.listen()
        mock_params.drone_api_port = occupied.getsockname()[1]
        server = DroneAPIServer(mock_params, mock_drone_config)
        try:
            with pytest.raises(RuntimeError, match='API server'):
                server.start()
        finally:
            if hasattr(server, 'stop'):
                server.stop()


def test_api_shutdown_failure_drains_all_groups_and_reaches_owner(mock_params, mock_drone_config, monkeypatch):
    mock_params.drone_api_port = unused_port(socket.SOCK_STREAM)
    server = DroneAPIServer(mock_params, mock_drone_config)
    async def fail_close():
        raise RuntimeError('publisher close failed')
    monkeypatch.setattr(server._drone_state_publisher, 'close', fail_close)
    server.start()
    async def install_pending_work():
        async def pending():
            await asyncio.Event().wait()
        tasks = [asyncio.create_task(pending()) for _ in range(2)]
        server._ulog_download_tasks.add(tasks[0])
        server._command_followup_tasks.add(tasks[1])
        return tasks
    loop = next(iter(server._server.servers)).get_loop()
    tasks = asyncio.run_coroutine_threadsafe(install_pending_work(), loop).result(2)
    try:
        with pytest.raises(RuntimeError, match='API server.*shutdown'):
            server.stop()
        assert all(task.cancelled() for task in tasks)
        assert not server._ulog_download_tasks and not server._command_followup_tasks
    finally:
        try:
            server.stop()
        except RuntimeError:
            pass


def test_already_stopped_coordinator_starts_no_readers(monkeypatch):
    import coordinator
    stop = threading.Event()
    stop.set()
    def unexpected(*_, **__):
        pytest.fail('termination was ignored before native startup')
    monkeypatch.setattr(coordinator, 'safe_init', unexpected)
    runtime = SimpleNamespace(drones={}, configuration=unexpected)
    coordinator.main(runtime=runtime, stop_event=stop)


@pytest.mark.parametrize('kind, legacy_budget', [('detector', 2.2), ('connectivity', 5.2)])
def test_optional_observation_close_does_not_outlive_owner(kind, legacy_budget, monkeypatch):
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    if kind == 'detector':
        worker = PosIDAutoDetector(SimpleNamespace(), SimpleNamespace(
            auto_detection_enabled=True, auto_detection_interval=.01), None)
        method = 'detect_pos_id'
    else:
        worker = ConnectivityChecker(SimpleNamespace(
            connectivity_check_ip='127.0.0.1', connectivity_check_interval=.01), None)
        method = 'check_connectivity'
    def observe(*_):
        entered.set()
        release.wait(10)
        return True
    monkeypatch.setattr(worker, method, observe)
    worker.start()
    def close():
        worker.stop()
        stopped.set()
    closing = threading.Thread(target=close)
    try:
        assert entered.wait(1)
        closing.start()
        assert not stopped.wait(legacy_budget)
    finally:
        release.set()
        closing.join(2)
        worker.thread.join(2)
    assert stopped.is_set() and not worker.thread.is_alive()


def test_scheduler_stays_owned_while_http_shutdown_drains(mock_drone_config, monkeypatch):
    import coordinator
    from src.drone_setup import DroneSetup
    from src.params import Params
    params = Params()
    params.schedule_mission_frequency = 100
    monkeypatch.setattr(coordinator, 'params', params)
    monkeypatch.setattr(coordinator, 'drone_config', mock_drone_config)
    setup = DroneSetup(params, mock_drone_config)
    stop = threading.Event()
    with coordinator.mission_scheduler(setup, stop):
        stop.set()  # The main owner is now closing its API before this context.
        time.sleep(.1)
        assert setup._mission_event_loop.is_running()
    assert not setup._mission_event_loop.is_running()


@pytest.mark.parametrize('failure', [None, 'clock', 'setup', 'stop_setup', 'api_bind', 'scheduler', 'detector', 'api_exit', 'telemetry_exit', 'udp_exit'])
def test_native_coordinator_joins_stack_and_partial_startup(failure, monkeypatch, tmp_path):
    import coordinator
    from src.drone_config import DroneConfig
    from src.params import Params
    from src.heartbeat_sender import HeartbeatSender
    from src.project_data.native_context import SelectedNativeContext
    from src.project_data.paths import ProjectPaths
    from tests.test_companion_configuration_pull import projection

    monkeypatch.setattr(Params, 'runtime_mode', 'real')
    params = Params()
    for key, value in dict(online_sync_time=False, auto_detection_enabled=False,
                           enable_connectivity_check=False, enable_udp_telemetry=False,
                           enable_default_subscriptions=False,
                           enable_drones_http_server=True, sleep_interval=.02,
                           schedule_mission_frequency=20, LOCAL_MAVLINK_TIMEOUT_SEC=1,
                           local_mavlink_port=unused_port(socket.SOCK_DGRAM),
                           drone_api_port=unused_port(socket.SOCK_STREAM)).items():
        setattr(params, key, value)
    monkeypatch.setattr(coordinator, 'params', params)
    monkeypatch.setattr(coordinator, 'led_controller', None)
    config = DroneConfig(hw_id=1, native_context=SelectedNativeContext.from_projection(
        projection(), process_boot_id='coordinator-test', hw_id=1, mode='real'))
    borrowed = HeartbeatSender(identity={'node_uuid': 'node-a', 'hw_id': 1, 'runtime_mode': 'real'})
    runtime = SimpleNamespace(paths=ProjectPaths(tmp_path / 'instance', 'real'),
                              native_admission=NativeWorkAdmission('coordinator-test'),
                              drones={}, configuration=lambda: config, heartbeat=borrowed, command_history=None,
                              native_started=borrowed.install_configuration,
                              native_stopped=lambda selected: borrowed.clear_configuration(selected),
                              native_drained=lambda selected, **kwargs: None)
    if failure == 'detector':
        params.auto_detection_enabled = True
        def failed_detector(_):
            assert borrowed.drone_config is None, 'native presence preceded complete startup'
            raise RuntimeError('detector start failed')
        monkeypatch.setattr(coordinator.PosIDAutoDetector, 'start', failed_detector)
    clock = []
    if failure == 'clock':
        params.online_sync_time, params.sim_mode = True, False
        def synchronize(setup):
            clock.append(setup._mission_event_loop)
            with socket.socket() as probe:
                assert probe.connect_ex(('127.0.0.1', params.drone_api_port)) != 0
        monkeypatch.setattr(coordinator.DroneSetup, 'synchronize_time', synchronize)
    if failure == 'setup':
        def broken_setup(*_, **__):
            raise RuntimeError('invalid native setup')
        monkeypatch.setattr(coordinator, 'DroneSetup', broken_setup)
    elif failure == 'stop_setup':
        construct_setup = coordinator.DroneSetup
        def stop_during_setup(*args, **kwargs):
            setup = construct_setup(*args, **kwargs)
            stop.set()
            return setup
        def unexpected_api_start(_):
            pytest.fail('termination during setup still opened command admission')
        monkeypatch.setattr(coordinator, 'DroneSetup', stop_during_setup)
        monkeypatch.setattr(coordinator.DroneAPIServer, 'start', unexpected_api_start)
    if failure == 'scheduler':
        async def broken_schedule(_):
            raise RuntimeError('native scheduler failed')
        monkeypatch.setattr(coordinator.DroneSetup, 'schedule_mission', broken_schedule)
    occupied = socket.socket()
    if failure == 'api_bind':
        occupied.bind(('0.0.0.0', params.drone_api_port))
        occupied.listen()
    stop, done = threading.Event(), threading.Event()
    failures = []
    before = set(threading.enumerate())
    def run():
        try:
            coordinator.main(runtime=runtime, stop_event=stop)
        except BaseException as exc:
            failures.append(exc)
        finally:
            done.set()
    owner = threading.Thread(target=run, daemon=True)
    try:
        owner.start()
        if failure in (None, 'clock', 'api_exit', 'telemetry_exit', 'udp_exit'):
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline and not done.is_set():
                try:
                    with urllib.request.urlopen(f'http://127.0.0.1:{params.drone_api_port}/openapi.json', timeout=.1):
                        break
                except OSError:
                    time.sleep(.01)
            else:
                pytest.fail(f'coordinator never served: {failures}')
            scheduler_loop = config.drone_setup._mission_event_loop
            assert scheduler_loop.is_running()
            assert 'uvloop' not in type(scheduler_loop).__module__
            if failure == 'clock':
                assert clock == [None], 'clock adjustment followed mission/listener startup'
            if failure == 'api_exit':
                coordinator.api_server._server.should_exit = True
            elif failure == 'telemetry_exit':
                # Exercise a dead critical worker after startup, not another stop request.
                for thread in threading.enumerate():
                    controller = getattr(getattr(thread, '_target', None), '__self__', None)
                    if isinstance(controller, LocalMavlinkController):
                        controller.run_telemetry_thread.clear()
                        break
            elif failure == 'udp_exit':
                worker = threading.Thread(target=lambda: None)
                coordinator.drone_comms.telemetry_thread = worker
                worker.start()
                worker.join()
            if failure in ('api_exit', 'telemetry_exit', 'udp_exit'):
                assert done.wait(3), 'dead critical worker left coordinator reporting ready'
                assert failures
        elif failure == 'stop_setup':
            assert done.wait(4)
            assert not failures
        else:
            assert done.wait(4)
            assert failures, 'failed native startup was reported as success'
            assert not isinstance(failures[0], TypeError), failures
    finally:
        stop.set()
        owner.join(5)
        occupied.close()
    assert not owner.is_alive()
    if failure in (None, 'clock', 'stop_setup'):
        assert not failures
    else:
        assert coordinator._startup_state == coordinator.StartupState.FAILED
    assert not [thread for thread in threading.enumerate() if thread not in before]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as mav:
        mav.bind(('127.0.0.1', params.local_mavlink_port))
    with socket.socket() as api:
        api.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        api.bind(('127.0.0.1', params.drone_api_port))
    assert borrowed.drone_config is None, 'stopped native stack retained configured presence'
    assert not borrowed._stopped, 'coordinator stopped its borrowed presence owner'


def test_scheduler_final_join_propagates_bookkeeping_drain_failure(mock_drone_config, monkeypatch):
    from unittest.mock import AsyncMock
    import coordinator
    from src.params import Params
    params = Params()
    params.schedule_mission_frequency = 100
    monkeypatch.setattr(coordinator, 'params', params)
    monkeypatch.setattr(coordinator, 'drone_config', mock_drone_config)
    setup = SimpleNamespace(bind_mission_event_loop=lambda: None, schedule_mission=AsyncMock(),
        drain_command_bookkeeping=AsyncMock(side_effect=RuntimeError('unwritten command settlement')))
    stop = threading.Event()
    with pytest.raises(RuntimeError, match='Mission scheduler failed') as failure:
        with coordinator.mission_scheduler(setup, stop):
            pass
    assert str(failure.value.__cause__) == 'unwritten command settlement'
    setup.drain_command_bookkeeping.assert_awaited_once()
