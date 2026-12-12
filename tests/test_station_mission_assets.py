"""Installed show bytes, not a mutable project draft, feed receiver manifests."""
import hashlib
from contextlib import closing

import pytest

from src.project_data import custom_show_installation as custom, show_installation as standard
from src.project_data.contracts import RevisionConflict
from tests.test_project_show_resources import (
    services, selected_project, staged_package, staged_custom_show, save, save_custom,
    _skybrush_action, _station_action,
)


@pytest.fixture
def installed(services, tmp_path):
    service = services('station')
    generation = selected_project(service)  # HW7 deliberately occupies position2.
    legacy = tmp_path / 'old-show'
    custom_legacy = tmp_path / 'old-custom'
    package = staged_package(tmp_path, 'installed', slots=(2, 10))
    custom_package = staged_custom_show(tmp_path, 'installed-custom')
    save(service, package, generation)
    save_custom(service, custom_package, generation)
    _skybrush_action(service, legacy, standard.review_installation(service, legacy))
    _station_action(service, custom_legacy, custom.review_installation(service, custom_legacy))
    return service, generation, legacy, custom_legacy, package, custom_package


def snapshot(service, **kwargs):
    from src.project_data.station_mission_assets import snapshot_installed_shows
    return snapshot_installed_shows(service, hw_id=7, pos_id=2, **kwargs)


def test_snapshot_selects_position_and_installed_bytes_without_holding_sqlite(installed, monkeypatch):
    service, _, _, _, package, custom_package = installed
    put = service.assets.put
    def checked_put(*args, **kwargs):
        assert not service.catalog._db.in_transaction
        return put(*args, **kwargs)
    monkeypatch.setattr(service.assets, 'put', checked_put)
    pinned = snapshot(service)
    manifest = pinned.manifest
    assert set(manifest.assets) == {'standard_show', 'custom_show'}
    for role, path in [('standard_show', package['processed_dir'] / 'Drone 2.csv'),
                       ('custom_show', custom_package['csv_path'])]:
        descriptor = manifest.assets[role]
        assert descriptor.source_generation == 1
        assert descriptor.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
        assert descriptor.size_bytes == path.stat().st_size
        with service.assets.open(descriptor.sha256) as stream:
            assert stream.read() == path.read_bytes()
    assert manifest.assets['standard_show'].selector == 2
    assert manifest.assets['custom_show'].selector is None
    assert manifest.version == 2
    assert {key: value.model_dump() for key, value in manifest.show_starts.items()} == {
        '2': {'x': 2.0, 'y': 0.0}, '10': {'x': 10.0, 'y': 0.0}}
    manifest.assets.clear()
    assert len(pinned.manifest.assets) == 2  # Detached view, not mutable review authority.
    with pytest.raises(RuntimeError, match='transaction'):
        pinned.require_current(service)
    with service.catalog._transaction(write=False):
        pinned.require_current(service)


def test_saved_draft_does_not_replace_installed_package(installed, tmp_path):
    service, generation, *_ = installed
    first = snapshot(service)
    save(service, staged_package(tmp_path, 'uninstalled', slots=(2,)), generation, expected_revision=1)
    save_custom(service, staged_custom_show(tmp_path, 'uninstalled-custom'), generation, expected_revision=1)
    assert snapshot(service).manifest == first.manifest
    assert snapshot(service).selection_digest == first.selection_digest
    with service.catalog._transaction(write=False):
        first.require_current(service)


def test_geometry_is_read_once_per_verified_installed_package(installed, monkeypatch):
    import src.coordinate_utils as coordinates
    from src.project_data.station_mission_assets import snapshot_installed_shows
    actual = coordinates.read_trajectory_start
    reads = []
    def counted(stream):
        reads.append(True)
        return actual(stream)
    monkeypatch.setattr(coordinates, 'read_trajectory_start', counted)
    first = snapshot(installed[0])
    other = snapshot_installed_shows(installed[0], hw_id=2, pos_id=10)
    assert first.manifest.show_starts == other.manifest.show_starts
    assert len(reads) == 2


def test_package_change_and_rollback_have_new_generations(installed, tmp_path):
    service, generation, legacy, *_ = installed
    first = snapshot(service)
    save(service, staged_package(tmp_path, 'replacement', slots=(2,)), generation, expected_revision=1)
    _skybrush_action(service, legacy, standard.review_installation(service, legacy))
    second = snapshot(service)
    assert second.selection_digest != first.selection_digest
    assert second.manifest.assets['standard_show'].source_generation == 2
    with service.catalog._transaction(write=False), pytest.raises(RevisionConflict):
        first.require_current(service)
    _skybrush_action(service, legacy, standard.review_installation(service, legacy), 'rollback')
    third = snapshot(service)
    assert third.manifest.assets['standard_show'].sha256 == first.manifest.assets['standard_show'].sha256
    assert third.manifest.assets['standard_show'].source_generation == 3
    assert third.selection_digest not in {first.selection_digest, second.selection_digest}


def test_explicit_empty_installation_omits_roles_and_preserves_no_checkout_fallback(installed):
    service, _, legacy, custom_legacy, *_ = installed
    _skybrush_action(service, legacy, standard.review_installation(service, legacy), 'rollback')
    _station_action(service, custom_legacy, custom.review_installation(service, custom_legacy), 'rollback')
    assert snapshot(service).manifest.assets == {}


