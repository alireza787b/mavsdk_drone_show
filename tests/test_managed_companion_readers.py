"""One immutable receiver selection across native peer and HTTP readers."""
from unittest.mock import Mock
import struct

import httpx
import pytest

from src.drone_config import DroneConfig
from src.drone_communicator import DroneCommunicator
from src.drone_api_server import DroneAPIServer
from src.drone_api_routes import DRONE_SWARM_CONFIG_ROUTE, DRONE_POSITION_DEVIATION_ROUTE
from src.project_data.native_context import SelectedNativeContext
from src.params import Params
from src.swarm_runtime_state import write_runtime_swarm_assignment
from tests.test_project_node_cache import _projection, _plan, paths, open_cache, _select


@pytest.fixture(autouse=True)
def isolated_transport(mock_params, monkeypatch, tmp_path):
    mock_params.enable_udp_telemetry = False
    monkeypatch.setenv("MDS_SWARM_RUNTIME_ASSIGNMENT_PATH", str(tmp_path / "runtime.json"))


@pytest.fixture
def managed(monkeypatch, tmp_path):
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "sitl")
    monkeypatch.setenv("MDS_SWARM_RUNTIME_ASSIGNMENT_PATH", str(tmp_path / "runtime.json"))
    context = SelectedNativeContext.from_projection(_projection(), process_boot_id="reader-boot", hw_id=1, mode="sitl")
    config = DroneConfig(hw_id=1, native_context=context)
    return config, context


def test_managed_roster_is_detached_and_ignores_checkout(managed, mock_params, monkeypatch):
    config, context = managed
    communicator = DroneCommunicator(config, mock_params, {})
    try:
        monkeypatch.setattr("builtins.open", Mock(side_effect=AssertionError("checkout read")))
        rows = communicator.get_nodes()
        assert rows == context.payload["fleet"]
        rows[0]["ip"] = "mutated"
        assert communicator.get_nodes() == context.payload["fleet"]
    finally:
        communicator.executor.shutdown(wait=True)


def test_peer_uses_same_receiver_context_but_independent_flight_state(managed, monkeypatch):
    config, context = managed
    config.current_command_id = "own-command"
    config.drone_setup = object()
    monkeypatch.setattr("builtins.open", Mock(side_effect=AssertionError("checkout read")))
    peer = config.create_peer({}, 2)
    assert peer.native_context is context
    assert peer.hw_id == 2 and peer.pos_id == 2
    assert peer.read_config() == context.fleet_entry(2)
    assert peer.read_swarm() == context.swarm_entry(2)
    assert peer.current_command_id is None
    assert peer.drone_setup is None
    with pytest.raises(LookupError):
        config.create_peer({}, 999)
    with pytest.raises(ValueError):
        DroneConfig(hw_id=2, native_context=context)


def test_managed_peer_factory_cannot_create_receiver_observations(managed):
    config, _ = managed
    for source in (config, config.create_peer({}, 2)):
        with pytest.raises(ValueError):
            source.create_peer({}, 1)


@pytest.mark.parametrize("consumer", [DroneCommunicator, DroneAPIServer])
def test_peer_observation_cannot_become_local_receiver(managed, mock_params, consumer):
    config, _ = managed
    peer = config.create_peer({}, 2)
    with pytest.raises(ValueError):
        if consumer is DroneCommunicator:
            consumer(peer, mock_params, {})
        else:
            consumer(mock_params, peer)


def test_managed_saved_formation_ignores_online_legacy_source(managed, mock_params):
    config, _ = managed
    mock_params.offline_swarm = False
    mock_params.swarm_url = "https://legacy.invalid/swarm.json"
    communicator = DroneCommunicator(config, mock_params, {})
    session = Mock()
    try:
        communicator._refresh_saved_swarm_assignment(session=session)
        session.get.assert_not_called()
        assert communicator._get_live_swarm_assignment() == config.swarm
        write_runtime_swarm_assignment({"hw_id": 1, "follow": 2, "active": True, "session_id": "active"})
        communicator._refresh_runtime_swarm_assignment()
        assert communicator._get_live_swarm_assignment()["follow"] == 2
    finally:
        communicator.executor.shutdown(wait=True)


def test_valid_absent_managed_swarm_row_clears_saved_cache(managed, mock_params):
    config, _ = managed
    plan = _plan()
    plan["swarm"] = []
    context = SelectedNativeContext.from_projection(_projection(payload=plan), process_boot_id="reader-boot", hw_id=1, mode="sitl")
    communicator = DroneCommunicator(DroneConfig(hw_id=1, native_context=context), mock_params, {})
    try:
        communicator._swarm_assignment_cache.install_saved({"hw_id": 1, "follow": 2})
        communicator._refresh_saved_swarm_assignment()
        assert communicator._get_live_swarm_assignment() == {}
    finally:
        communicator.executor.shutdown(wait=True)


