"""Local terminal evidence agrees through warm and restarted HTTP APIs."""
from contextlib import closing
import json
import sqlite3

import httpx
import pytest
from src.drone_api_server import DroneAPIServer
from tests.test_drone_api_http import _commit_mock_command


@pytest.mark.parametrize('phase,outcome', [('completed', 'completed'), ('failed', 'failed'),
    ('superseded', 'superseded'), ('superseded_cleanup_unconfirmed', 'failed')])
async def test_settled_receipt_survives_ram_expiry_and_restart(api_server, mock_params, mock_drone_config,
    mock_drone_communicator, phase, outcome):
    mock_drone_communicator.process_command.side_effect = lambda value: _commit_mock_command(mock_drone_config, value)
    payload = {'mission_type': 101, 'trigger_time': 0, 'command_id': 'settled-command'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_server.app), base_url='http://test') as client:
        assert (await client.post('/api/v1/drone/commands', json=payload)).json()['status'] == 'accepted'
    with closing(sqlite3.connect(api_server._command_history.path)) as db:
        original = db.execute('SELECT response FROM commands').fetchone()[0]
    api_server._command_history.settle('settled-command', phase, mission_type=101, trigger_time=0)
    # The scheduler's bounded RAM history and mutable slot cannot supply this result.
    mock_drone_config.state = mock_drone_config.mission = mock_drone_config.trigger_time = 0
    mock_drone_config.current_command_id = None
    for server in (api_server, DroneAPIServer(mock_params, mock_drone_config)):
        server.set_drone_communicator(mock_drone_communicator)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url='http://test') as client:
            reply = await client.post('/api/v1/drone/commands', json=payload)
            assert reply.status_code == 200, reply.json()
            receipt = reply.json()
            assert receipt['replayed'] is True
            assert receipt['command_outcome'] == outcome
            assert receipt['command_phase'] == ('superseded_cleanup_unconfirmed' if phase.endswith('unconfirmed') else 'terminal')
            if phase.endswith('unconfirmed'):
                assert 'unconfirmed' in receipt['message'].lower()
    assert mock_drone_communicator.process_command.call_count == 1
    with closing(sqlite3.connect(api_server._command_history.path)) as db:
        assert db.execute('SELECT response FROM commands').fetchone()[0] == original


async def test_authoritative_settlement_resolves_prior_delivery_unknown(api_server, mock_params,
    mock_drone_config, mock_drone_communicator):
    payload = {'mission_type': 101, 'trigger_time': 0, 'command_id': 'ambiguous-then-completed'}
    from src.drone_api_server import DroneCommandRequest
    request = DroneCommandRequest(**payload)
    fingerprint = api_server._command_semantic_identity(request.model_dump(mode='json', exclude_none=True)).fingerprint
    history = api_server._command_history
    history.reserve(payload['command_id'], fingerprint)
    original = {'status': 'delivery_unknown', 'command_id': payload['command_id'],
                'message': 'Original uncertain delivery', 'error_code': 'E999'}
    history.save(payload['command_id'], 'outcome_unknown', original)
    history.settle(payload['command_id'], 'completed', mission_type=101, trigger_time=0)
    restarted = DroneAPIServer(mock_params, mock_drone_config)
    restarted.set_drone_communicator(mock_drone_communicator)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restarted.app), base_url='http://test') as client:
        reply = await client.post('/api/v1/drone/commands', json=payload)
    assert reply.status_code == 200
    assert reply.json()['status'] == 'accepted'
    assert reply.json()['command_outcome'] == 'completed'
    mock_drone_communicator.process_command.assert_not_called()
    with closing(sqlite3.connect(history.path)) as db:
        assert json.loads(db.execute('SELECT response FROM commands').fetchone()[0]) == original


async def test_pending_supersession_is_recorded_even_when_callback_queue_is_full(api_server,
    mock_drone_config, mock_drone_communicator):
    import asyncio
    mock_drone_communicator.process_command.side_effect = lambda value: _commit_mock_command(mock_drone_config, value)
    hold = asyncio.create_task(asyncio.Event().wait())
    api_server._command_followup_max_tasks = 1
    api_server._command_followup_tasks.add(hold)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_server.app), base_url='http://test') as client:
            first = await client.post('/api/v1/drone/commands', json={'mission_type': 101, 'trigger_time': 0, 'command_id': 'old-pending'})
            assert first.json()['status'] == 'accepted'
            replacement = await client.post('/api/v1/drone/commands', json={'mission_type': 101, 'trigger_time': 0, 'command_id': 'new-pending'})
            assert replacement.json()['status'] == 'accepted'
        assert api_server._command_history.pending_settlement_count == 1
        await asyncio.to_thread(api_server._command_history.flush_pending_settlements)
        assert api_server._command_history.get('old-pending')['phase'] == 'superseded'
        assert api_server._command_history.get('new-pending')['phase'] == 'pending'
        assert mock_drone_config.current_command_id == 'new-pending'
    finally:
        await api_server._shutdown_command_followup_tasks()
