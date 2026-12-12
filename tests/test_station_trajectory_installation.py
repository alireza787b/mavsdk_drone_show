"""A processed station package is independent from drafts and from checkout files."""
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import hashlib

import pytest

from functions.swarm_session_manager import SwarmSessionManager
from functions.swarm_trajectory_utils import get_swarm_trajectory_folders
from functions import swarm_trajectory_service  # Import its GCS dependencies before fixture-only env overrides.
from src.project_data import trajectory_installation as installed
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService


@pytest.fixture
def local(tmp_path, monkeypatch):
    paths = ProjectPaths(tmp_path / 'station', 'real')
    paths.initialize()
    installed.prepare_workspace(paths)
    monkeypatch.setenv('MDS_DATA_ROOT', str(paths.root))
    monkeypatch.setenv('MDS_ACTIVE_CONFIG_BACKEND', 'sqlite')
    monkeypatch.setattr('functions.swarm_trajectory_utils.Params.sim_mode', False)
    monkeypatch.setattr('src.params.Params.sim_mode', False)
    manager = SwarmSessionManager()
    monkeypatch.setattr(manager, 'formation', lambda: [{'hw_id': 7, 'follow': 0}])
    monkeypatch.setattr(manager, 'generate_swarm_fingerprint', lambda: 'formation')
    monkeypatch.setattr(manager, 'generate_parameters_hash', lambda: 'params')
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        yield paths, ProjectService(catalog, AssetStore(paths.assets)), manager


def _csv_bytes(tag):
    return b't,lat,lon,alt,source\n' + b''.join(
        f'{index},48,2,100,{tag.hex()}\n'.encode() for index in range(10))


def package(manager, content=b'station artifact'):
    folder = Path(manager.folders['processed'])
    folder.mkdir(exist_ok=True)
    (folder / 'Drone 7.csv').write_bytes(_csv_bytes(content))
    return manager.create_processing_session([7], 1, expected_inputs=manager.input_identity())


def test_complete_package_immutable_objects_and_generations(local, monkeypatch):
    paths, service, manager = local
    assert Path(manager.folders['base']) == paths.mode_root / 'swarm_trajectory'
    assert get_swarm_trajectory_folders(base_dir=paths.root)['base'] == str(paths.root / 'shapes/swarm_trajectory')
    token = installed.selection(service.catalog).token()
    session = package(manager)
    original_put = service.assets.put
    def checked_put(*args, **kwargs):
        assert not service.catalog._db.in_transaction
        return original_put(*args, **kwargs)
    monkeypatch.setattr(service.assets, 'put', checked_put)
    first = installed.install_processed(service, manager, session, expected_token=token)
    assert first.revision == 1
    assert installed.install_processed(service, manager, session, expected_token=token).token() == first.token()
    descriptor, version = installed.verified_descriptor(service, first, 7)
    assert descriptor.selector == 7 and descriptor.source_revision == session.session_id
    assert descriptor.source_generation == 1 and descriptor.size_bytes == version[2]
    assert descriptor.sha256 == hashlib.sha256(_csv_bytes(b'station artifact')).hexdigest()
    assert installed.verified_descriptor(service, first, 23) is None
    newer = package(manager)
    with pytest.raises(RevisionConflict):
        installed.install_processed(service, manager, newer, expected_token=token)
    second = installed.install_processed(service, manager, newer, expected_token=first.token())
    assert second.revision == 2 and second.previous == first.current
    cleared = installed.clear_selection(service, expected_token=second.token())
    assert cleared.revision == 3 and cleared.current == {} and cleared.previous == second.current
    assert installed.verified_descriptor(service, cleared, 7) is None
    with service.assets.open(descriptor.sha256) as retained:
        assert retained.read() == _csv_bytes(b'station artifact')


def test_stale_incomplete_or_reused_session_preserves_selection(local):
    _, service, manager = local
    token = installed.selection(service.catalog).token()
    old = package(manager)
    first = installed.install_processed(service, manager, old, expected_token=token)
    folder = Path(manager.folders['processed'])
    (folder / 'Drone 7.csv').write_bytes(b'changed')
    with pytest.raises((ValueError, RevisionConflict)):
        installed.install_processed(service, manager, old, expected_token=first.token())
    other = package(manager, b'different bytes')
    counterfeit = replace(other, session_id=old.session_id)
    manager.save_session(counterfeit)
    with pytest.raises(RevisionConflict):
        installed.install_processed(service, manager, counterfeit, expected_token=first.token())
    assert installed.selection(service.catalog).token() == first.token()


