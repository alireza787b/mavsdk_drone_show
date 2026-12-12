"""Node cache inode ownership; disposable storage and synthetic recovery only."""
import sqlite3
import subprocess
import sys

import pytest

from src.project_data.contracts import SchemaVersionError
from src.project_data.node_cache import NodeConfigCache

from tests.test_project_node_cache import paths, open_cache, _projection, _select, SCOPE


def test_installed_cache_recovers_hot_journal_without_replacing_committed_data(paths, open_cache):
    cache = open_cache()
    expected = _projection()
    _select(cache, expected)
    path = cache.path
    cache.close()
    subprocess.run([sys.executable, "-c", "import sqlite3,os,sys; "
        "db=sqlite3.connect(sys.argv[1]); db.execute('PRAGMA cache_size=1'); db.execute('BEGIN IMMEDIATE'); "
        "db.execute(\"UPDATE cache_context SET boot_id='interrupted'\"); "
        "db.execute('CREATE TABLE interrupted (data BLOB)'); "
        "db.execute('INSERT INTO interrupted VALUES (?)',(bytes(2000000),)); os._exit(0)", str(path)], check=True)
    assert path.with_name(path.name + "-journal").read_bytes()[:8] != bytes(8)
    reopened = NodeConfigCache.open_installed(paths, device_uuid=SCOPE["device_uuid"], hw_id=1,
        runtime_mode="sitl", boot_id="recovered-process")
    try:
        assert reopened.load_selected() == expected
        assert reopened.status()["consumers"] == {}
    finally:
        reopened.close()


def _replace(path):
    replacement = path.with_name("replacement.sqlite3")
    replacement.write_bytes(path.read_bytes())
    retired = path.with_name("retired.sqlite3")
    path.rename(retired)
    replacement.rename(path)
    return retired


@pytest.mark.parametrize("operation", ["stage", "select", "selected", "staged", "readback", "status", "receipts"])
def test_live_cache_rejects_same_content_replacement_for_all_data_operations(open_cache, operation):
    cache = open_cache()
    projection = _projection()
    _select(cache, projection)
    retired = _replace(cache.path)
    before = cache.path.read_bytes(), retired.read_bytes()
    operations = {
        "stage": lambda: cache.stage(_projection(2)),
        "select": lambda: cache.select(1, projection.digest, expected_selected_revision=1),
        "selected": cache.load_selected,
        "staged": lambda: cache.get_staged(1),
        "readback": lambda: cache.record_readback(1, projection.digest, boot_id="boot-a",
                                                  consumer="coordinator", phase="applied"),
        "status": cache.status,
        "receipts": cache.receipts,
    }
    with pytest.raises(ValueError, match="identity changed"):
        operations[operation]()
    assert (cache.path.read_bytes(), retired.read_bytes()) == before


def test_cache_constructor_pins_before_sqlite_open_and_closes_on_replacement(paths, monkeypatch):
    first = NodeConfigCache(paths, **SCOPE, boot_id="provisioning")
    path = first.path
    first.close()
    connect = sqlite3.connect
    connections = []

    def replaced_open(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connections.append(connection)
        _replace(path)
        return connection

    monkeypatch.setattr(sqlite3, "connect", replaced_open)
    with pytest.raises(ValueError, match="identity changed"):
        NodeConfigCache(paths, **SCOPE, boot_id="native", create=False)
    assert len(connections) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_node_transaction_checks_inode_before_commit_and_rolls_back(open_cache):
    cache = open_cache()
    replacement = cache.path.with_name("replacement.sqlite3")
    replacement.write_bytes(cache.path.read_bytes())
    retired = cache.path.with_name("retired.sqlite3")
    with pytest.raises(ValueError, match="identity changed"):
        with cache._transaction():
            cache._db.execute("INSERT INTO staged_plans VALUES (99, ?, NULL, 'fixture')", ("a" * 64,))
            cache.path.rename(retired)
            replacement.rename(cache.path)
    assert not cache._db.in_transaction
    assert cache._db.execute("SELECT 1 FROM staged_plans WHERE revision=99").fetchone() is None
    with sqlite3.connect(cache.path) as connection:
        assert connection.execute("SELECT 1 FROM staged_plans WHERE revision=99").fetchone() is None


def test_read_does_not_return_selected_bytes_after_inode_changes_during_load(open_cache, monkeypatch):
    cache = open_cache()
    _select(cache, _projection())
    load = cache._projection

    def replaced_load(revision):
        result = load(revision)
        _replace(cache.path)
        return result

    monkeypatch.setattr(cache, "_projection", replaced_load)
    with pytest.raises(ValueError, match="identity changed"):
        cache.load_selected()


def test_existing_only_cache_never_creates_missing_or_uninitialized_storage(paths):
    with pytest.raises(FileNotFoundError):
        NodeConfigCache(paths, **SCOPE, boot_id="native", create=False)
    assert not paths.root.exists()
    path = paths.mode_root / "node" / "config-cache.sqlite3"
    path.parent.mkdir(parents=True)
    path.touch()
    with pytest.raises(SchemaVersionError):
        NodeConfigCache(paths, **SCOPE, boot_id="native", create=False)
    assert path.read_bytes() == b"" and not paths.assets.exists()


def test_existing_only_cache_reopens_provisioned_data_and_preserves_boot_fencing(open_cache, paths):
    from src.project_data.node_cache import BootMismatch

    original = open_cache()
    _select(original, _projection())
    current = NodeConfigCache(paths, **SCOPE, boot_id="native", create=False)
    try:
        assert current.load_selected().revision == 1
        assert current.status()["boot_generation"] == 2
        with pytest.raises(BootMismatch):
            original.status()
    finally:
        current.close()


def test_unavailable_assets_during_open_preserve_running_owner(open_cache, paths):
    first = open_cache()
    projection = _projection()
    _select(first, projection)
    before = first.status()
    retired = paths.assets.with_name("retired-assets")
    paths.assets.rename(retired)
    with pytest.raises(FileNotFoundError):
        NodeConfigCache(paths, **SCOPE, boot_id="new-process", create=False)
    retired.rename(paths.assets)
    assert first.status() == before


def test_failed_second_open_preserves_sqlite_writer_lock(open_cache, paths, monkeypatch):
    import subprocess
    import sys

    owner = open_cache()
    with owner._transaction():
        def fail_connect(*args, **kwargs):
            raise sqlite3.OperationalError("injected open failure")

        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, "connect", fail_connect)
            with pytest.raises(sqlite3.OperationalError, match="injected"):
                NodeConfigCache(paths, **SCOPE, boot_id="peer", create=False)
        probe = subprocess.run([sys.executable, "-c", """
import sqlite3, sys
with sqlite3.connect(sys.argv[1], timeout=0) as db:
    try:
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise
    else:
        sys.exit("second process acquired the existing writer's lock")
""", str(owner.path)], capture_output=True, text=True)
        assert probe.returncode == 0, probe.stderr
