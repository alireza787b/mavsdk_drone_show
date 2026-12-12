"""Station-local Hover selection, capture and rollback, without an aircraft runtime."""
from contextlib import closing
import hashlib
import shutil

import pytest

from src.project_data import hover_installation as hover
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService


@pytest.fixture
def paths(tmp_path):
    result = ProjectPaths(tmp_path / 'station-data', 'real')
    result.initialize()
    return result


@pytest.fixture
def service(paths):
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        yield ProjectService(catalog, AssetStore(paths.assets))


def write_csv(path, height=2):
    path.write_bytes(b't,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode\r\n'
                     + f'0,0,0,{height},0,0,0,0,0,0,0,0\r\n'.encode())
    return path


def test_stock_private_import_reopen_and_rollback(service, paths, tmp_path):
    assert hover.selection(service.catalog).revision == 0
    stock = hover.seed_stock(service)
    assert stock.revision == 1
    assert stock.current['sha256'] == hover.STOCK_SHA256
    assert hover.seed_stock(service).revision == 1
    private = write_csv(tmp_path / 'private-hover.csv')
    original = private.read_bytes()
    review = hover.review_import(service, private)
    installed = hover.apply_import(service, private, review, actor='operator')
    assert private.read_bytes() == original
    assert installed.revision == 2 and installed.previous == stock.current
    assert installed.current == {'filename': private.name, 'sha256': hashlib.sha256(original).hexdigest(),
                                 'size_bytes': len(original)}
    retry = hover.apply_import(service, private, review, actor='operator')
    assert retry.token() == installed.token()
    resaved = hover.apply_import(service, private, hover.review_import(service, private), actor='operator')
    assert resaved.revision == 2
    private.unlink()
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        reopened = ProjectService(catalog, AssetStore(paths.assets, create=False))
        pinned = hover.selection(catalog)
        descriptor, version = hover.verified_descriptor(reopened, pinned)
        assert version[2] == len(original)
        assert descriptor.selector is None and descriptor.source_generation == 2
        with reopened.assets.open(descriptor.sha256) as source:
            assert source.read() == original
        with pytest.raises(RevisionConflict):
            hover.seed_stock(reopened)
        with pytest.raises(RevisionConflict):
            hover.rollback(reopened, stock.token(), actor='operator')
        rolled = hover.rollback(reopened, pinned.token(), actor='operator')
        assert rolled.revision == 3 and rolled.current == stock.current
        assert rolled.previous == installed.current


def test_review_changes_and_bad_file_leave_previous_selection(service, tmp_path):
    stock = hover.seed_stock(service)
    path = write_csv(tmp_path / 'hover.csv')
    review = hover.review_import(service, path)
    replacement = write_csv(tmp_path / 'replacement.csv')
    replacement.replace(path)  # Identical bytes, different underlying file.
    with pytest.raises(RevisionConflict):
        hover.apply_import(service, path, review, actor='operator')
    path.write_bytes(b'invalid CSV')
    with pytest.raises(ValueError):
        hover.review_import(service, path)
    path.unlink()
    path.symlink_to(write_csv(tmp_path / 'real.csv'))
    with pytest.raises((OSError, ValueError)):
        hover.review_import(service, path)
    assert hover.selection(service.catalog).token() == stock.token()


def test_source_replacement_after_staging_conflicts(service, tmp_path, monkeypatch):
    path = write_csv(tmp_path / 'hover.csv')
    review = hover.review_import(service, path)
    actual_put = service.assets.put

    def replace_after_put(*args, **kwargs):
        stored = actual_put(*args, **kwargs)
        write_csv(tmp_path / 'changed.csv', 3).replace(path)
        return stored

    monkeypatch.setattr(service.assets, 'put', replace_after_put)
    with pytest.raises(RevisionConflict):
        hover.apply_import(service, path, review, actor='operator')
    assert not hover.selection(service.catalog).revision


def test_missing_previous_object_preserves_current_selection(service, tmp_path):
    stock = hover.seed_stock(service)
    path = write_csv(tmp_path / 'other.csv')
    installed = hover.apply_import(service, path, hover.review_import(service, path), actor='owner')
    checksum = stock.current['sha256']
    (service.assets.root / 'objects' / checksum[:2] / checksum).unlink()
    with pytest.raises(FileNotFoundError):
        hover.rollback(service, installed.token(), actor='owner')
    assert hover.selection(service.catalog).token() == installed.token()


