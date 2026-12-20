"""Administrative connection approval cannot outlive conflicting enrollment evidence."""
from unittest.mock import patch

import pytest

from endpoint_policy_source import StationEndpointPolicies
from presence import resolve_presence_thresholds
from schemas import FleetCandidateAnnounceRequest
from src.enrollment_endpoints import ConnectionUpdate
from tests.test_enrollment_connections import identify
from tests.test_enrollment_decision_sqlite import CANDIDATE, _request, _seed, _submit
from tests.test_fleet_candidate_registry import _announce_interface_heartbeat, _interface_heartbeat


@pytest.fixture
def approved(tmp_path, monkeypatch):
    clock = [1_800_000_000_000]
    monkeypatch.setattr('fleet_candidates._now_ms', lambda: clock[0])
    store, registry = _seed(tmp_path, 'accept')
    _submit(store, registry, 'accept', _request('accept'))
    review = registry.inspect_connections(CANDIDATE)
    registry.save_connections(CANDIDATE, ConnectionUpdate(expected_revision=review.revision,
        backup_ip='10.1.1.18', enabled=True), identify=identify, actor='operator')
    return clock, store, registry, StationEndpointPolicies(registry)


def test_warm_cache_observes_conflicting_hw_announcement_without_database_write(approved):
    _, store, registry, cache = approved
    assert cache.get('18', '192.0.2.18') is not None
    stamp = store.path.stat().st_mtime_ns
    registry.announce_candidate(FleetCandidateAnnounceRequest(
        node_uuid='another-board', hw_id='18', runtime_mode='sitl'), load_config=lambda: store.read('fleet'))
    assert store.path.stat().st_mtime_ns == stamp
    assert cache.get('18', '192.0.2.18') is None


def test_warm_cache_tracks_report_conflict_expiry_and_unchanged_renewal(approved):
    clock, store, registry, cache = approved
    live_ms = int(resolve_presence_thresholds().live_sec * 1000)
    def heartbeat(observed):
        return _interface_heartbeat(observed, hw='19', node='another-board', runtime_mode='sitl', lan='10.1.1.18')
    load = lambda: store.read('fleet')
    _announce_interface_heartbeat(registry, heartbeat(clock[0]), load)
    with patch.object(registry, 'control_policy_snapshot', wraps=registry.control_policy_snapshot) as rebuild:
        assert cache.for_address('10.1.1.18') is not None
        first = clock[0]
        registry.observe_heartbeat(heartbeat(first), load_config=load)
        assert cache.for_address('10.1.1.18') is None
        count = rebuild.call_count
        clock[0] += 5_000
        # The source observed this a second before it reached the station.
        renewed = clock[0] - 1_000
        registry.observe_heartbeat(heartbeat(renewed), load_config=load)
        clock[0] = first + live_ms + 1
        assert cache.for_address('10.1.1.18') is None
        assert rebuild.call_count == count
        clock[0] = renewed + live_ms
        assert cache.for_address('10.1.1.18') is None
        clock[0] += 1
        assert cache.for_address('10.1.1.18') is not None
        assert rebuild.call_count == count + 1
        for _ in range(10):
            assert cache.get('18', '192.0.2.18') is not None
        assert rebuild.call_count == count + 1


def test_changed_claim_and_station_clock_stay_consistent_with_enrollment(approved):
    clock, store, registry, cache = approved
    load = lambda: store.read('fleet')
    def heartbeat(address):
        return _interface_heartbeat(clock[0], hw='19', node='another-board', runtime_mode='sitl', lan=address)

    first = clock[0]
    _announce_interface_heartbeat(registry, heartbeat('10.1.1.18'), load)
    registry.observe_heartbeat(heartbeat('10.1.1.18'), load_config=load)
    assert cache.get('18', '192.0.2.18') is None
    clock[0] = first - 1
    assert cache.get('18', '192.0.2.18') is not None
    clock[0] = first
    assert cache.get('18', '192.0.2.18') is None
    clock[0] += 1
    registry.observe_heartbeat(heartbeat('10.1.1.19'), load_config=load)
    assert cache.get('18', '192.0.2.18') == registry.get_control_policy('18', '192.0.2.18')
    assert cache.for_address('10.1.1.18') is not None
