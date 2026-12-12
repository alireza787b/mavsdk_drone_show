"""Fresh stations publish the selected project’s installed show choices with the station."""
from contextlib import closing
import hashlib
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from src.project_data import custom_show_installation as custom, show_installation as standard
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import canonical_bytes
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService
from src.project_data.station_mission_assets import installed_show_selection_digest, snapshot_installed_shows
from tools import mds_station_data as maintenance


@pytest.mark.parametrize(('mode', 'bundle', 'has_designs'), [
    ('real', None, False),
    ('sitl', None, True),
    ('real', 'assets/starter/sitl-project.zip', True),
    ('sitl', 'app/dashboard/drone-dashboard/public/project-sample.zip', False),
])
def test_installed_normal_readers_and_source_pin(tmp_path, mode, bundle, has_designs):
    from station_custom_show import station_custom_show_dir, station_custom_show_info
    from station_skybrush import selected_skybrush

    paths = ProjectPaths(tmp_path / 'external', mode)
    backup = None
    if bundle:
        backup = tmp_path / 'project.zip'
        copyfile(Path(__file__).resolve().parents[1] / bundle, backup)
    receipt = maintenance.initialize_station(paths, restore_bundle=backup)
    if backup:
        assert receipt['station_aircraft'] == 0
        backup.write_bytes(b'changed after import')
    poisoned = tmp_path / 'checkout'
    poisoned.mkdir()
    (poisoned / 'active.csv').write_bytes(b'invalid')
    (poisoned / 'processed').write_bytes(b'invalid')

    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets, create=False))
        deps = SimpleNamespace(active_station_store=lambda: True, get_project_service=lambda: service,
                               shapes_dir=str(poisoned), skybrush_dir=str(poisoned / 'skybrush'))
        selected = selected_skybrush(deps)
        assert selected is not None and selected.root.is_relative_to(paths.assets)
        custom_dir = station_custom_show_dir(deps)
        assert custom_dir.is_relative_to(paths.assets)
        snapshot = snapshot_installed_shows(service, hw_id=1, pos_id=1)
        with catalog._transaction(write=False):
            assert installed_show_selection_digest(service) == snapshot.selection_digest
            snapshot.require_current(service)
            stations = [standard._selection(catalog), custom._selection(catalog)]
        assert all(station.revision == 1 for station in stations)
        if has_designs:
            assert selected.info() and station_custom_show_info(deps)['exists']
            for role, station, csv in zip(('standard_show', 'custom_show'), stations,
                                          (selected.processed / 'Drone 1.csv', custom_dir / 'active.csv')):
                descriptor = snapshot.manifest.assets[role]
                assert descriptor.sha256 == hashlib.sha256(csv.read_bytes()).hexdigest()
                assert descriptor.source_revision == hashlib.sha256(canonical_bytes(station.current)).hexdigest()
                assert descriptor.source_generation == station.revision
        else:
            assert set(snapshot.manifest.assets) == {'hover'}
            assert [station.current for station in stations] == [{}, {}]
            for read in (selected.info, lambda: station_custom_show_info(deps)):
                with pytest.raises(HTTPException) as absent:
                    read()
                assert absent.value.status_code == 404

        # A fresh-install helper called later must preserve the operator's selection.
        assert [owner.initialize_empty(service).token() for owner in (standard, custom)] == [
            station.token() for station in stations]
    assert maintenance.initialize_station(paths)['result'] == 'existing'


def test_failed_empty_custom_selection_leaves_fresh_mode_unpublished(tmp_path, monkeypatch):
    paths = ProjectPaths(tmp_path / 'external', 'real')
    def fail_publication(*args):
        raise OSError('injected package publication failure')
    with monkeypatch.context() as patch:
        patch.setattr(custom, '_publish', fail_publication)
        with pytest.raises(OSError, match='publication failure'):
            maintenance.initialize_station(paths)
    assert not paths.mode_root.exists()
    assert maintenance.initialize_station(paths)['result'] == 'initialized'


@pytest.mark.parametrize('owner', [standard, custom])
def test_fresh_empty_helper_has_one_revision_and_keeps_selected_data(tmp_path, owner):
    paths = ProjectPaths(tmp_path / 'external', 'real')
    paths.initialize()
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        first = owner.initialize_empty(service)
        assert first.revision == 1 and first.current == {} and first.previous is None
        assert owner.initialize_empty(service).token() == first.token()


def test_restored_designs_are_independent_after_original_bundle_disappears(tmp_path):
    bundle = tmp_path / 'backup.zip'
    copyfile(Path(__file__).resolve().parents[1] / 'assets/starter/sitl-project.zip', bundle)
    paths = ProjectPaths(tmp_path / 'external', 'real')
    maintenance.initialize_station(paths, restore_bundle=bundle)
    bundle.unlink()
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        for owner in (standard, custom):
            selected = owner._selection(catalog)
            assert selected.revision == 1 and selected.current
            assert owner.initialize_empty(service).token() == selected.token()
        first = snapshot_installed_shows(service, hw_id=1, pos_id=1)
        assert set(first.manifest.assets) == {'standard_show', 'custom_show', 'hover'}
    assert maintenance.initialize_station(paths)['result'] == 'existing'
