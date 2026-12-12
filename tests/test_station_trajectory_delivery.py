"""Installed generation and dispatch share exact source identity, independent of show slots."""
from pathlib import Path
import hashlib

import pytest
from src.project_data import trajectory_installation as installed
from src.project_data.station_mission_assets import snapshot_installed_shows, installed_show_selection_digest
from src.project_data.contracts import RevisionConflict
from tests.test_station_trajectory_installation import local, package


def test_trajectory_only_snapshot_selects_hw_and_fences_clear(local):
    _, service, manager = local
    session = package(manager)
    selected = installed.install_processed(service, manager, session, expected_token=installed.selection(service.catalog).token())
    snapshot = snapshot_installed_shows(service, hw_id=7, pos_id=2)
    assert set(snapshot.manifest.assets) == {'swarm_trajectory'}
    descriptor = snapshot.manifest.assets['swarm_trajectory']
    assert descriptor.selector == 7 and descriptor.source_revision == session.session_id
    assert descriptor.source_generation == 1
    assert snapshot.manifest.show_starts == {}
    with service.catalog._transaction(write=False):
        assert installed_show_selection_digest(service) == snapshot.selection_digest
        snapshot.require_current(service)
    absent = snapshot_installed_shows(service, hw_id=23, pos_id=7)
    assert absent.manifest.assets == {}
    assert absent.selection_digest == snapshot.selection_digest
    installed.clear_selection(service, expected_token=selected.token())
    after = snapshot_installed_shows(service, hw_id=7, pos_id=2)
    assert after.manifest.assets == {} and after.selection_digest != snapshot.selection_digest
    with service.catalog._transaction(write=False), pytest.raises(RevisionConflict):
        snapshot.require_current(service)


def test_gcs_dispatch_matches_selected_session_and_refuses_unpublished_generation(local):
    from functions.swarm_trajectory_service import get_dispatch_package_payload, SwarmTrajectoryError
    _, service, manager = local
    # The fixture's manager fingerprints are deterministic; the dispatcher creates
    # another instance, so share those fixture observations without network calls.
    from unittest.mock import patch
    raw = Path(manager.folders['raw'])
    raw.mkdir(exist_ok=True)
    (raw / 'Drone 7.csv').write_text('t,lat,lon,alt\n0,48,2,100\n1,48,2,100\n')
    session = package(manager)
    with patch('functions.swarm_trajectory_service.SwarmSessionManager', return_value=manager):
        with pytest.raises(SwarmTrajectoryError, match='Installed'):
            get_dispatch_package_payload(['7'], station_service=service)
        installed.install_processed(service, manager, session, expected_token=installed.selection(service.catalog).token())
        first = get_dispatch_package_payload(['7'], station_service=service)
        assert first['revision'] == session.session_id
        assert first['files']['7'] == hashlib.sha256(Path(manager.folders['processed'], 'Drone 7.csv').read_bytes()).hexdigest()
        package(manager)  # Identical bytes under a new, uncommitted processing session.
        with pytest.raises(SwarmTrajectoryError, match='Installed'):
            get_dispatch_package_payload(['7'], station_service=service)


def test_pending_publication_cannot_be_dispatched(local):
    from functions.swarm_trajectory_package import StagedTrajectoryPackage
    from functions.swarm_trajectory_service import get_dispatch_package_payload, SwarmTrajectoryError
    from unittest.mock import patch
    _, service, manager = local
    raw = Path(manager.folders['raw'])
    raw.mkdir(exist_ok=True)
    (raw / 'Drone 7.csv').write_text('input')
    session = package(manager)
    current = installed.install_processed(service, manager, session, expected_token=installed.selection(service.catalog).token())
    with StagedTrajectoryPackage(manager.folders, manager.session_file) as staged:
        staged.record_recovery_basis(current)
        with patch('functions.swarm_trajectory_service.SwarmSessionManager', return_value=manager):
            with pytest.raises(SwarmTrajectoryError, match='publication'):
                get_dispatch_package_payload(['7'], station_service=service)


def test_clear_retires_selection_before_removing_workspace(local, monkeypatch):
    from functions import swarm_trajectory_service as workspace
    from unittest.mock import patch
    _, service, manager = local
    session = package(manager)
    current = installed.install_processed(service, manager, session, expected_token=installed.selection(service.catalog).token())
    unlink = Path.unlink
    observations = []
    def interrupted(path, *args, **kwargs):
        if path.parent in (Path(manager.folders['processed']), Path(manager.folders['raw'])):
            observations.append(installed.selection(service.catalog))
            raise OSError('interrupted first removal')
        return unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', interrupted)
    with patch('functions.swarm_trajectory_service.get_swarm_trajectory_folders', return_value=manager.folders):
        with pytest.raises(OSError):
            workspace.clear_all_payload(station_service=service)
    assert observations and observations[0].revision == current.revision + 1
    assert observations[0].current == {}
    assert snapshot_installed_shows(service, hw_id=7, pos_id=2).manifest.assets == {}
