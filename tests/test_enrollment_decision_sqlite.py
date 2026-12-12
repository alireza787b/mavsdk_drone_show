"""Accept/Recover commit, crash recovery and operator retries on a disposable station."""
import json
import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest

from fleet_candidates import FleetCandidateConflictError, FleetCandidateRegistry
from schemas import (
    FleetCandidateAcceptRequest, FleetCandidateAnnounceRequest, FleetCandidateRecoverRequest, FleetCandidateState,
)
from src.project_data.active_station import ActiveStationStore, build_staged_database


FLEET = [{"hw_id": 12, "pos_id": 4, "ip": "192.0.2.12", "serial_port": "COM4", "site_field": "kept"},
         {"hw_id": 30, "pos_id": 5, "ip": "192.0.2.30"}]
FORMATION = [{"hw_id": 12, "follow": 0}, {"hw_id": 30, "follow": 12}]
CANDIDATE = 'sitl:reviewed-node'
KEY = UUID('be6169ed-2580-47b5-93e8-82afeda6c95c')
EXIT_CODE = 83


def _open(root):
    store = ActiveStationStore(root / 'station.sqlite3', 'sitl')
    registry = FleetCandidateRegistry(root / 'state.json', root / 'events.jsonl', station_store=store)
    return store, registry


def _announce(store, registry, hw_id, node):
    return registry.announce_candidate(FleetCandidateAnnounceRequest(
        runtime_mode='sitl', node_uuid=node, hw_id=str(hw_id), primary_control_ip=f'192.0.2.{hw_id}',
    ), load_config=lambda: store.read('fleet'))


def _seed(root, action):
    database = root / 'station.sqlite3'
    database.touch()
    build_staged_database(database, 'sitl', FLEET, FORMATION)
    store, registry = _open(root)
    _announce(store, registry, 18 if action == 'accept' else 12, 'reviewed-node')
    with registry.events_path.open('ab') as journal:
        journal.write(b'{ "event_type":"historic" }\n')
    return store, registry


def _request(action, key=KEY, **changes):
    fields = {'request_id': key} if key is not None else {}
    if action == 'accept':
        return FleetCandidateAcceptRequest(**{'pos_id': 2, 'mavlink_port': 14553, **fields, **changes})
    return FleetCandidateRecoverRequest(**{'ip': '192.0.2.112', 'serial_port': 'COM7', **fields, **changes})


def _submit(store, registry, action, request, candidate=CANDIDATE):
    operation = registry.accept_candidate if action == 'accept' else registry.recover_candidate
    return operation(candidate, request, load_config=lambda: store.read('fleet'),
                     save_config=lambda fleet: store.write('fleet', fleet),
                     validate_and_process_config=lambda fleet: {
                         'updated_config': fleet, 'summary': {'missing_trajectories_count': 1},
                     })


def _expected_fleet(action):
    if action == 'accept':
        return [*FLEET, {'hw_id': 18, 'pos_id': 2, 'ip': '192.0.2.18', 'mavlink_port': 14553,
                         'serial_port': '', 'baudrate': 0}]
    return [{**FLEET[0], 'ip': '192.0.2.112', 'serial_port': 'COM7'}, FLEET[1]]


def _disk(store, registry):
    return store.read_pair(), registry.state_path.read_bytes(), registry.events_path.read_bytes()


def _crash(root, action, phase, key, candidate):
    store, registry = _open(root)

    def stop(*args):
        os._exit(EXIT_CODE)

    if phase == 'before_commit':
        record_receipt = store.record_receipt

        def stop_before_commit(*args):
            record_receipt(*args)
            stop()

        store.record_receipt = stop_before_commit
    elif phase == 'after_commit':
        registry._persist_state_locked = stop
    elif phase == 'torn_event':
        def partial_event(receipt):
            with registry.events_path.open('ab') as output:
                output.write((b'\n' if receipt['separator'] else b'') + json.dumps(receipt['event'], sort_keys=True).encode()[:30])
            stop()

        registry._deliver_event_locked = partial_event
    elif phase == 'after_event':
        store.finish_receipt = stop
    _submit(store, registry, action, _request(action, key), candidate)
    if phase == 'lost_reply':
        stop()


def _terminate_writer(root, action, phase, key=KEY, candidate=CANDIDATE):
    writer = multiprocessing.get_context('fork').Process(target=_crash, args=(root, action, phase, key, candidate))
    writer.start()
    writer.join(10)
    if writer.is_alive():
        writer.kill()
        writer.join()
    assert writer.exitcode == EXIT_CODE


@pytest.mark.parametrize('action,decision,event', [('accept', 'accepted_as_new', 'candidate.accepted'),
                                                 ('recover', 'recovered_existing', 'candidate.recovered')])
@pytest.mark.parametrize('phase', ['before_commit', 'after_commit', 'torn_event', 'after_event', 'lost_reply'])
def test_crash_then_retry_saves_one_decision(tmp_path, action, decision, event, phase):
    store, registry = _seed(tmp_path, action)
    before = _disk(store, registry)
    _terminate_writer(tmp_path, action, phase)

    if phase == 'before_commit':
        assert _disk(store, registry) == before
        assert not store.pending_receipts()
    else:
        assert store.read_pair() == (_expected_fleet(action), FORMATION)
        if phase == 'after_commit':
            assert _disk(store, registry)[1:] == before[1:]
        assert len(store.pending_receipts()) == (0 if phase == 'lost_reply' else 1)

    store, registry = _open(tmp_path)
    after_restart = _disk(store, registry)
    assert not store.pending_receipts()
    if phase == 'before_commit':
        assert after_restart == before
    else:
        assert json.loads(after_restart[1])['candidates'][0]['resolution'] == decision
        assert json.loads(after_restart[2].splitlines()[-1])['event_type'] == event

    candidate, warnings = _submit(store, registry, action, _request(action))
    durable = _disk(store, registry)
    assert candidate.registration_state.value == 'accepted' and candidate.resolution == decision
    assert len(warnings) == 1 and '1 trajectory' in warnings[0]
    assert durable[0] == (_expected_fleet(action), FORMATION)
    assert durable[2].startswith(before[2])
    events = [json.loads(line) for line in durable[2].splitlines()]
    assert 'candidate.announced' in [entry['event_type'] for entry in events]
    assert 'historic' in [entry['event_type'] for entry in events]
    assert [entry['event_type'] for entry in events if entry['event_type'] == event] == [event]
    assert events[-1]['payload'] == candidate.model_dump(mode='json')
    if phase != 'before_commit':
        assert durable == after_restart
    store, registry = _open(tmp_path)
    assert _submit(store, registry, action, _request(action)) == (candidate, warnings)
    assert _disk(store, registry) == durable and not store.pending_receipts()


@pytest.mark.parametrize('action', ['accept', 'recover'])
def test_legacy_request_is_projected_after_restart(tmp_path, action):
    _seed(tmp_path, action)
    _terminate_writer(tmp_path, action, 'after_commit', key=None)
    store, registry = _open(tmp_path)
    current = json.loads(registry.state_path.read_text())['candidates'][0]
    assert current['registration_state'] == 'accepted'
    events = [json.loads(line) for line in registry.events_path.read_bytes().splitlines()]
    expected_event = {'accept': 'candidate.accepted', 'recover': 'candidate.recovered'}[action]
    assert 'candidate.announced' in [entry['event_type'] for entry in events]
    assert 'historic' in [entry['event_type'] for entry in events]
    assert [entry['event_type'] for entry in events if entry['event_type'] == expected_event] == [expected_event]
    assert store.read_pair() == (_expected_fleet(action), FORMATION) and not store.pending_receipts()


def test_recover_a_b_a_distinguishes_replay_from_new_decision(tmp_path):
    store, registry = _seed(tmp_path, 'recover')
    request_a = _request('recover'); request_b = _request('recover', uuid4(), serial_port='COM8')
    original = _submit(store, registry, 'recover', request_a)
    _submit(store, registry, 'recover', request_b)
    store, registry = _open(tmp_path)
    after_b = _disk(store, registry)
    assert after_b[0][0][0]['serial_port'] == 'COM8'
    assert _submit(store, registry, 'recover', request_a) == original
    assert _disk(store, registry) == after_b
    _submit(store, registry, 'recover', _request('recover', uuid4()))
    assert store.read_pair() == (_expected_fleet('recover'), FORMATION)
    events = [json.loads(line) for line in registry.events_path.read_text().splitlines()]
    assert 'candidate.announced' in [e['event_type'] for e in events]
    assert 'historic' in [e['event_type'] for e in events]
    assert [e['event_type'] for e in events if e['event_type'] == 'candidate.recovered'] == ['candidate.recovered'] * 3


