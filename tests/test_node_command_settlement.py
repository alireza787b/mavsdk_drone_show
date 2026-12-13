"""Durable settlement preserves command identity and the original HTTP receipt."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import sqlite3
import threading

import pytest
from src.node_command_history import NodeCommandHistory


@pytest.fixture
def journal(tmp_path):
    owner = NodeCommandHistory('1', path=tmp_path / 'history.sqlite3')
    owner.reserve('accepted-id', 'semantic-fingerprint')
    return owner


def row(owner):
    with closing(sqlite3.connect(owner.path)) as db:
        return db.execute('SELECT command_id,fingerprint,phase,response FROM commands').fetchone()


def ack():
    return dict(status='accepted', command_id='accepted-id', mission_type=101, trigger_time=0,
                hw_id='1', pos_id=1, current_state=0, new_state=1, message='Original acceptance', timestamp=1)


def test_late_pending_ack_cannot_overwrite_a_terminal_phase(journal):
    original = ack()
    journal.save('accepted-id', 'completed', original)
    journal.save('accepted-id', 'pending', {**original, 'message': 'Late callback'})
    assert row(journal)[2:] == ('completed', json.dumps(original, allow_nan=False))


def test_settlement_before_ack_retains_phase_and_original_receipt(journal):
    assert journal.settle('accepted-id', 'completed', mission_type=101, trigger_time=0)
    assert row(journal)[2:] == ('completed', None)
    journal.save('accepted-id', 'pending', ack())
    assert row(journal)[2:] == ('completed', json.dumps(ack(), allow_nan=False))


def test_settlement_after_ack_does_not_replace_receipt_fields(journal):
    journal.save('accepted-id', 'pending', ack())
    assert journal.settle('accepted-id', 'failed', mission_type=101, trigger_time=0)
    assert row(journal)[2:] == ('failed', json.dumps(ack(), allow_nan=False))
    assert journal.settle('accepted-id', 'failed', mission_type=101, trigger_time=0)
    assert row(journal)[1] == 'semantic-fingerprint'


def test_unreserved_work_never_creates_a_consumed_identity(journal):
    assert not journal.settle('legacy-unreserved', 'completed', mission_type=101, trigger_time=0)
    with closing(sqlite3.connect(journal.path)) as db:
        assert db.execute('SELECT count(*) FROM commands').fetchone()[0] == 1


def test_conflicting_verified_terminal_result_preserves_first(journal):
    journal.settle('accepted-id', 'completed', mission_type=101, trigger_time=0)
    with pytest.raises(ValueError, match='terminal|settle|conflict'):
        journal.settle('accepted-id', 'failed', mission_type=101, trigger_time=0)
    assert row(journal)[2] == 'completed'


def test_mismatched_mission_cannot_settle_another_command(journal):
    journal.save('accepted-id', 'pending', ack())
    with pytest.raises(ValueError, match='mission|metadata|identity'):
        journal.settle('accepted-id', 'completed', mission_type=104, trigger_time=0)
    assert row(journal)[2] == 'pending'


def test_cleanup_uncertainty_is_retained_as_its_existing_phase(journal):
    journal.settle('accepted-id', 'superseded_cleanup_unconfirmed', mission_type=101, trigger_time=0)
    journal.save('accepted-id', 'pending', ack())
    assert row(journal)[2] == 'superseded_cleanup_unconfirmed'


def test_sqlite_serializes_receipt_and_settlement_from_distinct_owners(journal):
    second = NodeCommandHistory('1', path=journal.path)
    barrier = threading.Barrier(2)
    def receipt():
        barrier.wait(2)
        journal.save('accepted-id', 'pending', ack())
    def settled():
        barrier.wait(2)
        second.settle('accepted-id', 'completed', mission_type=101, trigger_time=0)
    with ThreadPoolExecutor(2) as pool:
        first, other = pool.submit(receipt), pool.submit(settled)
        first.result(3)
        other.result(3)
    assert row(journal)[2:] == ('completed', json.dumps(ack(), allow_nan=False))


def test_failed_local_write_retains_observation_and_retry_only_persists(journal, monkeypatch):
    journal.save('accepted-id', 'pending', ack())
    settle = journal.settle
    attempts = []
    def unavailable(*args, **kwargs):
        attempts.append((args, kwargs))
        raise sqlite3.OperationalError('storage unavailable')
    monkeypatch.setattr(journal, 'settle', unavailable)
    assert journal.observe_settlement('accepted-id', 'completed', mission_type=101, trigger_time=0) is False
    assert journal.pending_settlement_count == 1
    assert row(journal)[2] == 'pending'
    monkeypatch.setattr(journal, 'settle', settle)
    assert journal.flush_pending_settlements() is True
    assert journal.pending_settlement_count == 0
    assert row(journal)[2:] == ('completed', json.dumps(ack(), allow_nan=False))
    assert len(attempts) == 1


def test_an_inflight_write_remains_owned_until_commit(journal, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    settle = journal.settle
    def held(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return settle(*args, **kwargs)
    monkeypatch.setattr(journal, 'settle', held)
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(journal.observe_settlement, 'accepted-id', 'completed', mission_type=101, trigger_time=0)
        try:
            assert entered.wait(1)
            assert journal.pending_settlement_count == 1
            assert journal.flush_pending_settlements() is False
            assert row(journal)[2] == 'processing'
        finally:
            release.set()
        assert result.result(3) is True
    assert journal.pending_settlement_count == 0


def test_conflicting_pending_observation_cannot_replace_the_first(journal, monkeypatch):
    def unavailable(*args, **kwargs):
        raise OSError('storage unavailable')
    settle = journal.settle
    monkeypatch.setattr(journal, 'settle', unavailable)
    journal.observe_settlement('accepted-id', 'completed', mission_type=101, trigger_time=0)
    with pytest.raises(ValueError, match='conflict|Conflicting'):
        journal.observe_settlement('accepted-id', 'failed', mission_type=101, trigger_time=0)
    monkeypatch.setattr(journal, 'settle', settle)
    journal.flush_pending_settlements()
    assert row(journal)[2] == 'completed'


def test_duplicate_observation_during_an_inflight_write_is_idempotent(journal, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    settle = journal.settle
    def held(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return settle(*args, **kwargs)
    monkeypatch.setattr(journal, 'settle', held)
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(journal.observe_settlement, 'accepted-id', 'completed', mission_type=101, trigger_time=0)
        try:
            assert entered.wait(1)
            assert journal.observe_settlement('accepted-id', 'completed', mission_type=101, trigger_time=0) is False
            assert journal.pending_settlement_count == 1
        finally:
            release.set()
        assert result.result(3) is True
    assert journal.pending_settlement_count == 0


def test_installed_missing_reserved_row_remains_unsettled(journal):
    installed = NodeCommandHistory('1', path=journal.path, require_existing=True)
    with sqlite3.connect(journal.path) as db:
        db.execute('DELETE FROM commands')
    assert installed.observe_settlement('accepted-id', 'completed', mission_type=101, trigger_time=0) is False
    assert installed.pending_settlement_count == 1
    assert installed.get('accepted-id') is None
