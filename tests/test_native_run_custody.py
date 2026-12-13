from contextlib import closing
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
import threading
from uuid import uuid4

import pytest
from src.node_command_history import NodeCommandHistory
from src.project_data.native_run import RunCustody


@pytest.fixture
def owner(tmp_path):
    history = NodeCommandHistory('1', path=tmp_path / 'history.sqlite3')
    history.reserve('consumed', 'fingerprint')
    custody = RunCustody(history)
    custody.prepare_stopped()
    return custody


def test_clean_run_is_an_exact_generation_transaction(owner):
    generation = str(uuid4())
    assert owner.begin(generation, containment={'kind': 'fixture'})
    assert not owner.begin(str(uuid4()), containment={'kind': 'fixture'})
    with pytest.raises(ValueError):
        owner.finish(str(uuid4()))
    assert owner.status()['state'] == 'active'
    owner.finish(generation)
    assert owner.begin(str(uuid4()), containment={'kind': 'fixture'})
    assert owner.history.get('consumed')['fingerprint'] == 'fingerprint'


def test_missing_initialized_row_cannot_be_repaired_as_fresh(owner):
    with sqlite3.connect(owner.history.path) as db:
        db.execute('DELETE FROM native_run')
    with pytest.raises(ValueError):
        owner.prepare_stopped()
    with pytest.raises(ValueError):
        owner.begin(str(uuid4()), containment={})


def test_a_previous_active_generation_does_not_expire(owner):
    generation = str(uuid4())
    assert owner.begin(generation, containment={'pid': 999999999, 'kernel_boot': 'old'})
    reopened = RunCustody(NodeCommandHistory('1', path=owner.history.path, require_existing=True))
    assert not reopened.begin(str(uuid4()), containment={'pid': os.getpid()})
    assert reopened.status()['generation'] == generation


def test_crashed_parent_with_actual_surviving_helper_does_not_admit_successor(owner, tmp_path):
    root = Path(__file__).resolve().parents[1]
    draft = Path(__file__).resolve().parent
    helper_pid = tmp_path / 'helper.pid'
    generation = str(uuid4())
    program = '''
import os, signal, subprocess, sys, time
from pathlib import Path
from src.node_command_history import NodeCommandHistory
from src.project_data.native_run import RunCustody
custody=RunCustody(NodeCommandHistory('1',path=Path(sys.argv[1]),require_existing=True))
assert custody.begin(sys.argv[2],containment={'pid':os.getpid()})
child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(20)'],start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
Path(sys.argv[3]).write_text(str(child.pid))
os.kill(os.getpid(),signal.SIGKILL)
'''
    parent = subprocess.Popen([sys.executable, '-c', program, str(owner.history.path), generation, str(helper_pid)],
        env={**os.environ, 'PYTHONPATH': str(draft) + ':' + str(root)}, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    helper = None
    try:
        stdout, stderr = parent.communicate(timeout=5)
        assert parent.returncode == -signal.SIGKILL, stderr
        helper = int(helper_pid.read_text())
        assert Path(f'/proc/{helper}').exists()
        assert not owner.begin(str(uuid4()), containment={'pid': os.getpid()})
        assert owner.status()['state'] == 'active'
        assert owner.history.get('consumed')['fingerprint'] == 'fingerprint'
    finally:
        if parent.poll() is None:
            parent.kill(); parent.wait(2)
        if helper is not None:
            try:
                os.killpg(helper, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_deleted_custody_table_cannot_be_reinitialized_as_a_clean_upgrade(owner):
    with sqlite3.connect(owner.history.path) as db:
        db.execute('DROP TABLE native_run')
    with pytest.raises(ValueError):
        owner.prepare_stopped()


def test_future_custody_schema_cannot_be_overwritten(owner):
    with sqlite3.connect(owner.history.path) as db:
        db.execute('PRAGMA user_version=99')
    with pytest.raises(ValueError):
        owner.prepare_stopped()


def test_ordinary_open_never_initializes_the_custody_schema(tmp_path):
    history = NodeCommandHistory('1', path=tmp_path / 'history.sqlite3')
    history.reserve('consumed', 'fp')
    custody = RunCustody(history)
    with pytest.raises(ValueError):
        custody.begin(str(uuid4()), containment={})
    with closing(sqlite3.connect(history.path)) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 0
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='native_run'").fetchone() is None


def test_ordinary_begin_and_finish_reject_future_schema(owner):
    generation = str(uuid4())
    assert owner.begin(generation, containment={})
    with sqlite3.connect(owner.history.path) as db:
        db.execute('PRAGMA user_version=99')
    with pytest.raises(ValueError):
        owner.begin(str(uuid4()), containment={})
    with pytest.raises(ValueError):
        owner.finish(generation)


def test_stop_while_sqlite_claim_waits_preserves_the_prior_row(owner):
    before = owner.status()
    stop, entered = threading.Event(), threading.Event()
    results, failures = [], []
    def claim():
        entered.set()
        try:
            results.append(owner.begin(str(uuid4()), containment={}, stop_requested=stop.is_set))
        except BaseException as exc:
            failures.append(exc)
    with closing(sqlite3.connect(owner.history.path)) as db:
        db.execute('BEGIN IMMEDIATE')
        worker = threading.Thread(target=claim)
        worker.start()
        assert entered.wait(1)
        stop.set()
        db.rollback()
    worker.join(3)
    assert not worker.is_alive() and not failures and results == [False]
    assert owner.status() == before
