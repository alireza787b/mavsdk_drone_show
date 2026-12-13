"""Container proof uses the same prepared binding and exact-run SQLite retirement."""
import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest
from src.node_command_history import NodeCommandHistory
from src.project_data import companion_commands as commands
from src.project_data.native_run import RunCustody
from src.project_data.paths import ProjectPaths


@pytest.fixture
def container_run(tmp_path):
    paths = ProjectPaths(tmp_path / 'data', 'sitl')
    code = tmp_path / 'software'; code.mkdir()
    identity = dict(node_uuid=str(uuid4()), hw_id=3, runtime_mode='sitl')
    assignment = commands.prepare_command_storage(paths, identity=identity, code_root=code,
        environ={}, fresh=True, stopped=True)
    history = NodeCommandHistory(3, path=assignment.with_name('node-command-3.sqlite3'), require_existing=True)
    history.reserve('consumed', 'original-fingerprint')
    custody = RunCustody(history)
    binding = dict(version=1, engine_id='private-engine', container_id='ab'*32,
                   node_uuid=identity['node_uuid'], data_root=str(paths.root))
    boundary = dict(binding,kind='docker-private-pid', boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                    pid_ns_dev=5,pid_ns_ino=10,init_start_ticks=1)
    generation = str(uuid4())
    assert custody.begin(generation, containment={'container':boundary})
    proof = dict(binding,generation=generation,pid_mode='',privileged=False,
        state=dict(Status='exited',Running=False,Restarting=False,Paused=False,Pid=0,FinishedAt='2026-12-13T10:00:00Z'),
        mount=dict(Type='bind',Source=str(paths.root),Destination=str(paths.root),RW=True))
    return paths, identity, code, custody, boundary, proof


def retire(fixture):
    paths, identity, code, _, _, proof = fixture
    return commands.retire_command_storage(paths, identity=identity, code_root=code, environ={},
        generation=fixture[3].status()['generation'], container_evidence='/run/stopped-container/proof.json', stopped=True)


def test_container_retirement_preserves_command_receipts_and_retries(container_run, monkeypatch):
    _, _, _, custody, _, proof = container_run
    monkeypatch.setattr('src.project_data.container_boundary.read_container_host_file', lambda _: proof)
    original = custody.status()
    first, second = retire(container_run), retire(container_run)
    assert first['method'] == second['method'] == 'docker-private-pid-exited'
    assert custody.status() == {**original, 'state':'clean'}
    assert custody.history.get('consumed')['fingerprint'] == 'original-fingerprint'


@pytest.mark.parametrize('defect', ['running','generation','container','engine','mount','missing_file'])
def test_uncertain_container_proof_never_clears_custody(container_run, monkeypatch, defect):
    _, _, _, custody, _, proof = container_run
    original = custody.status()
    if defect == 'running': proof['state']['Running'] = True
    if defect == 'generation': proof['generation'] = str(uuid4())
    if defect == 'container': proof['container_id'] = 'cd'*32
    if defect == 'engine': proof['engine_id'] = 'different-engine'
    if defect == 'mount': proof['mount']['Source'] = '/different'
    def read(_):
        if defect == 'missing_file': raise FileNotFoundError('missing host proof')
        return proof
    monkeypatch.setattr('src.project_data.container_boundary.read_container_host_file', read)
    with pytest.raises((ValueError, OSError)):
        retire(container_run)
    assert custody.status() == original


def test_native_claim_captures_container_binding_before_admission(container_run, monkeypatch):
    import src.companion_service as service
    paths, identity, _, custody, boundary, _ = container_run
    custody.finish(custody.status()['generation'])
    monkeypatch.setenv('MDS_CONTAINER_LAUNCH_FILE', '/run/mds-container/launch.json')
    monkeypatch.setattr(service, 'load_node_identity', lambda: identity)
    monkeypatch.setattr(service, '_installed_paths', lambda: paths)
    def capture(actual_identity, actual_root):
        assert actual_identity == identity and actual_root == paths.root
        return boundary
    monkeypatch.setattr('src.project_data.container_boundary.capture_container_boundary', capture)
    claimed, snapshot = service._claim_native(custody, str(uuid4()), asyncio.Event())
    assert claimed and json.loads(snapshot['containment'])['container'] == boundary


def test_existing_data_cli_dispatches_container_proof_without_initialization(container_run, monkeypatch, capsys):
    import importlib.util
    import sys
    code = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('container_retirement_cli', code / 'tools/mds_companion_data.py')
    cli = importlib.util.module_from_spec(spec); spec.loader.exec_module(cli)
    paths, identity, code, custody, _, proof = container_run
    monkeypatch.setattr(cli, 'load_node_identity', lambda: identity)
    monkeypatch.setattr(cli, 'require_installed_identity', lambda _: None)
    monkeypatch.setattr(cli, '_installed_paths', lambda: paths)
    monkeypatch.setattr(cli, 'CODE_ROOT', code)
    monkeypatch.setenv('MDS_SWARM_RUNTIME_ASSIGNMENT_PATH', str(custody.history.path.with_name('smart_swarm_assignment.json')))
    monkeypatch.setattr('src.project_data.container_boundary.read_container_host_file', lambda _: proof)
    monkeypatch.setattr(sys, 'argv', ['mds_companion_data.py','--retire-native-run',proof['generation'],
                                    '--container-evidence','/run/mds-proof/stopped.json','--stopped'])
    assert cli.main()==0
    assert json.loads(capsys.readouterr().out)['method']=='docker-private-pid-exited'
    assert custody.status()['state']=='clean'


def test_stopped_status_cli_reads_verified_custody_without_preparation(container_run, monkeypatch, capsys):
    import importlib.util
    import sys
    code = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location('container_status_cli', code / 'tools/mds_companion_data.py')
    cli = importlib.util.module_from_spec(spec); spec.loader.exec_module(cli)
    paths, identity, code, custody, _, _ = container_run
    monkeypatch.setattr(cli, 'load_node_identity', lambda: identity)
    monkeypatch.setattr(cli, 'require_installed_identity', lambda _: None)
    monkeypatch.setattr(cli, '_installed_paths', lambda: paths)
    monkeypatch.setattr(cli, 'CODE_ROOT', code)
    monkeypatch.setenv('MDS_SWARM_RUNTIME_ASSIGNMENT_PATH', str(custody.history.path.with_name('smart_swarm_assignment.json')))
    def forbidden(*args, **kwargs):
        pytest.fail('A status read cannot prepare or retire history')
    monkeypatch.setattr(cli, 'prepare_command_storage', forbidden)
    monkeypatch.setattr(cli, 'retire_command_storage', forbidden)
    monkeypatch.setattr(sys, 'argv', ['mds_companion_data.py', '--native-run-status', '--stopped'])
    expected = custody.status()
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out) == {'status': 'native_run', 'run': expected}
    assert custody.status() == expected
    with commands._owner(paths):
        assert cli.main() == 1
    assert 'busy' in capsys.readouterr().err
