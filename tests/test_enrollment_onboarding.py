"""Enrollment metadata and identity corrections survive a registry restart."""
import json

import pytest
from pydantic import ValidationError

from fleet_candidates import FleetCandidateRegistry
from schemas import FleetCandidateAcceptRequest, FleetCandidateAnnounceRequest


def registry(tmp_path):
    return FleetCandidateRegistry(str(tmp_path / 'candidates.json'), str(tmp_path / 'events.jsonl'))


def announce(store, hardware, node='board', fleet=()):
    return store.announce_candidate(FleetCandidateAnnounceRequest(
        hw_id=str(hardware), node_uuid=node, runtime_mode='real', primary_control_ip='192.0.2.12',
    ), load_config=lambda: list(fleet))


def test_callsign_and_actor_are_saved_without_exposing_other_event_data(tmp_path):
    store = registry(tmp_path)
    candidate = announce(store, 12)
    fleet = []
    store.submit_decision(candidate.candidate_id, FleetCandidateAcceptRequest(pos_id=12, callsign=' Scout '),
                          load_config=lambda: fleet, save_config=lambda rows: fleet.extend(rows),
                          validate_and_process_config=lambda rows: {'updated_config': rows}, actor='pilot')
    assert fleet[0]['callsign'] == 'Scout'
    reopened = registry(tmp_path)
    history = reopened.enrollment_history(runtime_mode='real', limit=10)
    event = next(row for row in history['events'] if row['action'] == 'accepted')
    assert event['actor'] == 'pilot' and event['hw_id'] == '12' and event['timestamp'] > 0
    assert set(event) == {'timestamp', 'action', 'candidate_id', 'hw_id', 'actor'}
    assert not reopened.enrollment_history(runtime_mode='sitl')['events']


@pytest.mark.parametrize('callsign', ['a' * 65, 'bad\nname', 'bad\u200bname'])
def test_callsign_uses_the_project_text_contract(callsign):
    with pytest.raises(ValidationError):
        FleetCandidateAcceptRequest(pos_id=12, callsign=callsign)


def test_correcting_a_boards_id_preserves_claim_until_explicit_old_candidate_rejection(tmp_path):
    from schemas import FleetCandidateState
    store = registry(tmp_path)
    old = announce(store, 1)
    new = announce(store, 2)
    assert new.registration_state.value == 'conflict'
    store.update_candidate_state(old.candidate_id, new_state=FleetCandidateState.REJECTED, load_config=lambda: [])
    assert store.get_candidate(new.candidate_id, load_config=lambda: []).registration_state.value == 'pending_operator_review'
    assert registry(tmp_path).get_candidate(old.candidate_id, load_config=lambda: []).registration_state.value == 'rejected'


def test_different_boards_same_id_are_still_a_conflict(tmp_path):
    store = registry(tmp_path)
    announce(store, 1, 'first')
    second = announce(store, 1, 'second')
    assert second.registration_state.value == 'conflict'


def test_history_is_bounded_and_ignores_torn_tail_and_private_payload(tmp_path):
    store = registry(tmp_path)
    candidate = announce(store, 12)
    with store.events_path.open('a') as stream:
        for i in range(120):
            stream.write(json.dumps({'candidate_id': candidate.candidate_id, 'timestamp': i + 1,
                                    'event_type': 'candidate.rejected', 'actor': 'pilot',
                                    'payload': {'runtime_mode': 'real', 'hw_id': '12', 'secret': 'private'}}) + '\n')
        stream.write('{"incomplete":')
    result = store.enrollment_history(runtime_mode='real', limit=5)
    assert len(result['events']) == 5
    assert [row['timestamp'] for row in result['events']] == [120, 119, 118, 117, 116]
    assert 'private' not in json.dumps(result)