def test_no_bulk_reads_or_writes_inside_catalog_transaction(service, tmp_path, monkeypatch):
    def outside(function):
        def checked(*args, **kwargs):
            assert not service.catalog._db.in_transaction
            return function(*args, **kwargs)
        return checked
    for name in ('put', 'open'):
        monkeypatch.setattr(service.assets, name, outside(getattr(service.assets, name)))
    monkeypatch.setattr(hover, 'inspect_custom_show_artifact', outside(hover.inspect_custom_show_artifact))
    stock = hover.seed_stock(service)
    path = write_csv(tmp_path / 'custom.csv')
    selected = hover.apply_import(service, path, hover.review_import(service, path), actor='owner')
    hover.verified_descriptor(service, selected)
    assert hover.rollback(service, selected.token(), actor='owner').current == stock.current
    with service.catalog._transaction():
        with pytest.raises(RuntimeError, match='transaction'):
            hover.review_import(service, path)


def test_tampered_stock_leaves_fresh_selection_unset(service, tmp_path, monkeypatch):
    monkeypatch.setattr(hover, '_STOCK_PATH', write_csv(tmp_path / 'hover_test.csv'))
    with pytest.raises(ValueError, match='release'):
        hover.seed_stock(service)
    assert hover.selection(service.catalog).revision == 0


@pytest.mark.parametrize('bad_record', [
    '{"filename":"../private.csv","sha256":"%s","size_bytes":10}' % hover.STOCK_SHA256,
    '{"filename":"hover.csv","sha256":"%s","size_bytes":false}' % hover.STOCK_SHA256,
    '{"filename":"hover.csv","path":"/tmp/path","sha256":"%s","size_bytes":1}' % hover.STOCK_SHA256,
    '{"filename":"hover.csv","size_bytes":1,"sha256":"bad"}',
])
def test_corrupt_saved_selection_is_rejected(service, bad_record):
    with service.catalog._transaction():
        service.catalog._db.execute("UPDATE station_hover SET revision=1,current_package=?,actor='owner' WHERE id=1",
                                    (bad_record,))
    with pytest.raises(ValueError):
        hover.selection(service.catalog)


def test_object_replacement_before_commit_keeps_selection(service, tmp_path, monkeypatch):
    stock = hover.seed_stock(service)
    path = write_csv(tmp_path / 'alt.csv')
    review = hover.review_import(service, path)
    digest = review['source']['sha256']
    object_path = service.assets.root / 'objects' / digest[:2] / digest
    inspect = service.assets.stat

    def replace_before_inspection(key):
        if key == digest:
            assert service.catalog._db.in_transaction
            alternate = object_path.with_name('replacement')
            alternate.write_bytes(b'X' * path.stat().st_size)
            alternate.replace(object_path)
        return inspect(key)

    monkeypatch.setattr(service.assets, 'stat', replace_before_inspection)
    with pytest.raises(RevisionConflict):
        hover.apply_import(service, path, review, actor='owner')
    assert hover.selection(service.catalog).token() == stock.token()


def test_v12_catalog_upgrade_preserves_prior_station_data(paths):
    with closing(ProjectCatalog(paths.catalog)) as catalog, catalog._transaction():
        catalog._db.execute('ALTER TABLE configuration_assignments DROP COLUMN effective_configuration_digest')
        catalog._db.execute('DROP TABLE station_trajectory_sessions')
        catalog._db.execute('DROP TABLE station_trajectory')
        catalog._db.execute('DROP TABLE station_hover')
        catalog._db.execute('PRAGMA user_version=12')
        catalog._db.execute("INSERT INTO projects VALUES ('old-project','Old project','2026-12-12')")
    with closing(ProjectCatalog(paths.catalog, read_only=True, compatible_read_versions=(12,))) as old:
        assert old._db.execute('PRAGMA user_version').fetchone()[0] == 12
    with closing(ProjectCatalog(paths.catalog)) as upgraded:
        from src.project_data.catalog import SCHEMA_VERSION
        assert upgraded._db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert hover.selection(upgraded).revision == 0
        assert upgraded._db.execute('SELECT name FROM projects').fetchone()[0] == 'Old project'


