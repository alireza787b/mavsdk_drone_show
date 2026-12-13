"""Stopped command-storage conversion preserves consumed identities and old evidence."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from uuid import uuid4

import pytest

from src.project_data.paths import ProjectPaths


@pytest.fixture
def storage(tmp_path):
    code = tmp_path / 'software'
    code.mkdir()
    paths = ProjectPaths(tmp_path / 'data', 'real')
    identity = dict(node_uuid=str(uuid4()), hw_id='3', runtime_mode='real')
    return paths, identity, code


def history(path, rows):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('CREATE TABLE commands (command_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, phase TEXT NOT NULL, response TEXT)')
        db.executemany('INSERT INTO commands VALUES (?, ?, ?, ?)', rows)
    path.chmod(0o600)


def read_rows(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute('SELECT * FROM commands ORDER BY command_id').fetchall()


def prepare(storage, **options):
    from src.project_data.companion_commands import prepare_command_storage
    paths, identity, code = storage
    return prepare_command_storage(paths, identity=identity, code_root=code, environ={}, stopped=True, **options)


def bind(storage, environ=None):
    from src.project_data.companion_commands import bind_command_storage
    paths, identity, code = storage
    return bind_command_storage(paths, identity=identity, code_root=code, environ={} if environ is None else environ).assignment


def test_fresh_binding_survives_changed_cwd_and_is_inherited_by_children(storage, tmp_path, monkeypatch):
    target = prepare(storage, fresh=True)
    environment = {}
    assert bind(storage, environment) == target
    assert target == storage[0].mode_root / 'node/commands/smart_swarm_assignment.json'
    assert environment['MDS_SWARM_RUNTIME_ASSIGNMENT_PATH'] == str(target)
    code = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, '-c',
        'from src.node_command_history import history_path; from src.trajectory_runtime_state import state_path; '
        'print(history_path(3)); print(state_path())'], cwd=tmp_path,
        env={**os.environ, **environment, 'PYTHONPATH': str(code)}, capture_output=True, text=True, check=True)
    assert result.stdout.splitlines() == [str(target.parent / 'node-command-3.sqlite3'),
                                         str(target.parent / 'swarm_trajectory_execution.json')]


def test_unprepared_start_never_creates_a_fresh_ledger(storage):
    with pytest.raises((ValueError, FileNotFoundError), match='prepar|storage'):
        bind(storage)
    assert not (storage[0].mode_root / 'node/commands').exists()


def test_stopped_conversion_preserves_every_row_and_archives_old_observations(storage):
    paths, identity, code = storage
    source = code / 'logs/runtime/smart_swarm_assignment.json'
    rows = [('a', 'fingerprint-a', 'processing', None),
            ('b', 'fingerprint-b', 'pending', '{"status": "accepted", "hw_id": "3"}'),
            ('c', 'fingerprint-c', 'completed', '{"command_outcome":"completed"}')]
    history(source.with_name('node-command-3.sqlite3'), rows)
    source.write_text(json.dumps({'assignment': {'active': True, 'session_id': 'old'},
                                 'owner_pid': os.getpid(), 'updated_monotonic': 999999999}))
    source.chmod(0o600)
    progress = source.with_name('swarm_trajectory_execution.json')
    progress.write_text('{"old": "progress"}')
    progress.chmod(0o600)
    original = {p.name: p.read_bytes() for p in source.parent.iterdir()}
    target = prepare(storage, source_assignment=source)
    assert read_rows(target.with_name('node-command-3.sqlite3')) == rows
    assert {p.name: p.read_bytes() for p in source.parent.iterdir()} == original
    assert not target.exists()  # No copied PID/monotonic envelope becomes live authority.
    assert target.with_name('previous-smart_swarm_assignment.json').read_bytes() == original[source.name]
    assert target.with_name('previous-swarm_trajectory_execution.json').read_bytes() == original[progress.name]
    assert prepare(storage, source_assignment=source) == target
    assert bind(storage) == target


def test_conversion_requires_stopped_maintenance_assertion(storage):
    from src.project_data.companion_commands import prepare_command_storage
    paths, identity, code = storage
    with pytest.raises(ValueError, match='stopped'):
        prepare_command_storage(paths, identity=identity, code_root=code, fresh=True, environ={})


def test_fresh_cannot_discard_checkout_history(storage):
    source = storage[2] / 'logs/runtime/node-command-3.sqlite3'
    history(source, [('old', 'fp', 'processing', None)])
    with pytest.raises(ValueError, match='legacy|existing|history'):
        prepare(storage, fresh=True)
    assert read_rows(source)[0][0] == 'old'


@pytest.mark.parametrize('defect', ['orphan_wal', 'redirected_parent', 'redirected_db', 'other_hardware', 'bad_schema'])
def test_invalid_sources_do_not_publish_or_change_originals(storage, tmp_path, defect):
    paths, _, code = storage
    source = code / 'logs/runtime/smart_swarm_assignment.json'
    source.parent.mkdir(parents=True)
    db = source.with_name('node-command-3.sqlite3')
    if defect == 'orphan_wal':
        db.with_name(db.name + '-wal').write_bytes(b'orphan')
    elif defect == 'redirected_parent':
        source.parent.rmdir()
        other = tmp_path / 'elsewhere'
        other.mkdir()
        source.parent.symlink_to(other, target_is_directory=True)
    elif defect == 'redirected_db':
        other = tmp_path / 'db.sqlite3'
        history(other, [('old', 'fp', 'processing', None)])
        db.symlink_to(other)
    elif defect == 'other_hardware':
        history(db.with_name('node-command-4.sqlite3'), [('other', 'fp', 'pending', None)])
    else:
        with sqlite3.connect(db) as connection:
            connection.execute('CREATE TABLE commands (command_id TEXT)')
    with pytest.raises((ValueError, sqlite3.Error)):
        prepare(storage, source_assignment=source)
    assert not (paths.mode_root / 'node/commands').exists()


def test_prepared_history_loss_and_identity_change_require_recovery(storage):
    target = prepare(storage, fresh=True)
    paths, identity, code = storage
    from src.project_data.companion_commands import bind_command_storage
    with pytest.raises(ValueError, match='identity|binding'):
        bind_command_storage(paths, identity={**identity, 'hw_id': '4'}, code_root=code, environ={})
    target.with_name('node-command-3.sqlite3').unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        bind(storage)
    with pytest.raises((ValueError, FileNotFoundError)):
        prepare(storage, fresh=True)


def test_external_settlement_can_advance_but_original_consumed_id_cannot_disappear(storage):
    source = storage[2] / 'logs/runtime/smart_swarm_assignment.json'
    history(source.with_name('node-command-3.sqlite3'), [('old', 'fp', 'pending', '{}')])
    target = prepare(storage, source_assignment=source)
    with sqlite3.connect(target.with_name('node-command-3.sqlite3')) as db:
        db.execute("UPDATE commands SET phase='completed', response='{}'")
        db.execute("INSERT INTO commands VALUES ('new','new-fp','processing',NULL)")
    assert bind(storage) == target
    with sqlite3.connect(target.with_name('node-command-3.sqlite3')) as db:
        db.execute("DELETE FROM commands WHERE command_id='old'")
    with pytest.raises(ValueError, match='consumed|history'):
        bind(storage)


def test_old_writer_change_is_not_silently_merged(storage):
    source = storage[2] / 'logs/runtime/smart_swarm_assignment.json'
    history(source.with_name('node-command-3.sqlite3'), [('old', 'fp', 'pending', None)])
    target = prepare(storage, source_assignment=source)
    with sqlite3.connect(source.with_name('node-command-3.sqlite3')) as db:
        db.execute("INSERT INTO commands VALUES ('late','fp','processing',NULL)")
    before = read_rows(target.with_name('node-command-3.sqlite3'))
    with pytest.raises(ValueError, match='source|legacy|changed'):
        bind(storage)
    assert read_rows(target.with_name('node-command-3.sqlite3')) == before


def test_explicit_binding_is_retained_and_missing_override_is_not_replaced(storage, tmp_path):
    from src.project_data.companion_commands import prepare_command_storage
    paths, identity, code = storage
    custom = tmp_path / 'shared/run.json'
    history(custom.with_name('node-command-3.sqlite3'), [('old', 'fp', 'processing', None)])
    old_mode = custom.parent.stat().st_mode
    env = {'MDS_SWARM_RUNTIME_ASSIGNMENT_PATH': str(custom)}
    target = prepare_command_storage(paths, identity=identity, code_root=code, environ=env, stopped=True)
    assert target == custom and bind(storage, dict(env)) == custom
    assert custom.parent.stat().st_mode == old_mode
    with pytest.raises(ValueError, match='binding|override'):
        bind(storage)


def test_interrupted_publication_leaves_source_and_retry_succeeds(storage, monkeypatch):
    import src.project_data.companion_commands as commands
    source = storage[2] / 'logs/runtime/smart_swarm_assignment.json'
    history(source.with_name('node-command-3.sqlite3'), [('old', 'fp', 'processing', None)])
    original = commands.publish_directory
    def fail(*_):
        raise OSError('injected interruption before publication')
    monkeypatch.setattr(commands, 'publish_directory', fail)
    with pytest.raises(OSError, match='injected'):
        prepare(storage, source_assignment=source)
    assert not (storage[0].mode_root / 'node/commands').exists()
    assert read_rows(source.with_name('node-command-3.sqlite3')) == [('old', 'fp', 'processing', None)]
    monkeypatch.setattr(commands, 'publish_directory', original)
    target = prepare(storage, source_assignment=source)
    assert bind(storage) == target


def test_bound_default_is_safe_to_inherit_across_another_entry(storage):
    target = prepare(storage, fresh=True)
    env = {}
    bind(storage, env)
    assert bind(storage, env) == target


def test_preparation_refuses_an_active_managed_owner(storage):
    import fcntl
    target = prepare(storage, fresh=True)
    with (target.parent.parent / 'pull-owner.lock').open('rb') as owner:
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match='busy'):
            bind(storage)
        with pytest.raises(ValueError, match='busy'):
            prepare(storage, fresh=True)


def test_history_deleted_during_process_lifetime_cannot_be_recreated(storage):
    from src.node_command_history import NodeCommandHistory
    target = prepare(storage, fresh=True)
    journal = NodeCommandHistory('3')
    journal.path = target.with_name('node-command-3.sqlite3')
    assert journal.reserve('before-delete', 'fp') is None
    journal.path.unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        journal.reserve('before-delete', 'fp')
    assert not journal.path.exists()


def test_committed_wal_frames_are_imported_without_modifying_source(storage):
    source = storage[2] / 'logs/runtime/smart_swarm_assignment.json'
    database = source.with_name('node-command-3.sqlite3')
    history(database, [('a', 'fp-a', 'processing', None)])
    with closing(sqlite3.connect(database)) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('PRAGMA wal_autocheckpoint=0')
        writer.execute("INSERT INTO commands VALUES ('b','fp-b','pending','{}')")
        writer.commit()
        for path in database.parent.iterdir():
            path.chmod(0o600)
        before = {path.name: path.read_bytes() for path in database.parent.iterdir()}
        target = prepare(storage, source_assignment=source)
        assert read_rows(target.with_name(database.name)) == [('a', 'fp-a', 'processing', None), ('b', 'fp-b', 'pending', '{}')]
        assert {path.name: path.read_bytes() for path in database.parent.iterdir()} == before


def test_lost_publication_receipt_is_recovered_without_replacing_the_history(storage, monkeypatch):
    import src.project_data.companion_commands as commands
    publish = commands.publish_directory
    def lost_reply(stage, target):
        publish(stage, target)
        raise OSError('injected lost publication reply')
    monkeypatch.setattr(commands, 'publish_directory', lost_reply)
    with pytest.raises(OSError, match='lost publication'):
        prepare(storage, fresh=True)
    target = storage[0].mode_root / 'node/commands/smart_swarm_assignment.json'
    before = target.with_name('node-command-3.sqlite3').stat().st_ino
    monkeypatch.setattr(commands, 'publish_directory', publish)
    assert prepare(storage, fresh=True) == target
    assert target.with_name('node-command-3.sqlite3').stat().st_ino == before


@pytest.mark.parametrize('phase', ['processing', 'pending', 'completed'])
async def test_converted_claim_is_replayed_through_actual_api_without_execution(
    storage, api_server, mock_params, mock_drone_config, mock_drone_communicator, monkeypatch, phase,
):
    import httpx
    from src.drone_api_server import DroneAPIServer
    from tests.test_drone_api_http import _commit_mock_command
    identity = {**storage[1], 'hw_id': str(mock_drone_config.hw_id)}
    storage = (storage[0], identity, storage[2])
    source = storage[2] / 'logs/runtime/smart_swarm_assignment.json'
    database = source.with_name(f"node-command-{identity['hw_id']}.sqlite3")
    api_server._command_history.path = database
    mock_drone_communicator.process_command.side_effect = lambda data: _commit_mock_command(mock_drone_config, data)
    payload = {'mission_type': 101, 'trigger_time': 0, 'command_id': 'consumed-before-conversion'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api_server.app), base_url='http://test') as client:
        first = await client.post('/api/v1/drone/commands', json=payload)
    assert first.json()['status'] == 'accepted'
    response = None if phase == 'processing' else first.json()
    if phase == 'completed':
        response.update(command_phase='terminal', command_outcome='completed')
    with sqlite3.connect(database) as db:
        db.execute('UPDATE commands SET phase=?, response=?', (phase, None if response is None else json.dumps(response)))
    original = read_rows(database)
    target = prepare(storage, source_assignment=source)
    monkeypatch.setattr('src.node_command_history.history_path', lambda _: target.with_name(database.name))
    mock_drone_config.state = mock_drone_config.mission = mock_drone_config.trigger_time = 0
    mock_drone_config.current_command_id = None
    restored = DroneAPIServer(mock_params, mock_drone_config)
    restored.set_drone_communicator(mock_drone_communicator)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=restored.app), base_url='http://test') as client:
        retry = await client.post('/api/v1/drone/commands', json=payload)
        assert retry.json().get('replayed', retry.json().get('detail', {}).get('replayed')) is True
        conflict = await client.post('/api/v1/drone/commands', json={**payload, 'mission_type': 104})
        assert conflict.json()['status'] == 'rejected'
    assert mock_drone_communicator.process_command.call_count == 1
    assert read_rows(database) == original


def test_bound_owner_rejects_replacement_before_first_reservation(storage):
    from src.project_data.companion_commands import bind_command_storage
    source = storage[2] / 'logs/runtime/smart_swarm_assignment.json'
    history(source.with_name('node-command-3.sqlite3'), [('old', 'fp', 'processing', None)])
    target = prepare(storage, source_assignment=source)
    binding = bind_command_storage(storage[0], identity=storage[1], code_root=storage[2], environ={})
    replacement = target.parent / 'replacement.sqlite3'
    history(replacement, [])
    replacement.replace(binding.history.path)
    with pytest.raises(ValueError, match='identity|changed'):
        binding.history.reserve('old', 'fp')
    assert read_rows(binding.history.path) == []


def test_fresh_binding_detects_a_late_checkout_writer(storage):
    prepare(storage, fresh=True)
    history(storage[2] / 'logs/runtime/node-command-3.sqlite3', [('late', 'fp', 'processing', None)])
    with pytest.raises(ValueError, match='legacy|history'):
        bind(storage)


@pytest.mark.parametrize('name', ['node-command-3.sqlite3', 'node-command-3.sqlite3-wal', 'swarm_trajectory_execution.json', 'binding.json'])
def test_assignment_cannot_alias_storage_files(storage, tmp_path, name):
    from src.project_data.companion_commands import prepare_command_storage
    paths, identity, code = storage
    source = tmp_path / 'old' / name
    history(source.with_name('node-command-3.sqlite3'), [('old', 'fp', 'processing', None)])
    with pytest.raises(ValueError, match='collid|reserved'):
        prepare_command_storage(paths, identity=identity, code_root=code, stopped=True,
                                environ={'MDS_SWARM_RUNTIME_ASSIGNMENT_PATH': str(source)})


def test_explicit_new_empty_target_is_rejected_without_leaving_partial_state(storage, tmp_path):
    from src.project_data.companion_commands import prepare_command_storage
    paths, identity, code = storage
    target = tmp_path / 'other-mount-compatible' / 'assignment.json'
    for _ in range(2):
        with pytest.raises(ValueError, match='Fresh custom'):
            prepare_command_storage(paths, identity=identity, code_root=code, fresh=True, stopped=True,
                                    environ={'MDS_SWARM_RUNTIME_ASSIGNMENT_PATH': str(target)})
    assert not target.parent.exists()
    assert not (paths.mode_root / 'node/commands').exists()


def test_relative_explicit_binding_uses_its_prepared_absolute_path_after_cwd_change(storage, tmp_path, monkeypatch):
    from src.project_data.companion_commands import prepare_command_storage, bind_command_storage
    paths, identity, code = storage
    source = tmp_path / 'old/assignment.json'
    history(source.with_name('node-command-3.sqlite3'), [('old', 'fp', 'processing', None)])
    env = {'MDS_SWARM_RUNTIME_ASSIGNMENT_PATH': 'old/assignment.json'}
    monkeypatch.chdir(tmp_path)
    assert prepare_command_storage(paths, identity=identity, code_root=code, environ=dict(env), stopped=True) == source
    monkeypatch.chdir(code)
    assert bind_command_storage(paths, identity=identity, code_root=code, environ=env).assignment == source
    assert env['MDS_SWARM_RUNTIME_ASSIGNMENT_PATH'] == str(source)


def test_explicit_history_cannot_be_shared_across_installations(storage, tmp_path):
    from src.project_data.companion_commands import prepare_command_storage
    paths, identity, code = storage
    source = tmp_path / 'old/assignment.json'
    history(source.with_name('node-command-3.sqlite3'), [('old', 'fp', 'processing', None)])
    env = {'MDS_SWARM_RUNTIME_ASSIGNMENT_PATH': str(source)}
    prepare_command_storage(paths, identity=identity, code_root=code, environ=env, stopped=True)
    other = ProjectPaths(tmp_path / 'second-station', 'sitl')
    with pytest.raises(ValueError, match='another installation|mode'):
        prepare_command_storage(other, identity={**identity, 'node_uuid': str(uuid4()), 'runtime_mode': 'sitl'},
                                code_root=code, environ=env, stopped=True)
    assert not (other.mode_root / 'node/commands').exists()


@pytest.mark.parametrize('damage', ['magic', 'truncated', 'frame_checksum'])
def test_damaged_wal_cannot_silently_drop_a_committed_claim(storage, tmp_path, damage):
    source = storage[2] / 'logs/runtime/smart_swarm_assignment.json'
    database = source.with_name('node-command-3.sqlite3')
    original = tmp_path / 'original/node-command-3.sqlite3'
    history(original, [('a', 'fp-a', 'processing', None)])
    with closing(sqlite3.connect(original)) as db:
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute("INSERT INTO commands VALUES ('b','fp-b','pending','{}')")
        db.commit()
        database.parent.mkdir(parents=True, mode=0o700)
        for path in original.parent.iterdir():
            target = database.parent / path.name
            target.write_bytes(path.read_bytes())
            target.chmod(0o600)
    wal = database.with_name(database.name + '-wal')
    raw = bytearray(wal.read_bytes())
    if damage == 'magic':
        raw[:4] = b'bad!'
    elif damage == 'truncated':
        raw = raw[:-1]
    else:
        raw[48] ^= 0xff  # First frame checksum, after the 32-byte WAL header.
    wal.write_bytes(raw)
    before = {path.name: path.read_bytes() for path in database.parent.iterdir()}
    with pytest.raises((ValueError, sqlite3.Error)):
        prepare(storage, source_assignment=source)
    assert not (storage[0].mode_root / 'node/commands').exists()
    assert {path.name: path.read_bytes() for path in database.parent.iterdir()} == before


def test_maintenance_cli_prepares_and_retries_from_another_working_directory(storage, tmp_path):
    paths, identity, code = storage
    manifest = tmp_path / 'identity.json'
    manifest.write_text(json.dumps({**identity, 'hw_id': int(identity['hw_id'])}))
    local_env = tmp_path / 'local.env'
    local_env.write_text('')
    env = {**os.environ, 'MDS_NODE_IDENTITY_FILE': str(manifest), 'MDS_LOCAL_ENV_FILE': str(local_env),
           'MDS_DATA_ROOT': str(paths.root), 'MDS_MODE': 'real', 'MDS_HW_ID': '3'}
    env.pop('MDS_SWARM_RUNTIME_ASSIGNMENT_PATH', None)
    script = Path(__file__).resolve().parents[1] / 'tools/mds_companion_data.py'
    command = [sys.executable, str(script), '--fresh', '--stopped']
    first = subprocess.run(command, env=env, cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert first.returncode == 0, first.stderr
    result = json.loads(first.stdout)
    assert result == {'status': 'prepared', 'assignment_path': str(paths.mode_root / 'node/commands/smart_swarm_assignment.json')}
    retry = subprocess.run(command, env=env, cwd=code, capture_output=True, text=True, timeout=10)
    assert retry.returncode == 0 and json.loads(retry.stdout) == result