def test_stopped_private_capture_and_mode_isolation(tmp_path):
    real = ProjectPaths(tmp_path / 'station', 'real')
    sitl = ProjectPaths(real.root, 'sitl')
    real.initialize()
    sitl.initialize()
    prior = tmp_path / 'prior'
    (prior / 'raw').mkdir(parents=True)
    private = prior / 'raw' / 'source file.csv'
    private.write_bytes(b'private source\r\n')
    root = installed.prepare_workspace(real, source=prior)
    assert (root / 'raw' / private.name).read_bytes() == private.read_bytes()
    assert installed.prepare_workspace(real, source=prior) == root
    private.write_bytes(b'changed')
    with pytest.raises(RevisionConflict):
        installed.prepare_workspace(real, source=prior)
    assert (root / 'raw' / private.name).read_bytes() == b'private source\r\n'
    (prior / 'raw' / 'redirect.csv').symlink_to(private)
    with pytest.raises((ValueError, OSError)):
        installed.prepare_workspace(sitl, source=prior)
    assert not (sitl.mode_root / 'swarm_trajectory').exists()


def test_process_commits_before_success_and_restores_old_files_on_failure(local, monkeypatch):
    from functions import swarm_trajectory_processor as processor
    _, service, manager = local
    revision = [0]
    def generate(_leaders, _recommendation, folders, _reloaded):
        revision[0] += 1
        Path(folders['processed'], 'Drone 7.csv').write_bytes(_csv_bytes(f'generated-{revision[0]}'.encode()))
        return {'success': True, 'outcome': 'success', 'processed_leaders': [7], 'processed_drones': 1}
    monkeypatch.setattr(processor, '_generate_trajectory_processing', generate)
    result = processor._execute_trajectory_processing([7], manager, {}, station_service=service)
    assert result['published'] is True
    first = installed.selection(service.catalog)
    assert first.current['session_id'] == manager.get_current_session().session_id == result['session_id']
    monkeypatch.setattr(service.assets, 'put', lambda *args, **kwargs: (_ for _ in ()).throw(OSError('disk full')))
    result = processor._execute_trajectory_processing([7], manager, {}, station_service=service)
    assert result['success'] is False
    assert (Path(manager.folders['processed']) / 'Drone 7.csv').read_bytes() == _csv_bytes(b'generated-1')
    assert manager.get_current_session().session_id == first.current['session_id']
    assert installed.selection(service.catalog).token() == first.token()


