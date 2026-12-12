"""Add mission source pins without rewriting historical receiver authority."""
from contextlib import closing
import sqlite3

import pytest

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog, SCHEMA_VERSION
from src.project_data.contracts import SchemaVersionError
from src.project_data.receiver_configuration import ReceiverConfigurationStore
from src.project_data.service import ProjectService
from tests.test_receiver_configuration import prepared, prepare


def downgrade_fixture(service):
    path = service.catalog.path
    service.catalog.close()
    with sqlite3.connect(path) as db:
        db.execute('DROP TABLE station_trajectory_sessions')
        db.execute('DROP TABLE station_trajectory')
        db.execute('DROP TABLE station_hover')
        db.execute('ALTER TABLE configuration_assignments DROP COLUMN mission_source_digest')
        db.execute('PRAGMA user_version=11')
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
