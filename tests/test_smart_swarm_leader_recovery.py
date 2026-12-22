import pytest

from smart_swarm_src.leader_recovery import LeaderRecoveryWindow


def window():
    return LeaderRecoveryWindow(started_at=100, wait_sec=10, stable_sec=1)


def test_recovery_needs_continuous_good_evidence():
    w = window()
    assert w.observe(now=102, ready=True) == 'waiting'
    assert w.observe(now=102.9, ready=False) == 'waiting'
    assert w.observe(now=103, ready=True) == 'waiting'
    assert w.observe(now=103.9, ready=True) == 'waiting'
    assert w.observe(now=104.01, ready=True) == 'recovered'


def test_late_packets_do_not_restart_expired_window():
    w = window()
    assert w.observe(now=110, ready=True) == 'expired'
    assert w.observe(now=112, ready=True) == 'expired'


def test_takeover_wins_over_simultaneous_recovery():
    w = window()
    w.observe(now=101, ready=True)
    assert w.observe(now=102.1, ready=True, cancelled=True) == 'cancelled'
    assert w.observe(now=103, ready=True) == 'cancelled'


@pytest.mark.parametrize('wait,stable', [(0, 1), (1, 1), (10, 0), (float('nan'), 1), (10, float('inf'))])
def test_invalid_timing_is_rejected(wait, stable):
    with pytest.raises(ValueError):
        LeaderRecoveryWindow(started_at=100, wait_sec=wait, stable_sec=stable)


def bounded():
    # Hold begins at 105; permission is anchored to source time 100, not Hold.
    return LeaderRecoveryWindow(started_at=105, wait_sec=10, stable_sec=1,
                                keep_waiting=True, auto_rejoin_deadline=115)


def test_fresh_advancing_data_can_rejoin_before_absolute_cutoff():
    w = bounded()
    assert w.observe(now=112, ready=True, sample_time=(112, 112)) == 'waiting'
    assert w.observe(now=113.01, ready=True, sample_time=(113, 113)) == 'recovered'


@pytest.mark.parametrize('age', [115, 115.001, 160])
def test_fresh_data_at_or_after_cutoff_never_revives_recovery(age):
    w = bounded()
    assert w.observe(now=114, ready=True, sample_time=(114, 114)) == 'waiting'
    assert w.observe(now=age, ready=True, sample_time=(age, age)) == 'review_required'
    assert w.observe(now=age+1, ready=True, sample_time=(age+1, age+1)) == 'review_required'


def test_interruption_resets_stability_without_extending_permission():
    w = bounded()
    w.observe(now=112, ready=True, sample_time=(112, 112))
    assert w.observe(now=112.8, ready=False) == 'waiting'
    assert w.observe(now=114.5, ready=True, sample_time=(114.5, 114.5)) == 'waiting'
    assert w.observe(now=115.6, ready=True, sample_time=(115.6, 115.6)) == 'review_required'


def test_override_wins_even_at_expiry_with_restored_data():
    w = bounded()
    assert w.observe(now=115, ready=True, cancelled=True, sample_time=(115, 115)) == 'cancelled'
    assert w.observe(now=116, ready=True, sample_time=(116, 116)) == 'cancelled'


def test_frozen_component_or_clock_rollback_cannot_complete_stability():
    w = bounded()
    w.observe(now=106, ready=True, sample_time=(106, 106))
    assert w.observe(now=107.2, ready=True, sample_time=(107.2, 106)) == 'waiting'
    assert w.observe(now=107.3, ready=True, sample_time=(105, 107.3)) == 'waiting'
    assert w.observe(now=107.5, ready=True, sample_time=(107.5, 107.5)) == 'waiting'


@pytest.mark.parametrize('deadline', [float('nan'), float('inf')])
def test_nonfinite_explicit_cutoff_rejected(deadline):
    with pytest.raises(ValueError):
        LeaderRecoveryWindow(started_at=100, wait_sec=10, stable_sec=1,
                             auto_rejoin_deadline=deadline)