@pytest.mark.parametrize('phase', ['before_commit', 'after_commit', 'torn_event', 'after_event', 'lost_reply'])
def test_reinstalled_receiver_owns_slot_after_recovery_and_retry(tmp_path, phase):
    store, registry = _seed(tmp_path, 'accept')
    load = lambda: store.read('fleet')
    original = _announce(store, registry, 12, 'original')
    original_request = _request('recover', uuid4(), ip='192.0.2.12')
    historical = _submit(store, registry, 'recover', original_request, original.candidate_id)
    for state in (FleetCandidateState.IGNORED, FleetCandidateState.REJECTED):
        inactive = _announce(store, registry, 12, state.value)
        registry.update_candidate_state(inactive.candidate_id, new_state=state, load_config=load)
    replacement = _announce(store, registry, 12, 'reinstalled')
    before = _disk(store, registry)
    _terminate_writer(tmp_path, 'recover', phase, candidate=replacement.candidate_id)
    store, registry = _open(tmp_path)
    if phase == 'before_commit':
        assert _disk(store, registry) == before
    recovered, _ = _submit(store, registry, 'recover', _request('recover'), replacement.candidate_id)
    durable = _disk(store, registry)
    assert _submit(store, registry, 'recover', original_request, original.candidate_id) == historical
    assert _disk(store, registry) == durable
    with registry.enrolled_receiver('12', runtime_mode='sitl', load_config=load) as (receiver, row):
        assert receiver.node_uuid == recovered.node_uuid == 'reinstalled'
        assert receiver.heartbeat_status == 'unknown'
        assert row == _expected_fleet('recover')[0]
    assert store.read_pair() == (_expected_fleet('recover'), FORMATION)
    assert not store.pending_receipts()
    events = [json.loads(line) for line in durable[2][len(before[2]):].splitlines()]
    assert [entry['event_type'] for entry in events] == ['candidate.recovered']
    assert events[0]['superseded_candidate_ids'] == [original.candidate_id]
    assert _announce(store, registry, 12, 'original').registration_state == FleetCandidateState.SUPERSEDED
    for state in (FleetCandidateState.IGNORED, FleetCandidateState.REJECTED):
        assert registry.get_candidate(f'sitl:{state.value}', load_config=load).registration_state == state
    with pytest.raises(FleetCandidateConflictError, match='superseded'):
        _submit(store, registry, 'recover', _request('recover', uuid4()), original.candidate_id)


@pytest.mark.parametrize('collision', ['payload', 'action', 'candidate'])
def test_key_cannot_authorize_another_decision(tmp_path, collision):
    store, registry = _seed(tmp_path, 'recover')
    second = _announce(store, registry, 30, 'other')
    _submit(store, registry, 'recover', _request('recover'))
    before = _disk(store, registry)
    action = 'accept' if collision == 'action' else 'recover'
    request = _request(action, **({'notes': 'new decision'} if collision == 'payload' else {}))
    with pytest.raises(FleetCandidateConflictError):
        _submit(store, registry, action, request, candidate=second.candidate_id if collision == 'candidate' else CANDIDATE)
    assert _disk(store, registry) == before and not store.pending_receipts()


def test_competing_accepts_recheck_address_ownership(tmp_path):
    store, registry = _seed(tmp_path, 'accept')
    second = _announce(store, registry, 19, 'second')
    ready = Barrier(2)

    def accept(candidate, slot):
        request = _request('accept', uuid4(), pos_id=slot, ip='192.0.2.188')
        ready.wait(timeout=5)
        try:
            _submit(store, registry, 'accept', request, candidate)
        except FleetCandidateConflictError as error:
            return str(error)
        return 'accepted'

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(accept, (CANDIDATE, second.candidate_id), (2, 3)))
    assert results.count('accepted') == 1
    assert any('assigned to H' in result for result in results)
    store, registry = _open(tmp_path)
    fleet, formation = store.read_pair()
    assert len(fleet) == len(FLEET) + 1 and formation == FORMATION
    assert sum(row['ip'] == '192.0.2.188' for row in fleet) == 1
    journal = registry.events_path.read_text().splitlines()
    assert sum(json.loads(line)['event_type'] == 'candidate.accepted' for line in journal) == 1


def test_readback_distinguishes_an_unknown_decision_from_the_wrong_aircraft(tmp_path):
    store, registry = _seed(tmp_path, 'accept')
    assert registry.get_decision_receipt(CANDIDATE, KEY) is None
    _submit(store, registry, 'accept', _request('accept'))
    durable = _disk(store, registry)
    assert registry.get_decision_receipt(CANDIDATE, KEY) == {
        'candidate_id': CANDIDATE, 'request_id': KEY, 'action': 'accept',
        'warnings': ['1 trajectory file warning(s) remain after acceptance'],
    }
    assert _disk(store, registry) == durable
    other = _announce(store, registry, 19, 'unrelated')
    with pytest.raises(FleetCandidateConflictError):
        registry.get_decision_receipt(other.candidate_id, KEY)


def test_keyed_decisions_require_a_matching_sqlite_station(tmp_path):
    store, registry = _seed(tmp_path, 'accept')
    other = registry.announce_candidate(FleetCandidateAnnounceRequest(
        runtime_mode='real', node_uuid='other-mode', hw_id='55', primary_control_ip='192.0.2.55',
    ), load_config=lambda: [])
    for target, candidate in ((registry, other.candidate_id),
                              (FleetCandidateRegistry(registry.state_path, registry.events_path), CANDIDATE)):
        before = _disk(store, registry)
        with pytest.raises(FleetCandidateConflictError):
            _submit(store, target, 'accept', _request('accept'), candidate)
        with pytest.raises(FleetCandidateConflictError):
            target.get_decision_receipt(candidate, KEY)
        assert _disk(store, registry) == before