def test_snapshot_survives_catalog_reopen_and_retains_private_legacy_rollback(services, tmp_path):
    from src.project_data.catalog import ProjectCatalog
    from src.project_data.service import ProjectService
    from src.project_data.assets import AssetStore
    from tests.test_project_show_resources import _legacy_swarm, _CUSTOM_CSV
    service = services('private-station')
    generation = selected_project(service)
    legacy = tmp_path / 'private-show'
    _legacy_swarm(legacy, staged_package(tmp_path, 'private-baseline', slots=(2,)))
    custom_legacy = tmp_path / 'private-custom'
    custom_legacy.mkdir()
    private_csv = _CUSTOM_CSV.replace(b'6.5,14', b'6.0,14')
    (custom_legacy / 'active.csv').write_bytes(private_csv)
    save(service, staged_package(tmp_path, 'current', slots=(2, 10)), generation)
    save_custom(service, staged_custom_show(tmp_path, 'current-custom'), generation)
    _skybrush_action(service, legacy, standard.review_installation(service, legacy))
    _station_action(service, custom_legacy, custom.review_installation(service, custom_legacy))
    _skybrush_action(service, legacy, standard.review_installation(service, legacy), 'rollback')
    _station_action(service, custom_legacy, custom.review_installation(service, custom_legacy), 'rollback')
    selected = snapshot(service)
    assert selected.manifest.assets['custom_show'].sha256 == hashlib.sha256(private_csv).hexdigest()
    with closing(ProjectCatalog(service.catalog.path)) as reopened:
        new_service = ProjectService(reopened, AssetStore(service.assets.root))
        restored = snapshot(new_service)
        assert restored.manifest == selected.manifest
        assert restored.selection_digest == selected.selection_digest


def test_uninitialized_installation_requires_review_not_shipped_files(services):
    service = services('uninitialized')
    selected_project(service)
    with pytest.raises(RevisionConflict, match='installation'):
        snapshot(service)


def test_missing_position_is_absent_not_hardware_id_fallback(installed):
    from src.project_data.station_mission_assets import snapshot_installed_shows
    result = snapshot_installed_shows(installed[0], hw_id=2, pos_id=7)
    assert set(result.manifest.assets) == {'custom_show'}


def test_corrupt_selected_csv_is_not_published(installed):
    service = installed[0]
    directory, _ = standard.installed_show(service, '/does-not-exist')
    path = directory / 'processed' / 'Drone 2.csv'
    path.chmod(0o600)
    path.write_bytes(b'bad CSV')
    path.chmod(0o400)
    with pytest.raises(ValueError):
        snapshot(service)


def test_installation_change_during_copy_invalidates_snapshot(installed, tmp_path, monkeypatch):
    service, generation, legacy, *_ = installed
    save(service, staged_package(tmp_path, 'replacement', slots=(2,)), generation, expected_revision=1)
    review = standard.review_installation(service, legacy)
    open_asset = service.assets.open
    changed = False
    def switching_open(*args, **kwargs):
        nonlocal changed
        result = open_asset(*args, **kwargs)
        if not changed:
            changed = True
            _skybrush_action(service, legacy, review)
        return result
    monkeypatch.setattr(service.assets, 'open', switching_open)
    with pytest.raises(RevisionConflict):
        snapshot(service)


def test_snapshot_rejects_another_catalog_and_transactional_bulk_copy(installed, services):
    service = installed[0]
    first = snapshot(service)
    other = services('other')
    with other.catalog._transaction(write=False), pytest.raises(RevisionConflict):
        first.require_current(other)
    with service.catalog._transaction(write=False), pytest.raises(RuntimeError, match='transaction'):
        snapshot(service)
    from src.project_data.service import ProjectService
    from src.project_data.assets import AssetStore
    alternate = ProjectService(service.catalog, AssetStore(service.assets.root.parent / 'other-assets'))
    with service.catalog._transaction(write=False), pytest.raises(RevisionConflict):
        first.require_current(alternate)


@pytest.mark.parametrize('change', ['missing', 'modified', 'replaced'])
def test_publish_guard_rejects_object_changed_after_snapshot(installed, change):
    service = installed[0]
    pinned = snapshot(service)
    checksum = pinned.manifest.assets['standard_show'].sha256
    path = service.assets.root / 'objects' / checksum[:2] / checksum
    if change == 'missing':
        path.unlink()
    elif change == 'modified':
        path.chmod(0o600)
        path.write_bytes(b'!' + path.read_bytes()[1:])
    else:
        original = path.read_bytes()
        path.unlink()
        path.write_bytes(original)
    with service.catalog._transaction(), pytest.raises((OSError, ValueError)):
        pinned.require_current(service)


def test_repeat_snapshots_reuse_verified_objects_without_writing_staging(installed, monkeypatch):
    service = installed[0]
    first = snapshot(service)
    def no_write(*_args, **_kwargs):
        raise OSError('no scratch disk space')
    monkeypatch.setattr(service.assets, 'put', no_write)
    assert snapshot(service).manifest == first.manifest


def test_rejected_import_never_publishes_changed_source_bytes(installed, monkeypatch):
    from contextlib import contextmanager
    import io
    from src.project_data import station_mission_assets as module
    service = installed[0]
    first = snapshot(service)
    for descriptor in first.manifest.assets.values():
        path = service.assets.root / 'objects' / descriptor.sha256[:2] / descriptor.sha256
        path.unlink()
    before = {path.name for path in (service.assets.root / 'objects').glob('*/*')}
    original = module.open_regular
    @contextmanager
    def changed(*args, **kwargs):
        with original(*args, **kwargs) as (stream, size):
            data = stream.read()
            yield io.BytesIO(b'!' + data[1:]), size
    monkeypatch.setattr(module, 'open_regular', changed)
    with pytest.raises(ValueError):
        snapshot(service)
    after = {path.name for path in (service.assets.root / 'objects').glob('*/*')}
    assert before == after