def test_stopped_cli_requires_exact_source_and_acknowledgment(paths_for_cli, tmp_path, capsys):
    import json
    from tools.mds_station_data import main
    path = tmp_path / 'old'
    path.mkdir()
    (path / 'operator notes').write_bytes(b'preserve me')
    args = ['trajectory-workspace', '--mode', 'real', '--data-root', str(paths_for_cli.root), '--source', str(path)]
    assert main(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    with pytest.raises(SystemExit) as missing_ack:
        main([*args, '--apply-review', receipt['review']])
    assert missing_ack.value.code == 1
    assert not (paths_for_cli.mode_root / 'swarm_trajectory').exists()
    assert main([*args, '--apply-review', receipt['review'], '--services-stopped']) == 0
    target = paths_for_cli.mode_root / 'swarm_trajectory'
    assert (target / 'operator notes').read_bytes() == b'preserve me'


@pytest.fixture
def paths_for_cli(tmp_path):
    paths = ProjectPaths(tmp_path / 'station', 'real')
    paths.initialize()
    return paths


def test_interrupted_publication_recovers_from_catalog_selection(local):
    import os
    from functions.swarm_trajectory_package import StagedTrajectoryPackage
    _, service, manager = local
    old = installed.install_processed(service, manager, package(manager), expected_token=installed.selection(service.catalog).token())
    stage = StagedTrajectoryPackage(manager.folders, manager.session_file)
    stage.record_recovery_basis(old)
    (Path(stage.folders['processed']) / 'Drone 7.csv').write_bytes(_csv_bytes(b'new'))
    backup = stage.root / 'previous-processed'
    active = Path(manager.folders['processed'])
    os.replace(active, backup)
    os.replace(stage.folders['processed'], active)
    os.replace(manager.session_file, stage.root / 'previous-session.json')
    StagedTrajectoryPackage.recover(manager.folders, old)
    assert not stage.root.exists()
    assert manager.get_current_session().session_id == old.current['session_id']
    assert (active / 'Drone 7.csv').read_bytes() == _csv_bytes(b'station artifact')


def test_commit_response_lost_retains_new_package_and_recovers(local, monkeypatch):
    from functions import swarm_trajectory_processor as processor
    from functions.swarm_trajectory_package import StagedTrajectoryPackage
    _, service, manager = local
    def generate(_leaders, _recommendation, folders, _reloaded):
        Path(folders['processed'], 'Drone 7.csv').write_bytes(_csv_bytes(b'new'))
        return {'success': True, 'outcome': 'success', 'processed_leaders': [7], 'processed_drones': 1}
    monkeypatch.setattr(processor, '_generate_trajectory_processing', generate)
    actual = installed.install_processed
    def lost(*args, **kwargs):
        actual(*args, **kwargs)
        raise OSError('lost commit response')
    monkeypatch.setattr(installed, 'install_processed', lost)
    result = processor._execute_trajectory_processing([7], manager, {}, station_service=service)
    assert result['success'] is False
    current = installed.selection(service.catalog)
    assert current.revision == 1
    assert list(Path(manager.folders['base']).glob('.trajectory-stage-*'))
    StagedTrajectoryPackage.recover(manager.folders, current)
    assert manager.get_current_session().session_id == current.current['session_id']
    assert (Path(manager.folders['processed']) / 'Drone 7.csv').read_bytes() == _csv_bytes(b'new')
    assert not list(Path(manager.folders['base']).glob('.trajectory-stage-*'))


def test_stopped_import_into_new_station_keeps_original_session(tmp_path, monkeypatch, capsys):
    import json
    from functions.trajectory_formation import save_formation
    from tools.mds_station_data import main
    old_root = tmp_path / 'old'
    old_root.mkdir()
    original_paths = ProjectPaths(old_root, 'real')
    original_paths.initialize()
    old = installed.prepare_workspace(original_paths)
    formation = [{'hw_id': 7, 'follow': 0, 'offset_x': 0., 'offset_y': 0., 'offset_z': 0., 'frame': 'ned'}]
    monkeypatch.setattr('functions.swarm_trajectory_utils.Params.sim_mode', False)
    monkeypatch.setattr('src.params.Params.sim_mode', False)
    monkeypatch.setenv('MDS_ACTIVE_CONFIG_BACKEND', 'sqlite')
    monkeypatch.setenv('MDS_DATA_ROOT', str(original_paths.root))
    from functions.trajectory_formation import read_formation
    baseline = read_formation(old, fallback=lambda: formation)
    save_formation(formation, baseline['revision'], base=old, fallback=lambda: formation)
    session = package(SwarmSessionManager(), b'previous package')
    target_paths = ProjectPaths(tmp_path / 'replacement', 'real')
    target_paths.initialize()
    installed.prepare_workspace(target_paths)
    AssetStore(target_paths.assets)
    with closing(ProjectCatalog(target_paths.catalog)):
        pass
    args = ['trajectory-workspace', '--mode', 'real', '--data-root', str(target_paths.root), '--source', str(old)]
    assert main(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert main([*args, '--apply-review', receipt['review'], '--services-stopped']) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied['package'] == {'state': 'verified', 'session_id': session.session_id, 'generation': 1}
    with closing(ProjectCatalog(target_paths.catalog)) as catalog:
        assert installed.selection(catalog).current['session_id'] == session.session_id
    assert (old / 'processed' / 'Drone 7.csv').read_bytes() == _csv_bytes(b'previous package')


def test_session_id_cannot_be_rebound_after_multiple_generations(local):
    _, service, manager = local
    a = package(manager, b'A')
    current = installed.install_processed(service, manager, a, expected_token=installed.selection(service.catalog).token())
    for data in (b'B', b'C'):
        basis = current.token()
        current = installed.install_processed(service, manager, package(manager, data), expected_token=basis)
    counterfeit = replace(package(manager, b'D'), session_id=a.session_id)
    manager.save_session(counterfeit)
    with pytest.raises(RevisionConflict):
        installed.install_processed(service, manager, counterfeit, expected_token=current.token())
    assert installed.selection(service.catalog).token() == current.token()


def test_pending_publication_is_unavailable_for_read_and_clear_is_mode_local(local, monkeypatch):
    from functions import swarm_trajectory_service as api
    from functions.swarm_trajectory_package import StagedTrajectoryPackage
    _, service, manager = local
    monkeypatch.setattr(api, 'SwarmSessionManager', lambda: manager)
    start = installed.selection(service.catalog)
    selected = installed.install_processed(service, manager, package(manager), expected_token=start.token())
    with StagedTrajectoryPackage(manager.folders, manager.session_file):
        with pytest.raises(RevisionConflict, match='publication'):
            installed.verified_descriptor(service, selected, 7)
    assert api.clear_all_payload(station_service=service)['success']
    assert installed.selection(service.catalog).revision == 2
    assert installed.selection(service.catalog).current == {}


def test_v13_upgrade_rolls_back_if_writing_session_history_fails(paths_for_cli, monkeypatch):
    import sqlite3
    from src.project_data import hover_installation as hover
    from src.project_data.catalog import SCHEMA_VERSION
    paths = paths_for_cli
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        stock = hover.seed_stock(service)
        with catalog._transaction():
            catalog._db.execute('ALTER TABLE configuration_assignments DROP COLUMN effective_configuration_digest')
            catalog._db.execute('DROP TABLE station_trajectory_sessions')
            catalog._db.execute('DROP TABLE station_trajectory')
            catalog._db.execute('PRAGMA user_version=13')
    real_connect = sqlite3.connect
    def fail_history(*args, **kwargs):
        db = real_connect(*args, **kwargs)
        db.set_authorizer(lambda action, name, *_: sqlite3.SQLITE_DENY
                          if action == sqlite3.SQLITE_CREATE_TABLE and name == 'station_trajectory_sessions'
                          else sqlite3.SQLITE_OK)
        return db
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, 'connect', fail_history)
        with pytest.raises(sqlite3.DatabaseError):
            ProjectCatalog(paths.catalog)
    with closing(real_connect(paths.catalog)) as old:
        assert old.execute('PRAGMA user_version').fetchone()[0] == 13
        assert not old.execute("SELECT name FROM sqlite_master WHERE name LIKE 'station_trajectory%'").fetchall()
    for _ in range(2):
        with closing(ProjectCatalog(paths.catalog)) as upgraded:
            assert upgraded._db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
            assert hover.selection(upgraded).token() == stock.token()
            assert installed.selection(upgraded).revision == 0


def test_process_death_mid_swap_restores_previous_session(local):
    import subprocess
    import sys
    from functions.swarm_trajectory_package import StagedTrajectoryPackage
    paths, service, manager = local
    old = installed.install_processed(service, manager, package(manager), expected_token=installed.selection(service.catalog).token())
    # A separate OS process exits without running Python cleanup after the first directory swap.
    script = """
import os, sys
from pathlib import Path
from src.project_data.catalog import ProjectCatalog
from src.project_data.trajectory_installation import selection
from functions.swarm_trajectory_package import StagedTrajectoryPackage
base, db = map(Path, sys.argv[1:])
folders = {key: str(base / key) for key in ('processed', 'plots')}
stage = StagedTrajectoryPackage(folders, str(base / '.trajectory_session.json'))
(Path(stage.folders['processed']) / 'Drone 7.csv').write_bytes(b'interrupted candidate')
stage.record_recovery_basis(selection(ProjectCatalog(db)))
os.replace(base / 'processed', stage.root / 'previous-processed')
os.replace(stage.folders['processed'], base / 'processed')
os._exit(73)
"""
    stopped = subprocess.run([sys.executable, '-c', script, manager.folders['base'], paths.catalog], check=False)
    assert stopped.returncode == 73
    with installed.workspace_writer(service, manager.folders['base']):
        StagedTrajectoryPackage.recover(manager.folders, installed.selection(service.catalog))
    assert manager.get_current_session().session_id == old.current['session_id']
    assert (Path(manager.folders['processed']) / 'Drone 7.csv').read_bytes() == _csv_bytes(b'station artifact')


def test_reopen_checks_station_session_metadata_against_retained_identity(local):
    from src.project_data.contracts import canonical_bytes
    _, service, manager = local
    old = installed.selection(service.catalog)
    selected = installed.install_processed(service, manager, package(manager), expected_token=old.token())
    corrupted = selected.current
    corrupted['files']['7']['size_bytes'] += 1
    with service.catalog._transaction():
        service.catalog._db.execute('UPDATE station_trajectory SET current_package=? WHERE id=1',
                                    (canonical_bytes(corrupted).decode(),))
    with pytest.raises(ValueError, match='session identity'):
        installed.selection(service.catalog)


def test_wrong_aircraft_inventory_rejected_even_when_session_count_matches(local, monkeypatch):
    _, service, manager = local
    start = installed.selection(service.catalog)
    session = package(manager)
    monkeypatch.setattr(manager, 'formation', lambda: [{'hw_id': 8}])
    with pytest.raises(ValueError, match='inventory'):
        installed.install_processed(service, manager, session, expected_token=start.token())
    assert installed.selection(service.catalog).revision == 0


def test_invalid_processed_csv_cannot_become_installed_package(local):
    _, service, manager = local
    output = Path(manager.folders['processed'])
    output.mkdir(exist_ok=True)
    (output / 'Drone 7.csv').write_bytes(b't,lat,lon,alt\n0,48,2,100\n1,nan,2,100\n')
    session = manager.create_processing_session([7], 1, expected_inputs=manager.input_identity())
    with pytest.raises(ValueError, match='finite'):
        installed.install_processed(service, manager, session, expected_token=installed.selection(service.catalog).token())
    assert installed.selection(service.catalog).revision == 0


def test_leader_structure_uses_the_same_owned_formation(local, monkeypatch):
    _, _, manager = local
    monkeypatch.setattr(manager, 'formation', lambda: [{'hw_id': 7, 'follow': 0}])
    monkeypatch.setattr('functions.swarm_session_manager.fetch_swarm_data',
        lambda: (_ for _ in ()).throw(AssertionError('live formation fallback')))
    assert manager.get_expected_top_leaders() == [7]


def test_changed_processed_bytes_never_publish_an_unreviewed_object(local):
    _, service, manager = local
    session = package(manager)
    changed = _csv_bytes(b'unreviewed bytes')
    (Path(manager.folders['processed']) / 'Drone 7.csv').write_bytes(changed)
    checksum = hashlib.sha256(changed).hexdigest()
    target = service.assets.root / 'objects' / checksum[:2] / checksum
    assert not target.exists()
    with pytest.raises(RevisionConflict):
        installed.install_processed(service, manager, session, expected_token=installed.selection(service.catalog).token())
    assert not target.exists()


@pytest.mark.parametrize('first,count', [(0, 2), (28800, 2)])
def test_processed_runtime_sample_bounds_match_managed_child(local, first, count):
    _, service, manager = local
    output = Path(manager.folders['processed'])
    output.mkdir(exist_ok=True)
    (output / 'Drone 7.csv').write_bytes(b't,lat,lon,alt\n' + b''.join(
        f'{first+i},48,2,100\n'.encode() for i in range(count)))
    session = manager.create_processing_session([7], 1, expected_inputs=manager.input_identity())
    with pytest.raises(ValueError, match='samples'):
        installed.install_processed(service, manager, session, expected_token=installed.selection(service.catalog).token())
    assert installed.selection(service.catalog).revision == 0


def test_process_preflight_cannot_write_formation_outside_workspace_lease(local, monkeypatch):
    from functions import swarm_trajectory_processor as processor
    _, service, manager = local
    target = Path(manager.folders['base']) / 'formation.json'
    monkeypatch.setattr(processor, 'ensure_formation_snapshot', lambda: target.write_text('mutated'))
    with installed.workspace_writer(service, manager.folders['base']):
        result = processor.process_swarm_trajectories(auto_reload=False, station_service=service)
    assert result['success'] is False
    assert not target.exists()
