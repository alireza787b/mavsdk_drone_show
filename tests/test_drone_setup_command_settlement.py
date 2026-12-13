"""Scheduler execution outcomes reach the same durable command owner."""
from contextlib import closing
import pytest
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


async def test_terminal_scheduler_observation_is_persisted_before_reporting(tmp_path):
    setup, history = setup_with_history(tmp_path)
    setup._remember_recent_command('flight', mission_type=101, trigger_time=42,
                                   phase='completed')
    await setup._flush_command_settlements()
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


async def test_retired_report_task_stays_owned_until_callback_finishes(tmp_path):
    import asyncio
    setup, history = setup_with_history(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    async def report(**kwargs):
        entered.set()
        await release.wait()
    setup._report_execution_to_gcs = report
    setup._remember_recent_command('flight', mission_type=101, trigger_time=42, phase='completed')
    setup._start_command_report('flight', success=True)
    await asyncio.wait_for(entered.wait(), 1)
    assert setup.command_bookkeeping_status()['tasks'] == 1
    assert history_row(history)[0] == 'completed'
    drain = asyncio.create_task(setup.drain_command_bookkeeping())
    try:
        await asyncio.sleep(.02)
        assert not drain.done()
    finally:
        release.set()
        await asyncio.wait_for(drain, 1)
    assert not any(setup.command_bookkeeping_status().values())


async def test_drain_reports_unwritten_observations_without_replaying_work(tmp_path, monkeypatch):
    setup, history = setup_with_history(tmp_path)
    setup._remember_recent_command('flight', mission_type=101, trigger_time=42, phase='completed')
    def unavailable(*args, **kwargs):
        raise OSError('storage unavailable')
    monkeypatch.setattr(history, 'settle', unavailable)
    with pytest.raises(RuntimeError, match='unsettled'):
        await setup.drain_command_bookkeeping()
    assert history.pending_settlement_count == 1
    assert history_row(history)[0] == 'processing'


async def test_cancelled_callback_retry_retains_its_inflight_batch(tmp_path):
    import asyncio
    from src.drone_setup import PendingCommandReport
    from src.drone_setup import GCS_COMMAND_REPORT_EXECUTION_RESULT_ROUTE
    setup, history = setup_with_history(tmp_path)
    entered = asyncio.Event()
    async def stalled(*args):
        entered.set()
        await asyncio.Event().wait()
    setup._post_command_report = stalled
    report = PendingCommandReport(GCS_COMMAND_REPORT_EXECUTION_RESULT_ROUTE, {'command_id': 'flight'}, 'result', 0, 0)
    setup.pending_command_reports.append(report)
    retry = asyncio.create_task(setup._retry_pending_command_reports_once(now_monotonic=1))
    await asyncio.wait_for(entered.wait(), 1)
    assert not setup.pending_command_reports
    assert setup.command_bookkeeping_status()['pending_reports'] == 1
    retry.cancel()
    with pytest.raises(asyncio.CancelledError):
        await retry
    assert setup.pending_command_reports == [report]
    assert setup.command_bookkeeping_status()['pending_reports'] == 1


async def test_repeated_drain_cancellation_keeps_retired_callback_owned(tmp_path):
    import asyncio
    setup, history = setup_with_history(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    async def report(**kwargs):
        entered.set()
        await release.wait()
    setup._report_execution_to_gcs = report
    setup._start_command_report('flight', success=True)
    await asyncio.wait_for(entered.wait(), 1)
    drain = asyncio.create_task(setup.drain_command_bookkeeping())
    async with asyncio.timeout(1):
        while setup._bookkeeping_close_task is None:
            await asyncio.sleep(0)
    try:
        for _ in range(2):
            drain.cancel()
            await asyncio.sleep(.01)
            assert not drain.done()
            assert setup.command_bookkeeping_status()['tasks'] == 1
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(drain, 1)
    assert not any(setup.command_bookkeeping_status().values())


def test_command_reports_use_installed_station_prefix_and_scheme(tmp_path, monkeypatch):
    setup, history = setup_with_history(tmp_path)
    setup.params.GCS_IP, setup.params.gcs_api_port = '192.0.2.1', 5030
    monkeypatch.setenv('MDS_GCS_API_BASE_URL', 'https://station.example/mds/api/v1')
    assert setup._build_command_report_url('/api/v1/command-reports/execution-result') == (
        'https://station.example/mds/api/v1/command-reports/execution-result')