def test_history_http_requires_admin_and_caps_the_response(tmp_path):
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from api_routes.fleet_candidates import create_fleet_candidates_router
    store = registry(tmp_path)
    announce(store, 12)
    app = FastAPI()

    @app.middleware('http')
    async def authentication(request: Request, call_next):
        request.state.mds_auth_context = {'role': request.headers.get('x-test-role', 'viewer')}
        return await call_next(request)

    app.include_router(create_fleet_candidates_router(SimpleNamespace(fleet_candidate_registry=store)))
    with TestClient(app) as client:
        assert client.get('/api/v1/fleet/candidates/history?runtime_mode=real').status_code == 403
        result = client.get('/api/v1/fleet/candidates/history?runtime_mode=real', headers={'x-test-role': 'admin'})
        assert result.status_code == 200 and result.headers['cache-control'] == 'no-store'
        assert client.get('/api/v1/fleet/candidates/history?limit=101', headers={'x-test-role': 'admin'}).status_code == 422


def test_historical_accept_receipt_without_callsign_replays_original_actor(tmp_path):
    """An optional field added after a lost response must not invalidate its receipt."""
    import sqlite3
    from tests.test_enrollment_decision_sqlite import _seed, _open, _request, CANDIDATE
    from fleet_candidates import FleetCandidateConflictError

    store, registry = _seed(tmp_path, 'accept')
    request = _request('accept')

    def submit(current_store, current_registry, payload, actor):
        return current_registry.submit_decision(
            CANDIDATE, payload, load_config=lambda: current_store.read('fleet'),
            save_config=lambda rows: current_store.write('fleet', rows),
            validate_and_process_config=lambda rows: {'updated_config': rows}, actor=actor)

    submit(store, registry, request, 'original-operator')
    # Model the persisted request schema from the release before optional callsign.
    with sqlite3.connect(tmp_path / 'station.sqlite3') as database:
        database.execute("UPDATE replacement_receipts SET payload=json_remove(payload, '$.request.callsign')")
    store, registry = _open(tmp_path)
    before = registry.events_path.read_bytes()
    _, _, replayed = submit(store, registry, request, 'retrying-operator')
    assert replayed and registry.events_path.read_bytes() == before
    accepted = next(row for row in registry.enrollment_history()['events'] if row['action'] == 'accepted')
    assert accepted['actor'] == 'original-operator'
    with pytest.raises(FleetCandidateConflictError):
        submit(store, registry, _request('accept', callsign='different'), 'retrying-operator')


@pytest.mark.parametrize('changes', [
    {'candidate_id': []}, {'candidate_id': ''}, {'timestamp': True},
    {'timestamp': -1}, {'timestamp': {'private': 'hidden'}},
    {'actor': {'private': 'hidden'}}, {'actor': ' '}, {'actor': 'a' * 257},
    {'payload': {'hw_id': {'private': 'hidden'}}}, {'payload': {'hw_id': True}},
    {'payload': {'runtime_mode': {'private': 'hidden'}}},
])
def test_history_skips_malformed_metadata_without_rewriting_journal(tmp_path, changes):
    from enrollment_history import read_enrollment_history
    row = {'event_type': 'candidate.accepted', 'candidate_id': 'board',
           'timestamp': 1, 'actor': 'pilot', 'payload': {'hw_id': 12, 'runtime_mode': 'real'}}
    path = tmp_path / 'history.jsonl'
    path.write_text(json.dumps({**row, **changes}) + '\n')
    before = path.read_bytes()
    assert read_enrollment_history(path, {})['events'] == []
    assert path.read_bytes() == before


def test_history_normalizes_scalar_identity_and_allows_unknown_actor(tmp_path):
    from enrollment_history import read_enrollment_history
    path = tmp_path / 'history.jsonl'
    path.write_text(json.dumps({'event_type': 'candidate.accepted', 'candidate_id': 'board',
                               'timestamp': 1, 'payload': {'hw_id': 12, 'runtime_mode': 'real'}}) + '\n')
    row = read_enrollment_history(path, {}, runtime_mode='real')['events'][0]
    assert row['hw_id'] == '12' and row['actor'] is None
