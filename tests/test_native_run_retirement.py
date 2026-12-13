"""Stopped retirement keeps one prepared binding and exact native generation."""
import shutil
import sys
from uuid import uuid4

import pytest
from src.node_command_history import NodeCommandHistory
from src.project_data.native_run import RunCustody
from src.project_data import companion_commands as commands
from tests.test_companion_command_storage import storage


@pytest.fixture
def active(storage):
    paths, identity, code = storage
    assignment = commands.prepare_command_storage(paths, identity=identity, code_root=code,
        environ={}, fresh=True, stopped=True)
    history = NodeCommandHistory(identity['hw_id'], path=assignment.with_name('node-command-3.sqlite3'), require_existing=True)
    history.reserve('consumed', 'original-fingerprint')
    custody = RunCustody(history)
    generation = str(uuid4())
    assert custody.begin(generation, containment={'systemd': {'unit': 'private.service'}})
    return custody, generation


def retire(storage, generation, **overrides):
    return commands.retire_command_storage(storage[0], identity=storage[1], code_root=storage[2],
        environ={}, generation=generation, systemd_unit='private.service', **{'stopped': True, **overrides})


def test_verified_retirement_and_lost_reply_retry_preserve_consumed_commands(storage, active, monkeypatch):
    custody, generation = active
    seen = []
    def verify(boundary, unit):
        assert boundary == {'unit': unit}
        with pytest.raises(ValueError, match='busy'):
            with commands._owner(storage[0]):
                pytest.fail('maintenance did not retain the installation flock')
        seen.append(unit)
        return 'systemd-cgroup2-removed'
    monkeypatch.setattr('src.project_data.systemd_boundary.verify_stopped_systemd', verify)
    before = custody.status()
    first = retire(storage, generation)
    second = retire(storage, generation)
    assert first['generation'] == second['generation'] == generation
    assert first['method'] == second['method'] == 'systemd-cgroup2-removed'
    assert custody.status() == {**before, 'state': 'clean'}
    assert custody.history.get('consumed')['fingerprint'] == 'original-fingerprint'
    assert len(seen) == 2


@pytest.mark.parametrize('defect', ['not_stopped', 'wrong_generation', 'no_proof', 'late_generation', 'replaced_database', 'missing_row'])
def test_retirement_never_clears_an_unverified_or_changed_owner(storage, active, monkeypatch, defect):
    custody, generation = active
    before = custody.status()
    def verify(boundary, unit):
        if defect == 'no_proof':
            raise ValueError('old group remains populated')
        if defect == 'late_generation':
            custody.finish(generation)
            assert custody.begin(str(uuid4()), containment={'systemd': boundary})
        if defect == 'replaced_database':
            old = custody.history.path.with_suffix('.retained')
            custody.history.path.rename(old)
            shutil.copyfile(old, custody.history.path)
        return 'systemd-cgroup2-removed'
    monkeypatch.setattr('src.project_data.systemd_boundary.verify_stopped_systemd', verify)
    if defect == 'missing_row':
        with custody.history._connect() as db:
            db.execute('DELETE FROM native_run'); db.commit()
    with pytest.raises((ValueError, OSError)):
        retire(storage, str(uuid4()) if defect == 'wrong_generation' else generation,
               stopped=defect != 'not_stopped')
    if defect not in {'late_generation', 'missing_row', 'replaced_database'}:
        assert custody.status() == before
    if defect == 'late_generation':
        assert custody.status()['state'] == 'active' and custody.status()['generation'] != generation


def test_live_pull_owner_prevents_stopped_retirement(storage, active, monkeypatch):
    def unexpected(*args):
        pytest.fail('busy owner must be checked before OS clearance')
    monkeypatch.setattr('src.project_data.systemd_boundary.verify_stopped_systemd', unexpected)
    with commands._owner(storage[0]):
        with pytest.raises(ValueError, match='busy'):
            retire(storage, active[1])


def test_native_claim_retains_verified_systemd_boundary_before_admission(active, monkeypatch):
    import asyncio
    import json
    from src.companion_service import _claim_native
    custody, generation = active
    custody.finish(generation)
    boundary = {'kind': 'fixture-verified', 'unit': 'private.service'}
    monkeypatch.setattr('src.project_data.systemd_boundary.capture_systemd_boundary', lambda: boundary)
    next_generation = str(uuid4())
    claimed, snapshot = _claim_native(custody, next_generation, asyncio.Event())
    assert claimed and json.loads(snapshot['containment'])['systemd'] == boundary


def test_invalid_capture_cannot_claim_a_clean_run(active, monkeypatch):
    import asyncio
    from src.companion_service import _claim_native
    custody, generation = active
    custody.finish(generation)
    before = custody.status()
    def invalid():
        raise ValueError('wrong systemd invocation')
    monkeypatch.setattr('src.project_data.systemd_boundary.capture_systemd_boundary', invalid)
    with pytest.raises(ValueError, match='invocation'):
        _claim_native(custody, str(uuid4()), asyncio.Event())
    assert custody.status() == before


def test_existing_data_cli_dispatches_retirement_without_preparing_again(storage, active, monkeypatch, capsys):
    import importlib.util
    import json
    from pathlib import Path
    code = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('retirement_cli', code / 'tools/mds_companion_data.py')
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    monkeypatch.setattr(cli, 'load_node_identity', lambda: storage[1])
    monkeypatch.setattr(cli, 'require_installed_identity', lambda _: None)
    monkeypatch.setattr(cli, '_installed_paths', lambda: storage[0])
    monkeypatch.setattr(cli, 'CODE_ROOT', storage[2])
    monkeypatch.setenv('MDS_SWARM_RUNTIME_ASSIGNMENT_PATH', str(active[0].history.path.with_name('smart_swarm_assignment.json')))
    monkeypatch.setattr('src.project_data.systemd_boundary.verify_stopped_systemd', lambda *_: 'systemd-cgroup2-removed')
    def no_prepare(*args, **kwargs):
        pytest.fail('retirement must not initialize or repair command history')
    monkeypatch.setattr(cli, 'prepare_command_storage', no_prepare)
    monkeypatch.setattr(sys, 'argv', ['mds_companion_data.py', '--retire-native-run', active[1],
                                    '--systemd-unit', 'private.service', '--stopped'])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'retired'
    assert active[0].status()['state'] == 'clean'


@pytest.mark.parametrize('arguments', [
    ['--retire-native-run', '', '--systemd-unit', ''],
    ['--retire-native-run', ' ', '--systemd-unit', 'private.service'],
    ['--retire-native-run', str(uuid4()), '--systemd-unit', ' '],
    ['--retire-native-run', ''], ['--fresh', '--systemd-unit', ''],
])
def test_blank_retirement_cli_inputs_fail_before_any_storage_access(monkeypatch, arguments):
    import importlib.util
    from pathlib import Path
    code = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('blank_retirement_cli', code / 'tools/mds_companion_data.py')
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    def forbidden(*args, **kwargs):
        pytest.fail('invalid CLI dispatch reached installation data')
    monkeypatch.setattr(cli, 'load_node_identity', forbidden)
    monkeypatch.setattr(cli, 'prepare_command_storage', forbidden)
    monkeypatch.setattr(cli, 'retire_command_storage', forbidden)
    monkeypatch.setattr(sys, 'argv', ['mds_companion_data.py', *arguments, '--stopped'])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 2
