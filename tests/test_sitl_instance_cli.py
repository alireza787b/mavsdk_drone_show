"""The documented shell entry reaches the same persistent creation owner."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def cli(monkeypatch, tmp_path):
    code = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('sitl_instance_cli', code / 'tools/create_sitl_instance.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    client = Mock()
    client.info.return_value = {'ID': 'expected-engine'}
    monkeypatch.setattr(module.docker, 'from_env', lambda: client)
    monkeypatch.setattr(module.subprocess, 'check_output', lambda *args, **kwargs: 'expected-engine\n')
    monkeypatch.setattr(module, 'build_launch_options', Mock(return_value=({'name': 'drone-2'}, ())))
    options = ['--hw-id', '2', '--runtime-root', str(tmp_path / 'slots'), '--image', 'image:local',
               '--network', 'drone-network', '--ip', '172.18.0.3', '--command', 'exec bash startup_sitl.sh']
    return module, client, options


def test_cli_create_uses_owner_and_reports_verified_full_id(cli, monkeypatch, capsys):
    module, client, options = cli
    target = SimpleNamespace(id='a' * 64, name='drone-2')
    def create(actual_client, **kwargs):
        assert actual_client is client
        assert kwargs['replace_id'] is None
        kwargs['progress']('Preparing')
        kwargs['progress']('Running')
        return target
    monkeypatch.setattr(module, 'create_managed_slot', create)
    assert module.main(options) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ['Preparing drone-2', 'Running drone-2']
    assert json.loads(lines[-1]) == {'status': 'started', 'container_id': target.id, 'name': target.name}
    client.close.assert_called_once()


def test_cli_preserves_host_station_data_root_for_lazy_placement(cli, monkeypatch, tmp_path):
    module, _, options = cli
    station_root = tmp_path / 'station'
    monkeypatch.setenv('MDS_DATA_ROOT', str(station_root))
    review = Mock()
    monkeypatch.setattr(module, 'review_spawn', review)

    def create(_client, **kwargs):
        monkeypatch.setenv('MDS_DATA_ROOT', str(tmp_path / 'container-slot'))
        kwargs['placement']()
        return SimpleNamespace(id='a' * 64, name='drone-2')

    monkeypatch.setattr(module, 'create_managed_slot', create)
    assert module.main(options) == 0
    paths, code_root, hw_id = review.call_args.args
    assert paths.root == station_root and paths.mode == 'sitl'
    assert code_root == module.CODE_ROOT and hw_id == 2


@pytest.mark.parametrize('replace', [False, True])
def test_only_explicit_replace_can_follow_exact_existing_scope(cli, monkeypatch, capsys, replace):
    module, client, options = cli
    calls = []
    def create(_client, **kwargs):
        calls.append(kwargs['replace_id'])
        if kwargs['replace_id'] is None:
            raise module.ReplacementRequired('a' * 64, 'A simulator already exists at this slot')
        return SimpleNamespace(id='b' * 64, name='drone-2')
    monkeypatch.setattr(module, 'create_managed_slot', create)
    assert module.main(options + (['--replace'] if replace else [])) == (0 if replace else 1)
    assert calls == ([None, 'a' * 64] if replace else [None])
    client.close.assert_called_once()


def test_uncertain_create_failure_is_never_replayed(cli, monkeypatch, capsys):
    module, client, options = cli
    create = Mock(side_effect=RuntimeError('outcome unresolved'))
    monkeypatch.setattr(module, 'create_managed_slot', create)
    assert module.main(options + ['--replace']) == 1
    create.assert_called_once()
    assert 'outcome unresolved' in capsys.readouterr().err
    client.close.assert_called_once()


def test_cli_and_sdk_must_address_the_same_daemon_before_mutation(cli, monkeypatch, capsys):
    module, client, options = cli
    client.info.return_value = {'ID': 'different-engine'}
    create = Mock()
    monkeypatch.setattr(module, 'create_managed_slot', create)
    assert module.main(options) == 1
    create.assert_not_called()
    assert 'different Docker' in capsys.readouterr().err
    client.close.assert_called_once()


@pytest.mark.parametrize('stop_error,expected', [(None, 130), (ValueError('cleanup unconfirmed'), 1)])
def test_console_interrupt_uses_verified_stop_and_reports_uncertainty(cli, monkeypatch, capsys, stop_error, expected):
    module, client, options = cli
    target = SimpleNamespace(id='a' * 64, name='drone-2', attach=Mock(side_effect=KeyboardInterrupt))
    monkeypatch.setattr(module, 'create_managed_slot', Mock(return_value=target))
    stop = Mock(side_effect=stop_error)
    monkeypatch.setattr(module, 'managed_slot_action', stop)
    assert module.main(options + ['--verbose']) == expected
    assert stop.call_args.args == (client, target, 'stop')
    assert 'Stopping drone-2' in capsys.readouterr().err
    client.close.assert_called_once()
