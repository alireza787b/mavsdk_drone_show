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


def test_late_same_session_data_rejoins_only_after_stability_and_advancing_samples():
    w = LeaderRecoveryWindow(started_at=100, wait_sec=10, stable_sec=1, keep_waiting=True)
    assert w.observe(now=110.854, ready=True, sample_time=(110.854, 110.854)) == 'waiting'
    assert w.observe(now=111.9, ready=True, sample_time=(110.854, 110.854)) == 'waiting'
    assert w.observe(now=112, ready=True, sample_time=(112, 112)) == 'recovered'


def test_intermittent_data_restarts_stability_even_after_long_hold():
    w = LeaderRecoveryWindow(started_at=100, wait_sec=10, stable_sec=1, keep_waiting=True)
    assert w.observe(now=170, ready=True, sample_time=(170, 170)) == 'waiting'
    assert w.observe(now=170.8, ready=False) == 'waiting'
    assert w.observe(now=171, ready=True, sample_time=(171, 171)) == 'waiting'
    assert w.observe(now=171.9, ready=True, sample_time=(171.9, 171.9)) == 'waiting'
    assert w.observe(now=172.01, ready=True, sample_time=(172, 172)) == 'recovered'


def test_override_cancels_long_hold_even_when_new_data_arrives():
    w = LeaderRecoveryWindow(started_at=100, wait_sec=10, stable_sec=1, keep_waiting=True)
    assert w.observe(now=170, ready=True, sample_time=(170, 170)) == 'waiting'
    assert w.observe(now=172, ready=True, cancelled=True, sample_time=(172, 172)) == 'cancelled'
    assert w.observe(now=173, ready=True, sample_time=(173, 173)) == 'cancelled'
