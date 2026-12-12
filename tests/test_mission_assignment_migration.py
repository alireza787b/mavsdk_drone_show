"""Add mission source pins without rewriting historical receiver authority."""
from contextlib import closing
import sqlite3

import pytest

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog, SCHEMA_VERSION
from src.project_data.contracts import SchemaVersionError, canonical_bytes
from src.project_data.receiver_configuration import ReceiverConfigurationStore
from src.project_data.service import ProjectService
from tests.test_receiver_configuration import prepared, prepare


def downgrade_fixture(service, version=11):
    path = service.catalog.path
    service.catalog.close()
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE configuration_assignments DROP COLUMN effective_configuration_digest')
        if version == 11:
            db.execute('DROP TABLE station_trajectory_sessions')
            db.execute('DROP TABLE station_trajectory')
            db.execute('DROP TABLE station_hover')
            db.execute('ALTER TABLE configuration_assignments DROP COLUMN mission_source_digest')
        db.execute(f'PRAGMA user_version={version}')
    return path


def test_v11_upgrade_keeps_legacy_intent_exact_and_immutable(prepared):
    original = prepare(prepared)
    service, _, target = prepared
    path = downgrade_fixture(service)
    with pytest.raises(SchemaVersionError):
        ProjectCatalog(path, read_only=True)
    with closing(ProjectCatalog(path)) as catalog:
        reopened = ProjectService(catalog, AssetStore(service.assets.root))
        assert catalog._db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        assert ReceiverConfigurationStore(reopened).current(target) == original
        assert catalog._db.execute('SELECT mission_source_digest FROM configuration_assignments').fetchone()[0] is None
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            catalog._db.execute("UPDATE configuration_assignments SET mission_source_digest=?", ('a' * 64,))


def test_failed_alter_rolls_back_schema_and_keeps_old_intent(prepared, monkeypatch):
    original = prepare(prepared)
    service, _, target = prepared
    path = downgrade_fixture(service)
    connect = sqlite3.connect
    def blocked(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_ALTER_TABLE else sqlite3.SQLITE_OK)
        return db
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, 'connect', blocked)
        with pytest.raises(sqlite3.DatabaseError):
            ProjectCatalog(path)
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 11
        assert 'mission_source_digest' not in {row[1] for row in db.execute('PRAGMA table_info(configuration_assignments)')}
    with closing(ProjectCatalog(path)) as catalog:
        assert ReceiverConfigurationStore(ProjectService(catalog, service.assets)).current(target) == original


def test_claimed_v12_without_column_is_rejected_before_migration(prepared):
    path = downgrade_fixture(prepared[0])
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA user_version=12')
    with pytest.raises(SchemaVersionError, match='mission source schema'):
        ProjectCatalog(path)


def test_v14_upgrade_preserves_legacy_wire_bytes_and_rolls_back_failed_pin_migration(prepared, monkeypatch):
    original = canonical_bytes(prepare(prepared))
    service, _, target = prepared
    before = ReceiverConfigurationStore(service).deployments.history()
    path = downgrade_fixture(service, version=14)
    connect = sqlite3.connect

    def blocked(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_authorizer(lambda action, name, value, *_: sqlite3.SQLITE_DENY
                          if action == sqlite3.SQLITE_PRAGMA and name == 'user_version' and value == '15'
                          else sqlite3.SQLITE_OK)
        return db

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, 'connect', blocked)
        with pytest.raises(sqlite3.DatabaseError):
            ProjectCatalog(path)
    with closing(connect(path)) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 14
        columns = {row[1] for row in db.execute('PRAGMA table_info(configuration_assignments)')}
        assert 'effective_configuration_digest' not in columns
        db.execute('PRAGMA user_version=15')
        with pytest.raises(SchemaVersionError, match='Effective configuration assignment'):
            ProjectCatalog(path)
        db.execute('PRAGMA user_version=14')
    with closing(ProjectCatalog(path)) as catalog:
        reopened = ReceiverConfigurationStore(ProjectService(catalog, service.assets))
        assert catalog._db.execute('PRAGMA user_version').fetchone()[0] == 15
        assert reopened.deployments.history() == before
        assert canonical_bytes(reopened.current(target)) == original
        assert catalog._db.execute('SELECT effective_configuration_digest FROM configuration_assignments').fetchone()[0] is None
        with pytest.raises(sqlite3.IntegrityError, match='immutable'):
            catalog._db.execute('UPDATE configuration_assignments SET effective_configuration_digest=?', ('a' * 64,))