def test_optional_packet_loop_handles_valid_absent_formation(managed, mock_params):
    plan = _plan()
    plan["swarm"] = []
    context = SelectedNativeContext.from_projection(_projection(payload=plan), process_boot_id="reader-boot", hw_id=1, mode="sitl")
    config = DroneConfig(hw_id=1, native_context=context)
    from src.enums import Mission
    config.mission = Mission.SMART_SWARM.value
    config.state = 1
    communicator = DroneCommunicator(config, mock_params, {})
    try:
        communicator.stop_flag.is_set = Mock(side_effect=[False, True])
        communicator.read_packets()
    finally:
        communicator.executor.shutdown(wait=True)


async def test_managed_http_swarm_and_origin_use_pinned_inputs(managed, mock_params, monkeypatch):
    config, context = managed
    server = DroneAPIServer(mock_params, config)
    monkeypatch.setattr("src.drone_api_server.load_json", Mock(side_effect=AssertionError("checkout read")))
    monkeypatch.setattr("src.drone_api_server.requests.get", Mock(side_effect=AssertionError("network origin")))
    assert server._get_origin_from_gcs() == {"lat": 35.0, "lon": 50.0}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://test") as client:
        response = await client.get(DRONE_SWARM_CONFIG_ROUTE)
    assert response.status_code == 200
    assert response.json() == {"version": 1, "assignments": context.payload["swarm"]}


async def test_managed_deviation_never_borrows_checkout_show(managed, mock_params, monkeypatch):
    config, _ = managed
    config.position = {"lat": 35.0, "long": 50.0, "alt": 100.0}
    server = DroneAPIServer(mock_params, config)
    read = Mock(side_effect=AssertionError("checkout trajectory"))
    monkeypatch.setattr("src.drone_api_server.get_expected_position_from_trajectory", read)
    monkeypatch.setattr("src.drone_api_server.requests.get", lambda *a, **k: Mock(status_code=200, json=lambda: {"lat": 35, "lon": 50}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://test") as client:
        response = await client.get(DRONE_POSITION_DEVIATION_ROUTE)
    assert response.status_code == 400
    read.assert_not_called()


def test_managed_udp_peer_admission_uses_installed_roster(managed, mock_params, monkeypatch):
    config, context = managed
    # The disabled legacy UDP path has no installed wire format. This fixture
    # tests peer admission only, not wire compatibility or UDP activation.
    wire = "!5BI8dBIB"
    monkeypatch.setattr(Params, "telem_struct_fmt", wire, raising=False)
    monkeypatch.setattr(Params, "telem_packet_size", struct.calcsize(wire), raising=False)
    peers = {}
    communicator = DroneCommunicator(config, mock_params, peers)
    try:
        monkeypatch.setattr("builtins.open", Mock(side_effect=AssertionError("checkout read")))
        for hw_id in (1, 2, 99, 0):
            communicator.process_packet(struct.pack(Params.telem_struct_fmt,
                77, hw_id, hw_id, 0, 0, 0, 35., 50., 100., 0., 0., 0., 0., 12., 0, 123, 88))
        assert set(peers) == {2}
        assert peers[2].native_context is context
        assert peers[2].config["ip"] == "192.0.2.12"
        assert peers[2].position == {"lat": 35., "long": 50., "alt": 100.}
    finally:
        communicator.executor.shutdown(wait=True)


async def test_new_selection_does_not_change_bound_peer_or_http_inputs(open_cache, mock_params, monkeypatch):
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "sitl")
    cache = open_cache()
    first = _projection()
    _select(cache, first)
    context = SelectedNativeContext.from_projection(cache.load_selected(), process_boot_id="boot-a", hw_id=1, mode="sitl")
    config = DroneConfig(hw_id=1, native_context=context)
    communicator = DroneCommunicator(config, mock_params, {})
    server = DroneAPIServer(mock_params, config)
    plan = _plan(offset=20.)
    plan["fleet"][0]["ip"] = "192.0.2.22"
    plan["origin"] = None
    second = _projection(2, payload=plan)
    _select(cache, second, expected=1)
    try:
        assert communicator.get_nodes() == first.payload["fleet"]
        assert config.create_peer({}, 2).config["ip"] == "192.0.2.12"
        assert server._get_origin_from_gcs() == {"lat": 35., "lon": 50.}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://test") as client:
            assert (await client.get(DRONE_SWARM_CONFIG_ROUTE)).json()["assignments"] == first.payload["swarm"]
        assert cache.status()["consumers"] == {}
        replacement = DroneConfig(hw_id=1, native_context=SelectedNativeContext.from_projection(
            cache.load_selected(), process_boot_id="boot-a", hw_id=1, mode="sitl"))
        assert replacement.create_peer({}, 2).config["ip"] == "192.0.2.22"
        assert DroneAPIServer(mock_params, replacement)._get_origin_from_gcs() is None
    finally:
        communicator.executor.shutdown(wait=True)