def test_stopped_mode_tree_restore_keeps_both_objects(paths, tmp_path):
    legacy = write_csv(tmp_path / 'saved.csv')
    with closing(ProjectCatalog(paths.catalog)) as catalog:
        service = ProjectService(catalog, AssetStore(paths.assets))
        stock = hover.seed_stock(service)
        private = hover.apply_import(service, legacy, hover.review_import(service, legacy), actor='owner')
    legacy.unlink()
    replacement = ProjectPaths(tmp_path / 'replacement', 'real')
    shutil.copytree(paths.root, replacement.root)
    with closing(ProjectCatalog(replacement.catalog)) as catalog:
        restored = ProjectService(catalog, AssetStore(replacement.assets, create=False))
        current = hover.selection(catalog)
        assert current.token() != private.token()  # Publication reviews belong to one physical catalog.
        assert current.current == private.current and current.previous == stock.current
        assert hover.verified_descriptor(restored, current)[0].sha256 == private.current['sha256']
        rolled = hover.rollback(restored, current.token(), actor='owner')
        assert hover.verified_descriptor(restored, rolled)[0].sha256 == hover.STOCK_SHA256


def test_old_import_review_reconciles_current_bytes_after_rollback(service, tmp_path):
    a = write_csv(tmp_path / 'a.csv')
    b = write_csv(tmp_path / 'b.csv', 8)
    review = hover.review_import(service, a)
    hover.apply_import(service, a, review, actor='operator')
    installed_b = hover.apply_import(service, b, hover.review_import(service, b), actor='operator')
    with pytest.raises(RevisionConflict):
        hover.apply_import(service, a, review, actor='operator')
    rolled = hover.rollback(service, installed_b.token(), actor='operator')
    retry = hover.apply_import(service, a, review, actor='operator')
    assert retry.revision == 3 and retry.token() == rolled.token()
    a.write_bytes(b'changed source')
    with pytest.raises(ValueError):
        hover.apply_import(service, a, review, actor='operator')


@pytest.mark.parametrize('same_record', [True, False])
def test_competing_install_during_object_verification(service, tmp_path, monkeypatch, same_record):
    stock = hover.seed_stock(service)
    a = write_csv(tmp_path / 'a.csv')
    b = a if same_record else write_csv(tmp_path / 'b.csv', 4)
    review = hover.review_import(service, a)
    competing_review = hover.review_import(service, b)
    actual_open = service.assets.open
    changed = False

    def open_with_competing_install(digest, **kwargs):
        nonlocal changed
        result = actual_open(digest, **kwargs)
        if digest == review['source']['sha256'] and not changed:
            changed = True
            with closing(ProjectCatalog(service.catalog._identity.path)) as second_catalog:
                second = ProjectService(second_catalog, AssetStore(service.assets.root, create=False))
                hover.apply_import(second, b, competing_review, actor='other operator')
        return result

    monkeypatch.setattr(service.assets, 'open', open_with_competing_install)
    if same_record:
        reconciled = hover.apply_import(service, a, review, actor='original operator')
        assert reconciled.revision == stock.revision + 1
        assert reconciled.current == review['source']
    else:
        with pytest.raises(RevisionConflict):
            hover.apply_import(service, a, review, actor='original operator')
        assert hover.selection(service.catalog).current == competing_review['source']
    assert changed


def test_reconciled_retry_requires_intact_object_on_same_station(service, tmp_path):
    a = write_csv(tmp_path / 'a.csv')
    review = hover.review_import(service, a)
    installed = hover.apply_import(service, a, review, actor='owner')
    other_paths = ProjectPaths(tmp_path / 'other', 'sitl')
    other_paths.initialize()
    with closing(ProjectCatalog(other_paths.catalog)) as catalog:
        other = ProjectService(catalog, AssetStore(other_paths.assets))
        hover.apply_import(other, a, hover.review_import(other, a), actor='owner')
        with pytest.raises(RevisionConflict):
            hover.apply_import(other, a, review, actor='owner')
    checksum = installed.current['sha256']
    object_path = service.assets.root / 'objects' / checksum[:2] / checksum
    replacement = object_path.with_name('damaged')
    replacement.write_bytes(b'X' * a.stat().st_size)
    replacement.replace(object_path)
    with pytest.raises(ValueError, match='digest'):
        hover.apply_import(service, a, review, actor='owner')
    assert hover.selection(service.catalog).revision == installed.revision
