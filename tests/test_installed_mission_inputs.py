"""Standalone child processes read selected inputs without claiming the cache owner."""
import json
import os
from pathlib import Path
import subprocess
import sqlite3
import sys

import pytest

from tests.test_project_node_cache import paths, open_cache, _projection, _select, SCOPE


@pytest.fixture
def native_environment(paths, tmp_path):
    identity = tmp_path / 'identity.json'
    identity.write_text(json.dumps({'node_uuid': SCOPE['device_uuid'], 'hw_id': 1, 'runtime_mode': 'sitl'}))
    return {**os.environ, 'PYTHONPATH': str(Path.cwd()), 'MDS_DATA_ROOT': str(paths.root),
        'MDS_NODE_IDENTITY_FILE': str(identity), 'MDS_LOCAL_ENV_FILE': str(tmp_path / 'absent.env'),
        'MDS_HW_ID': '1', 'MDS_MODE': 'sitl'}


def child(environment, cwd):
    return subprocess.run([sys.executable, '-c',
        'import json; from src.project_data.child_context_transport import resolve_mission_context; '
        'c=resolve_mission_context(); print(json.dumps({"digest":c.digest,"row":c.fleet_entry()} if c else None))'],
        env=environment, cwd=cwd, text=True, capture_output=True, timeout=15)


def test_standalone_exec_reads_selected_and_keeps_running_owner_boot(open_cache, paths, native_environment, tmp_path):
    cache = open_cache()
    expected = _projection()
    _select(cache, expected)
    boot = cache.status()['boot_generation']
    result = child(native_environment, tmp_path)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['digest'] == expected.digest
    assert cache.status()['boot_generation'] == boot
    assert cache.status()['boot_id'] == 'boot-a'
    assert cache.status()['consumers'] == {}


def test_unassigned_managed_child_never_uses_checkout(paths, native_environment, tmp_path):
    directory = paths.mode_root / 'node'
    directory.mkdir(parents=True)
    (directory / 'pull-owner.lock').touch()
    result = child(native_environment, tmp_path)
    assert result.returncode != 0
    assert not (directory / 'config-cache.sqlite3').exists()


def test_unmanaged_entry_stays_legacy_without_creating_data(paths, native_environment, tmp_path):
    assert not paths.root.exists()
    result = child(native_environment, tmp_path)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) is None
    assert not paths.root.exists()


def test_wrong_installed_uuid_or_corrupt_projection_is_not_legacy(open_cache, paths, native_environment, tmp_path):
    cache = open_cache()
    expected = _projection()
    _select(cache, expected)
    identity = Path(native_environment['MDS_NODE_IDENTITY_FILE'])
    identity.write_text(json.dumps({'node_uuid': 'wrong-installation', 'hw_id': 1, 'runtime_mode': 'sitl'}))
    wrong = child(native_environment, tmp_path)
    assert wrong.returncode != 0 and 'different companion identity' in wrong.stderr
    identity.write_text(json.dumps({'node_uuid': SCOPE['device_uuid'], 'hw_id': 1, 'runtime_mode': 'sitl'}))
    object_path = paths.assets / 'objects' / expected.digest[:2] / expected.digest
    object_path.chmod(0o600)
    object_path.write_bytes(b'wrong')
    assert child(native_environment, tmp_path).returncode != 0
    assert cache._db.execute('SELECT boot_id FROM cache_context').fetchone()[0] == 'boot-a'


def test_paired_other_mode_cannot_become_legacy(open_cache, native_environment, tmp_path):
    cache = open_cache()
    _select(cache, _projection())
    result = child({**native_environment, 'MDS_MODE': 'real'}, tmp_path)
    assert result.returncode != 0 and 'different runtime mode' in result.stderr


def test_incomplete_schema_is_rejected_by_standalone(open_cache, native_environment, tmp_path):
    cache = open_cache()
    _select(cache, _projection())
    cache._db.execute('DROP TABLE cache_receipts')
    result = child(native_environment, tmp_path)
    assert result.returncode != 0 and 'SchemaVersionError' in result.stderr


@pytest.mark.parametrize('remnant', ['orphan_objects', 'dangling_lock'])
def test_managed_remnants_cannot_fall_back_to_legacy(paths, open_cache, native_environment, tmp_path, remnant):
    if remnant == 'orphan_objects':
        cache = open_cache()
        _select(cache, _projection())
        cache.close()
        cache.path.unlink()
        cache.path.parent.rmdir()
    else:
        directory = paths.mode_root / 'node'
        directory.mkdir(parents=True)
        (directory / 'pull-owner.lock').symlink_to(tmp_path / 'not-present')
    result = child(native_environment, tmp_path)
    assert result.returncode != 0


def test_replacement_is_checked_before_sqlite_can_create_wal_sidecars(open_cache, native_environment, tmp_path):
    cache = open_cache()
    _select(cache, _projection())
    replacement = tmp_path / 'replacement.db'
    with sqlite3.connect(replacement) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('CREATE TABLE other (id INTEGER)')
    code = '''
import json,sqlite3,sys
from pathlib import Path
from src.project_data.child_context_transport import resolve_mission_context
path,replacement=map(Path,sys.argv[1:])
original=sqlite3.connect
def swap(*args,**kwargs):
    path.rename(path.with_suffix('.retired'))
    replacement.rename(path)
    return original(*args,**kwargs)
sqlite3.connect=swap
try:
    resolve_mission_context()
except ValueError:
    pass
else:
    raise AssertionError('replacement was accepted')
assert not Path(str(path)+'-wal').exists()
assert not Path(str(path)+'-shm').exists()
'''
    result = subprocess.run([sys.executable, '-c', code, str(cache.path), str(replacement)],
        env=native_environment, cwd=tmp_path, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr
