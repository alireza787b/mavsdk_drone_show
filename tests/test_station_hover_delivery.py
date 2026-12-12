"""Fresh/default Hover, immutable assignments and the maintenance entry share one owner."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from src.project_data import hover_installation as hover
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict, canonical_bytes
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService
from src.project_data.station_mission_assets import installed_show_selection_digest, snapshot_installed_shows
from tests.test_station_hover import service, paths, write_csv
from tests.test_receiver_configuration import prepared
from tests.test_station_mission_assets import installed
from tests.test_project_show_resources import services
from tools.mds_station_data import initialize_station

ROOT = Path(__file__).resolve().parents[1]


def pin(service):
    with service.catalog._transaction(write=False):
        return installed_show_selection_digest(service)


def test_fresh_modes_seed_stock_and_existing_setup_preserves_private_selection(tmp_path):
    for mode in ('real', 'sitl'):
        paths = ProjectPaths(tmp_path / 'external', mode)
        result = initialize_station(paths)
        with closing(ProjectCatalog(paths.catalog)) as catalog:
            service = ProjectService(catalog, AssetStore(paths.assets))
            selected = hover.selection(catalog)
            assert selected.revision == 1 and selected.current['sha256'] == hover.STOCK_SHA256
            private = write_csv(tmp_path / f'{mode}-private.csv')
            selected = hover.apply_import(service, private, hover.review_import(service, private), actor='operator')
        assert initialize_station(paths)['project_id'] == result['project_id']
        with closing(ProjectCatalog(paths.catalog)) as catalog:
            assert hover.selection(catalog).current == selected.current


def test_hover_only_publication_and_replacement_fences_snapshot(service, tmp_path):
    assert pin(service) is None
    stock = hover.seed_stock(service)
    source = pin(service)
    assert source is not None
    snapshot = snapshot_installed_shows(service, hw_id=1, pos_id=7)
    assert set(snapshot.manifest.assets) == {'hover'}
    assert snapshot.manifest.show_starts == {}
    assert snapshot.selection_digest == source
    with service.catalog._transaction(write=False):
        snapshot.require_current(service)
    private = write_csv(tmp_path / 'override.csv')
    selected = hover.apply_import(service, private, hover.review_import(service, private), actor='operator')
    assert pin(service) != source
    with service.catalog._transaction(write=False), pytest.raises(RevisionConflict):
        snapshot.require_current(service)
    changed = snapshot_installed_shows(service, hw_id=1, pos_id=7)
    assert changed.manifest.assets['hover'].source_generation == 2
    hover.rollback(service, selected.token(), actor='operator')
    returned = snapshot_installed_shows(service, hw_id=1, pos_id=7)
    assert returned.manifest.assets['hover'].sha256 == stock.current['sha256']
    assert returned.manifest.assets['hover'].source_generation == 3
    assert returned.selection_digest not in (source, changed.selection_digest)


def test_existing_show_source_digest_unchanged_until_hover_review(installed):
    from src.project_data import show_installation as standard, custom_show_installation as custom
    service = installed[0]
    stations = (standard._selection(service.catalog), custom._selection(service.catalog))
    expected = hashlib.sha256(canonical_bytes({'mission_assets_version': 2,
        'selections': [[station.revision, station.current] for station in stations]})).hexdigest()
    assert pin(service) == expected
    assert set(snapshot_installed_shows(service, hw_id=7, pos_id=2).manifest.assets) == {'standard_show', 'custom_show'}
    hover.seed_stock(service)
    assert pin(service) != expected
    assert set(snapshot_installed_shows(service, hw_id=7, pos_id=2).manifest.assets) == {'standard_show', 'custom_show', 'hover'}


def test_fresh_seed_failure_does_not_publish_station(tmp_path, monkeypatch):
    monkeypatch.setattr(hover, '_STOCK_PATH', write_csv(tmp_path / 'hover_test.csv'))
    paths = ProjectPaths(tmp_path / 'external', 'real')
    with pytest.raises(ValueError, match='release'):
        initialize_station(paths)
    assert not paths.mode_root.exists()


def test_cli_review_apply_retry_and_rollback_are_json_roundtrip(tmp_path):
    paths = ProjectPaths(tmp_path / 'station', 'real')
    initialize_station(paths)
    def run(*args):
        result = subprocess.run([sys.executable, 'tools/mds_station_data.py', 'hover', '--mode', 'real',
            '--data-root', str(paths.root), *args], cwd=ROOT, capture_output=True, text=True, timeout=20)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    before = run()
    assert before['current']['sha256'] == hover.STOCK_SHA256
    private = write_csv(tmp_path / 'custom-hover.csv')
    review = run('--source', str(private))
    receipt = tmp_path / 'review.json'
    receipt.write_text(json.dumps(review))
    selected = run('--apply-review', str(receipt))
    assert selected['revision'] == 2 and selected['current']['sha256'] != hover.STOCK_SHA256
    assert run('--apply-review', str(receipt)) == selected
    restored = run('--rollback', selected['station_revision'])
    assert restored['revision'] == 3 and restored['current'] == before['current']


def test_hover_only_receiver_assignment_is_immutable(prepared, tmp_path):
    from src.project_data.receiver_configuration import ReceiverConfigurationStore
    service, project, target = prepared
    hover.seed_stock(service)
    store = ReceiverConfigurationStore(service)
    first = store.prepare(target=target, project_id=project, resource_revision=1,
        expected_generation=None, mission_source_digest=pin(service), actor='operator')
    assert set(first['projection']['mission_assets']['assets']) == {'hover'}
    private = write_csv(tmp_path / 'changed-hover.csv')
    hover.apply_import(service, private, hover.review_import(service, private), actor='operator')
    assert store.current(target) == first
    second = store.prepare(target=target, project_id=project, resource_revision=1,
        expected_generation=1, mission_source_digest=pin(service), actor='operator')
    assert second['projection']['revision'] == 2
    assert second['projection']['mission_assets']['assets']['hover']['source_generation'] == 2
    assert second['projection']['digest'] != first['projection']['digest']
