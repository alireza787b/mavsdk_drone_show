# tests/test_drone_api_websocket.py
"""
WebSocket Endpoint Tests
========================
Tests for WebSocket real-time streaming endpoint.
"""

import pytest
import json
import asyncio
from unittest.mock import AsyncMock, Mock
from starlette.websockets import WebSocketDisconnect


@pytest.mark.asyncio
@pytest.mark.parametrize("route,stream", [
    ("/ws/swarm-state", "_swarm_state_publisher"),
    ("/ws/drone-state", "_drone_state_publisher"),
])
@pytest.mark.parametrize("disconnect", [True, False])
async def test_timed_out_stream_releases_subscriber_even_if_peer_disappears(
        api_server, monkeypatch, route, stream, disconnect):
    endpoint = next(r.endpoint for r in api_server.app.routes if r.path == route)
    publisher = getattr(api_server, stream)
    monkeypatch.setattr(publisher, "send", AsyncMock(side_effect=asyncio.TimeoutError()))
    peer = Mock(query_params={}, accept=AsyncMock(), close=AsyncMock())
    if disconnect:
        peer.close.side_effect = WebSocketDisconnect(code=1006)
    await endpoint(peer)
    peer.close.assert_awaited_once_with(code=1013)
    assert peer not in api_server.active_websockets
    assert not publisher._queues
    assert publisher._task is None


class TestWebSocketConnection:
    """Test WebSocket connection lifecycle"""

    def test_websocket_connect(self, test_client):
        """Test WebSocket connection establishment"""
        with test_client.websocket_connect("/ws/drone-state") as websocket:
            # Connection should be established
            assert websocket is not None

    def test_websocket_receive_data(self, test_client, mock_drone_communicator):
        """Test receiving drone state via WebSocket"""
        with test_client.websocket_connect("/ws/drone-state") as websocket:
            # Receive first message
            data = websocket.receive_json()

            # Verify data structure
            assert 'pos_id' in data
            assert 'position_lat' in data
            assert 'battery_voltage' in data
            assert 'timestamp' in data

            # Verify values match mock
            assert data['pos_id'] == 1
            assert data['battery_voltage'] == 12.6

    def test_swarm_websocket_receive_data(self, test_client):
        with test_client.websocket_connect("/ws/swarm-state") as websocket:
            data = websocket.receive_json()

            assert data["hw_id"] == 1
            assert data["telemetry_timestamp_ms"] == 1732270245000
            assert data["stream_seq"] == 7
            assert data["source_frame"] == "local_ned"

    def test_websocket_multiple_messages(self, test_client, mock_drone_communicator):
        """Test receiving multiple consecutive messages"""
        with test_client.websocket_connect("/ws/drone-state") as websocket:
            # Receive multiple messages
            for i in range(3):
                data = websocket.receive_json()
                assert 'pos_id' in data
                assert 'timestamp' in data


class TestWebSocketDataStreaming:
    """Test WebSocket data streaming"""

    def test_websocket_state_updates(self, test_client, mock_drone_communicator):
        """Test that state updates are streamed"""
        # Change mock data between messages
        states = [
            {'pos_id': 1, 'battery_voltage': 12.6, 'position_alt': 0.0},
            {'pos_id': 1, 'battery_voltage': 12.5, 'position_alt': 5.0},
            {'pos_id': 1, 'battery_voltage': 12.4, 'position_alt': 10.0}
        ]

        # Iterator for mock states
        state_iter = iter(states)

        def get_next_state():
            try:
                base_state = next(state_iter)
                # Merge with default state
                full_state = mock_drone_communicator.get_drone_state.return_value.copy()
                full_state.update(base_state)
                return full_state
            except StopIteration:
                return mock_drone_communicator.get_drone_state.return_value

        mock_drone_communicator.get_drone_state.side_effect = get_next_state

        with test_client.websocket_connect("/ws/drone-state") as websocket:
            # Verify state changes are reflected
            data1 = websocket.receive_json()
            assert data1['battery_voltage'] == 12.6
            assert data1['position_alt'] == 0.0


