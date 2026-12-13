from contextlib import closing
from hashlib import sha256
import json
import os
from types import SimpleNamespace

import pytest

from src.project_data import show_installation as standard
from src.project_data.active_station import build_staged_database
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService
from src.project_data.sitl_placement import review_spawn
from src.project_data.sitl_spawn import read_spawn, spawn_record


ORIGIN = {'lat': 0, 'lon': 0, 'alt': 0, 'alt_source': 'manual', 'version': 2}
FLEET = [{'hw_id': '01', 'pos_id': '02'}, {'hw_id': 2, 'pos_id': 1}]


@pytest.fixture
def station(tmp_path):
    paths = ProjectPaths(tmp_path / 'data', 'sitl')
    code = tmp_path / 'code'
    (code / 'data').mkdir(parents=True)
    (code / 'data/origin.sitl.default.json').write_text(json.dumps({**ORIGIN, 'lat': 27.1, 'alt': 91}))
    (code / 'config_sitl.json').write_text('legacy-conflict')
    return SimpleNamespace(paths=paths, code=code)


def prepare(station, files=None, *, empty=False, unreviewed=False):
    paths = station.paths
    paths.initialize()
    paths.active_station.parent.mkdir()
    paths.active_station.touch()
    build_staged_database(paths.active_station, 'sitl', FLEET, [], origin=ORIGIN)
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        if unreviewed:
            return None
        if empty:
            standard.initialize_empty(service)
            return None
        files = files or {'processed/Drone 1.csv': b'idx,py,px\n0,30,0\n',
                          'processed/Drone 2.csv': b'px,py\n40,0\n'}
        package = dict(filename=None, drone_count=len(files), duration_ms=0, max_altitude=0,
                       files={name: sha256(value).hexdigest() for name, value in files.items()})
        directory = standard._directory(service, package)
        directory.parent.mkdir(mode=0o700)
        directory.mkdir(mode=0o700)
        for folder in standard._FOLDERS.values():
            (directory / folder).mkdir(mode=0o700)
        for relative, value in files.items():
            path = directory / relative
            path.write_bytes(value)
            path.chmod(0o400)
        with catalog._transaction():
            standard._selection(catalog).commit(catalog, standard._TABLE, package, None, 'fixture')
        return directory


def review(station, hw_id):
    with review_spawn(station.paths, station.code, hw_id) as result:
        return result


def test_installed_station_position_and_msl_zero_select_the_external_offsets(station):
    prepare(station)
    before = station.paths.catalog.read_bytes(), station.paths.active_station.read_bytes()
    first, second = (review(station, hw_id)['pose'] for hw_id in (1, 2))
    assert first['source'] == second['source'] == 'installed-standard-show'
    assert first['pos_id'] == 2 and (first['north'], first['east']) == (40, 0)
    assert second['pos_id'] == 1 and (second['north'], second['east']) == (0, 30)
    assert first['longitude'] == second['latitude'] == first['origin']['alt'] == 0
    assert first['latitude'] > 0 and second['longitude'] > 0
    assert first['show_revision'] == second['show_revision'] == 1
    assert first['show_digest'] == second['show_digest']
    assert before == (station.paths.catalog.read_bytes(), station.paths.active_station.read_bytes())


def test_absent_station_uses_packaged_starter_and_existing_origin_takes_precedence(station):
    fresh = review(station, 3)['pose']
    assert fresh['source'] == 'simulator-starter' and fresh['pos_id'] is None
    assert fresh['east'] == 20 and fresh['origin']['alt'] == 91
    assert not station.paths.root.exists()
    prepare(station)
    unassigned = review(station, 3)['pose']
    assert unassigned['source'] == 'simulator-starter' and unassigned['pos_id'] is None
    assert unassigned['origin']['alt'] == 0 and unassigned['east'] == 20


def test_explicitly_empty_selection_records_starter_spacing_for_configured_row(station):
    prepare(station, empty=True)
    pose = review(station, 2)['pose']
    assert pose['source'] == 'empty-standard-show' and pose['pos_id'] == 1
    assert pose['east'] == 10 and pose['origin']['alt'] == 0


@pytest.mark.parametrize('bad', ['unreviewed', 'missing-slot', 'corrupt-selected-file', 'corrupt-station'])
def test_configured_station_damage_is_never_fallback(station, bad):
    if bad == 'unreviewed':
        prepare(station, unreviewed=True)
    elif bad == 'missing-slot':
        prepare(station, {'processed/Drone 1.csv': b'px,py\n0,0\n'})
    else:
        directory = prepare(station)
        if bad == 'corrupt-selected-file':
            path = directory / 'processed/Drone 2.csv'
            path.chmod(0o600)
            path.write_bytes(b'px,py\n42,1\n')
            path.chmod(0o400)
        else:
            station.paths.active_station.unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        review(station, 1)


def test_removing_mode_root_during_source_review_never_supplies_valid_pose(station):
    prepare(station)
    with pytest.raises(FileNotFoundError):
        with review_spawn(station.paths, station.code, 1):
            station.paths.mode_root.rename(station.paths.mode_root.with_name('offline'))


@pytest.fixture
def runtime(station, tmp_path, monkeypatch):
    root = tmp_path / 'slot-data'
    root.mkdir()
    directory = tmp_path / 'launch'
    directory.mkdir()
    identity = {'runtime_mode': 'sitl', 'hw_id': 6, 'node_uuid': '22222222-3333-4444-8555-666666666666'}
    launch = dict(version=1, engine_id='fixture', container_id='a' * 64,
                  node_uuid=identity['node_uuid'], data_root=str(root))
    launch_file = directory / 'launch.json'
    launch_file.write_text(json.dumps(launch))
    spawn = spawn_record(review(station, 6)['pose'], launch, identity)
    spawn_file = directory / 'spawn.json'
    spawn_file.write_text(json.dumps(spawn))
    monkeypatch.setattr(os, 'fstatvfs', lambda fd: SimpleNamespace(f_flag=os.ST_RDONLY))
    return SimpleNamespace(root=root, identity=identity, launch=launch_file, spawn_file=spawn_file, spawn=spawn)


def test_runtime_reads_only_fixed_snapshot_even_after_station_disappears(runtime, station):
    fresh = read_spawn(runtime.launch, runtime.identity, runtime.root)
    (station.code / 'data/origin.sitl.default.json').unlink()
    assert read_spawn(runtime.launch, runtime.identity, runtime.root) == fresh


@pytest.mark.parametrize(('field', 'value'), [('mode', 'real'), ('hw_id', 5), ('version', True),
    ('node_uuid', '66666666-3333-4444-8555-222222222222'), ('container_id', 'b' * 64)])
def test_runtime_rejects_spawn_for_another_exact_identity(runtime, field, value):
    runtime.spawn_file.write_text(json.dumps(dict(runtime.spawn, **{field: value})))
    with pytest.raises(ValueError, match='does not match'):
        read_spawn(runtime.launch, runtime.identity, runtime.root)


def test_runtime_missing_spawn_is_a_start_error(runtime):
    runtime.spawn_file.unlink()
    with pytest.raises(FileNotFoundError):
        read_spawn(runtime.launch, runtime.identity, runtime.root)
