"""A consumed command cannot regain execution authority after process restart."""
import json

import httpx
import pytest

from src.drone_api_server import DroneAPIServer
from tests.test_drone_api_http import _commit_mock_command


@pytest.mark.asyncio
async def test_consumed_flight_request_is_unknown_after_restart_and_never_reexecutes(
    api_server, mock_params, mock_drone_config, mock_drone_communicator,
):
    mock_drone_communicator.process_command.side_effect = lambda data: _commit_mock_command(mock_drone_config, data)
    payload = {"mission_type": 101, "trigger_time": 0, "command_id": "flight-before-restart"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_server.app), base_url="http://test") as client:
        first = await client.post("/api/v1/drone/commands", json=payload)
    assert first.json()["status"] == "accepted"
    assert mock_drone_communicator.process_command.call_count == 1
    mock_drone_config.state = 0
    mock_drone_config.mission = 0
    mock_drone_config.trigger_time = 0
    mock_drone_config.current_command_id = None
    restored = DroneAPIServer(mock_params, mock_drone_config)
    restored.set_drone_communicator(mock_drone_communicator)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restored.app), base_url="http://test") as client:
        repeated = await client.post("/api/v1/drone/commands", json=payload)
        assert repeated.status_code == 503
        assert repeated.json()["detail"]["command_outcome"] == "unknown"
        assert repeated.json()["detail"]["replayed"] is True
        assert repeated.json()["detail"]["hw_id"] == str(mock_drone_config.hw_id)
        assert repeated.json()["detail"]["mission_type"] == 101
        assert "new_state" not in repeated.json()["detail"]
        assert mock_drone_communicator.process_command.call_count == 1
        conflict = await client.post("/api/v1/drone/commands", json={**payload, "mission_type": 104})
        assert conflict.json()["status"] == "rejected"
        assert mock_drone_communicator.process_command.call_count == 1
        fresh = await client.post("/api/v1/drone/commands", json={**payload, "command_id": "fresh-explicit-land"})
        assert fresh.json()["status"] == "accepted"
        assert mock_drone_communicator.process_command.call_count == 2


@pytest.mark.asyncio
async def test_durable_reservation_failure_cannot_install_a_command(
    api_server, mock_drone_communicator, monkeypatch,
):
    def fail(*_):
        raise OSError("read-only storage")
    monkeypatch.setattr(api_server._command_history, "reserve", fail)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_server.app), base_url="http://test") as client:
        result = await client.post("/api/v1/drone/commands", json={"mission_type": 101, "command_id": "cannot-persist"})
    assert result.json()["status"] == "rejected"
    assert "history is unavailable" in result.json()["message"]
    mock_drone_communicator.process_command.assert_not_called()


def test_durable_claim_survives_without_final_response_and_never_expires(api_server):
    from src.node_command_history import NodeCommandHistory
    first = api_server._command_history
    assert first.reserve("crash-before-receipt", "fingerprint") is None
    second = NodeCommandHistory(api_server.drone_config.hw_id)
    assert second.reserve("crash-before-receipt", "fingerprint")["phase"] == "processing"
    second.save("crash-before-receipt", "superseded", {"command_outcome": "superseded"})
    row = first.reserve("crash-before-receipt", "different-payload")
    assert row["fingerprint"] == "fingerprint"
    assert json.loads(row["response"])["command_outcome"] == "superseded"


@pytest.mark.asyncio
async def test_conflicting_first_retry_cannot_poison_a_legacy_active_command(
    api_server, mock_drone_config, mock_drone_communicator,
):
    mock_drone_config.state = 1
    mock_drone_config.mission = 101
    mock_drone_config.trigger_time = 0
    mock_drone_config.current_command_id = "legacy-active"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_server.app), base_url="http://test") as client:
        bad = await client.post("/api/v1/drone/commands", json={"mission_type": 104, "command_id": "legacy-active"})
        assert bad.json()["status"] == "rejected"
        correct = await client.post("/api/v1/drone/commands", json={"mission_type": 101, "command_id": "legacy-active"})
        assert correct.json()["status"] == "accepted" and correct.json()["replayed"] is True
    mock_drone_communicator.process_command.assert_not_called()
