"""Scheduler execution outcomes reach the same durable command owner."""
from contextlib import closing
import json
import sqlite3
from types import SimpleNamespace

from src.drone_setup import DroneSetup
from src.node_command_history import NodeCommandHistory


def history_row(history):
    with closing(sqlite3.connect(history.path)) as db:
        return db.execute('SELECT phase,response FROM commands WHERE command_id=?', ('flight',)).fetchone()


def setup_with_history(tmp_path):
    history = NodeCommandHistory('1', path=tmp_path / 'node-command-1.sqlite3')
    history.reserve('flight', 'fingerprint')
    config = SimpleNamespace(mission=0, state=0, trigger_time=42,
                             current_command_id='flight', hw_id=1)
    setup = DroneSetup(SimpleNamespace(trigger_sooner_seconds=4), config,
                       command_history=history)
    return setup, history


def test_terminal_scheduler_observation_is_persisted_before_reporting(tmp_path):
    setup, history = setup_with_history(tmp_path)
    setup._remember_recent_command('flight', mission_type=101, trigger_time=42,
                                   phase='completed')
    phase, receipt = history_row(history)
    assert phase == 'completed'
    assert receipt is None


def test_settlement_write_failure_is_retained_for_scheduler_retry(tmp_path, monkeypatch):
    setup, history = setup_with_history(tmp_path)
    original = history.settle
    monkeypatch.setattr(history, 'settle', lambda *args, **kwargs: (_ for _ in ()).throw(OSError('offline')))
    setup._remember_recent_command('flight', mission_type=101, trigger_time=42,
                                   phase='failed')
    assert history.pending_settlement_count == 1
    assert history_row(history)[0] == 'processing'
    monkeypatch.setattr(history, 'settle', original)
    assert history.flush_pending_settlements() is True
    assert history_row(history)[0] == 'failed'