class TestWebSocketErrorHandling:
    """Test WebSocket error handling"""

    def test_websocket_no_data_available(self, test_client, mock_drone_communicator):
        """Test WebSocket when drone state is unavailable"""
        # Mock returns None (no data)
        mock_drone_communicator.get_drone_state.return_value = None

        with test_client.websocket_connect("/ws/drone-state") as websocket:
            data = websocket.receive_json()

            # Should receive error message
            assert 'error' in data
            assert data['error'] == 'Drone state not available'
            assert 'timestamp' in data


class TestWebSocketConcurrency:
    """Test multiple concurrent WebSocket connections"""

    def test_multiple_clients(self, test_client, mock_drone_communicator):
        """Test multiple clients can connect simultaneously"""
        # Note: TestClient doesn't support true concurrent connections
        # This test verifies the connection can be established multiple times

        # First connection
        with test_client.websocket_connect("/ws/drone-state") as ws1:
            data1 = ws1.receive_json()
            assert 'pos_id' in data1

        # Second connection (after first closes)
        with test_client.websocket_connect("/ws/drone-state") as ws2:
            data2 = ws2.receive_json()
            assert 'pos_id' in data2


class TestWebSocketDataFormat:
    """Test WebSocket data format compliance"""

    def test_data_is_valid_json(self, test_client):
        """Test that WebSocket sends valid JSON"""
        with test_client.websocket_connect("/ws/drone-state") as websocket:
            # Receive raw data
            raw_data = websocket.receive_text()

            # Should be valid JSON
            parsed = json.loads(raw_data)
            assert isinstance(parsed, dict)

    def test_timestamp_format(self, test_client, mock_drone_communicator):
        """Known native source time is emitted in milliseconds, not receipt time."""
        mock_drone_communicator.get_drone_state.return_value["update_time"] = 1732270245
        with test_client.websocket_connect("/ws/drone-state") as websocket:
            data = websocket.receive_json()

            # Timestamp should be in milliseconds (13 digits)
            assert 'timestamp' in data
            assert data['timestamp'] == 1732270245000

    def test_data_schema_matches_http(self, test_client, mock_drone_communicator):
        """Test WebSocket data matches HTTP endpoint schema"""
        # Get HTTP response
        http_response = test_client.get("/api/v1/drone/state")
        http_data = http_response.json()

        # Get WebSocket data
        with test_client.websocket_connect("/ws/drone-state") as websocket:
            ws_data = websocket.receive_json()

        # Both should have same keys (except timestamp which is added dynamically)
        http_keys = set(http_data.keys()) - {'timestamp'}
        ws_keys = set(ws_data.keys()) - {'timestamp'}

        assert http_keys == ws_keys

    @pytest.mark.parametrize("available", [True, False, None])
    def test_native_identity_and_availability_survive_both_wire_contracts(
        self, test_client, mock_drone_communicator, available
    ):
        state = mock_drone_communicator.get_drone_state.return_value
        state.update(hw_id=1, telemetry_available=available,
                     telemetry_last_update_age_ms=123,
                     telemetry_stale_threshold_ms=15000,
                     telemetry_error="source unavailable" if available is not True else None)
        http = test_client.get("/api/v1/drone/state").json()
        with test_client.websocket_connect("/ws/drone-state") as socket:
            streamed = socket.receive_json()
        for payload in (http, streamed):
            assert payload["hw_id"] == 1
            assert payload["telemetry_available"] is available
            assert payload["telemetry_last_update_age_ms"] == 123
            assert payload["telemetry_stale_threshold_ms"] == 15000
            assert payload["telemetry_error"] == state["telemetry_error"]

    @pytest.mark.parametrize("stamp", [None, 0, -1, "invalid", float("nan"), float("inf")])
    def test_missing_native_time_is_not_replaced_by_publication_time(
        self, api_server, mock_drone_communicator, stamp
    ):
        state = dict(mock_drone_communicator.get_drone_state.return_value)
        state["update_time"] = stamp
        payload = api_server._serialize_drone_state_payload(state)
        assert payload["timestamp"] == 0
        assert payload["server_time"] > 0
