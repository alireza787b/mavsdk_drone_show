from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Barrier, Event

import pytest

from src.project_data.active_station import ActiveStationStore
from src.project_data.contracts import MAX_PAYLOAD_BYTES, canonical_bytes
from src.project_data.paths import ProjectPaths
from tools.mds_station_data import export_station, main, prepare_station


@pytest.fixture
def station(tmp_path):
    source = tmp_path / "old"
    source.mkdir()
    paths = ProjectPaths(tmp_path / "external", "sitl")
    fleet = [
        {"hw_id": "2", "pos_id": "2", "ip": "unit-two", "mavlink_port": "14551",
         "extensions": {"notes": [False, None, 1, "1"]}, "custom": 4.0},
        {"hw_id": 1, "pos_id": 1, "ip": "unit-one", "mavlink_port": 14550, "marker_color": "#aBc"},
    ]
    swarm = [{"hw_id": "2", "follow": 1, "private": [{"id": 1.0}]}, {"hw_id": 1}]
    (source / "config_sitl.json").write_text(json.dumps(fleet))
    (source / "swarm_sitl.json").write_text(json.dumps({"version": 1, "assignments": swarm}))
    return source, paths, fleet, swarm


def test_running_reader_rejects_an_invalid_row_set(station):
    source, paths, *_ = station
    prepare_station(source, paths)
    store = ActiveStationStore(paths.active_station, paths.mode)
    with sqlite3.connect(paths.active_station) as db:
        db.execute("UPDATE configuration SET payload='{}' WHERE domain='fleet'")
    with pytest.raises(ValueError, match="array"):
        store.read("fleet")


def test_native_roundtrip_both_modes_and_no_overwrite(station, tmp_path):
    source, paths, fleet, swarm = station
    originals = {path: path.read_bytes() for path in source.iterdir()}
    assert main(["prepare", "--mode", "sitl", "--station-root", str(source), "--data-root", str(paths.root)]) == 0
    with pytest.raises(FileExistsError):
        prepare_station(source, paths)
    store = ActiveStationStore(paths.active_station, paths.mode)
    assert canonical_bytes(list(store.read_pair())) == canonical_bytes([fleet, swarm])
    with pytest.raises(ValueError, match="mode"):
        ActiveStationStore(paths.active_station, "real")
    real_paths = ProjectPaths(paths.root, "real")
    for name in ("config", "swarm"):
        (source / (name + ".json")).write_text("[]")
    prepare_station(source, real_paths)
    assert ActiveStationStore(real_paths.active_station, "real").read_pair() == ([], [])
    target = tmp_path / "rollback"
    before = paths.active_station.read_bytes()
    assert main(["export", "--mode", "sitl", "--data-root", str(paths.root), "--output", str(target)]) == 0
    for domain, key, rows in (("config", "drones", fleet), ("swarm", "assignments", swarm)):
        assert canonical_bytes(json.loads((target / (domain + "_sitl.json")).read_bytes())) == canonical_bytes(
            {"version": 1, key: rows})
    assert paths.active_station.read_bytes() == before
    with pytest.raises(FileExistsError):
        export_station(paths, target)
    assert originals == {path: path.read_bytes() for path in originals}


@pytest.mark.parametrize(("name", "replacement"), [
    ("config_sitl.json", '{"version":2,"drones":[]}'),
    ("config_sitl.json", '{"version":1,"drones":[],"extra":5}'),
    ("config_sitl.json", '[{"hw_id":1,"hw_id":2}]'),
    ("config_sitl.json", '[false]'),
    ("config_sitl.json", '[{"hw_id":true,"pos_id":1,"ip":"host","mavlink_port":1}]'),
    ("config_sitl.json", '[{"hw_id":1,"pos_id":1,"ip":"host","mavlink_port":1,"v":NaN}]'),
    ("swarm_sitl.json", '[{"hw_id":1,"site_data":9007199254740993.0}]'),
    ("swarm_sitl.json", '[{"hw_id":1,"site_data":1e-1000}]'),
    ("swarm_sitl.json", '[{"hw_id":1,"follow":1}]'),
    ("swarm_sitl.json", '[{"hw_id":3}]'),
    ("swarm_sitl.csv", 'hw_id,hw_id\n1,2\n'),
    ("swarm_sitl.csv", 'hw_id,padded_header \n1,true\n'),
    ("swarm_sitl.csv", 'hw_id,follow\n1,0\n'),
    ("swarm_sitl.csv", 'hw_id,offset_n,offset_x\n1,1,2\n'),
])
def test_invalid_ambiguous_and_unrepresentable_sources(station, name, replacement):
    source, paths, _, _ = station
    (source / name).write_text(replacement)
    with pytest.raises(ValueError):
        prepare_station(source, paths)
    assert not paths.root.exists()


def test_csv_preserves_custom_columns_and_rejects_type_conflict(station):
    source, paths, _, _ = station
    for file in source.iterdir():
        file.unlink()
    (source / "config_sitl.csv").write_text("hw_id,pos_id,ip,mavlink_port,custom,callsign\n1,1,station,1000, 007 , team \n")
    (source / "swarm_sitl.csv").write_text("hw_id,body_coord,offset_n,flag\n1,1,1.25,false\n")
    fleet = [{"hw_id": 1, "pos_id": 1, "ip": "station", "mavlink_port": 1000, "custom": 7, "callsign": " team "}]
    (source / "config_sitl.json").write_text(json.dumps(fleet))
    with pytest.raises(ValueError, match="Ambiguous"):
        prepare_station(source, paths)
    fleet[0]["custom"] = " 007 "
    (source / "config_sitl.json").write_text(json.dumps(fleet))
    store = ActiveStationStore(prepare_station(source, paths), paths.mode)
    assert store.read_pair() == (fleet, [{"hw_id": 1, "frame": "body", "offset_x": 1.25, "flag": "false"}])


@pytest.mark.parametrize("domain", ["config", "swarm"])
def test_empty_csv_with_custom_header_refuses_publication(station, domain):
    source, paths, _, _ = station
    for name in ("config", "swarm"):
        (source / (name + "_sitl.json")).write_text("[]")
    header = "hw_id,pos_id,ip,mavlink_port" if domain == "config" else "hw_id,follow"
    csv_path = source / (domain + "_sitl.csv")
    csv_path.write_text(header + ",site_field\n")
    with pytest.raises(ValueError, match="custom column"):
        prepare_station(source, paths)
    assert not paths.root.exists()
    assert csv_path.read_text() == header + ",site_field\n"
    csv_path.write_text(header + "\n")
    assert prepare_station(source, paths).exists()


def test_maximum_native_rows_export_and_reprepare(station, tmp_path):
    source, paths, fleet, swarm = station
    for name, rows in (("config", fleet), ("swarm", swarm)):
        rows[0]["site_data"] = ""
        rows[0]["site_data"] = "A" * (MAX_PAYLOAD_BYTES - len(canonical_bytes(rows)))
        (source / (name + "_sitl.json")).write_bytes(canonical_bytes(rows))
    prepare_station(source, paths)
    rollback = export_station(paths, tmp_path / "rollback")
    assert all(MAX_PAYLOAD_BYTES < file.stat().st_size <= MAX_PAYLOAD_BYTES + 64 for file in rollback.iterdir())
    restored = ProjectPaths(tmp_path / "restored", paths.mode)
    store = ActiveStationStore(prepare_station(rollback, restored), paths.mode)
    for old, new in zip((fleet, swarm), store.read_pair()):
        assert canonical_bytes(old) == canonical_bytes(new)


def test_missing_symlink_sidecar_and_foreign_store_refused(station, tmp_path):
    source, paths, _, _ = station
    with pytest.raises(FileNotFoundError):
        ActiveStationStore(paths.active_station, paths.mode)
    assert not paths.root.exists()
    fleet = source / "config_sitl.json"
    backup = source / "backup"
    fleet.rename(backup)
    fleet.symlink_to(backup)
    with pytest.raises(OSError):
        prepare_station(source, paths)
    fleet.unlink()
    with pytest.raises(ValueError, match="Missing"):
        prepare_station(source, paths)
    backup.rename(fleet)
    paths.active_station.parent.mkdir(parents=True)
    sidecar = Path(str(paths.active_station) + "-journal")
    sidecar.touch()
    with pytest.raises(FileExistsError):
        prepare_station(source, paths)
    sidecar.unlink()
    with closing(sqlite3.connect(paths.active_station)) as db:
        db.execute("CREATE TABLE unrelated (value)")
    before = paths.active_station.read_bytes()
    with pytest.raises(ValueError, match="schema"):
        ActiveStationStore(paths.active_station, paths.mode)
    assert paths.active_station.read_bytes() == before


def test_database_identity_checked_during_transactions(station):
    source, paths, _, _ = station
    path = prepare_station(source, paths)
    store = ActiveStationStore(path, paths.mode)
    replacement = path.with_suffix(".new")
    replacement.write_bytes(path.read_bytes())
    with pytest.raises(ValueError, match="identity"):
        with store.transaction():
            store.write("fleet", [])
            os.replace(replacement, path)
    with pytest.raises(ValueError, match="identity"):
        store.read_pair()


def test_nested_rollback_replay_and_export_guard(station, tmp_path):
    source, paths, fleet, swarm = station
    path = prepare_station(source, paths)
    store = ActiveStationStore(path, paths.mode)
    receipt = {"binding": {"new": "2", "old": "1"}}
    with pytest.raises(RuntimeError):
        with store.transaction():
            store.write("fleet", [])
            store.record_receipt("op", receipt)
            raise RuntimeError
    assert store.read_pair() == (fleet, swarm)
    assert store.read_receipt("op") is None
    with store.transaction() as tx:
        tx.write("fleet", [])
        with pytest.raises(ValueError):
            with tx.transaction():
                store.write("swarm", [])
                store.record_receipt("op", {"old": True})
                raise ValueError
        assert store.read_pair() == ([], swarm)
        assert store.read_receipt("op") is None
        store.record_receipt("op", receipt)
    restarted = ActiveStationStore(path, paths.mode)
    assert restarted.pending_receipts() == {"op": receipt}
    with pytest.raises(ValueError, match="pending"):
        export_station(paths, tmp_path / "rollback")
    assert not (tmp_path / "rollback").exists()
    restarted.finish_receipt("op")
    restarted.record_receipt("op", receipt)
    assert restarted.read_receipt("op") == receipt
    assert restarted.pending_receipts() == {}
    with pytest.raises(ValueError, match="different"):
        restarted.record_receipt("op", {"binding": "conflict"})
    assert export_station(paths, tmp_path / "rollback").is_dir()


def test_serialized_writers_and_consistent_read_pair(station):
    source, paths, _, _ = station
    store = ActiveStationStore(prepare_station(source, paths), paths.mode)
    other = ActiveStationStore(paths.active_station, paths.mode)
    entrants = Barrier(4)

    def increment(i):
        entrants.wait(timeout=5)
        participant = other if i % 2 else store
        for _ in range(12):
            with participant.transaction():
                rows = participant.read("fleet")
                rows[0]["counter"] = rows[0].get("counter", 0) + 1
                participant.write("fleet", rows)
                participant.write("swarm", [{"counter": rows[0]["counter"]}])

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(increment, range(4)))
    assert store.read("fleet")[0]["counter"] == 48
    staged, finish = Event(), Event()

    def writer():
        with other.transaction():
            other.write("fleet", [])
            staged.set()
            assert finish.wait(5)
            other.write("swarm", [])
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(writer)
        assert staged.wait(5)
        try:
            with store.snapshot():
                assert store.read("fleet")[0]["counter"] == 48
                finish.set()
                assert store.read("swarm") == [{"counter": 48}]
        finally:
            finish.set()
        result.result()
    assert store.read_pair() == ([], [])


@pytest.mark.parametrize("commit", [False, True])
def test_process_exit_preserves_configuration_and_receipt_as_one_transaction(station, commit):
    source, paths, fleet, swarm = station
    path = prepare_station(source, paths)
    script = """
import os
from pathlib import Path
import sys
from src.project_data.active_station import ActiveStationStore
store = ActiveStationStore(Path(sys.argv[1]), 'sitl')
with store.transaction():
    store.write('fleet', [])
    store.write('swarm', [])
    store.record_receipt('exited', {'state': 'replace'})
    if sys.argv[2] == 'False':
        os._exit(72)
os._exit(73)
"""
    process = subprocess.run([sys.executable, "-c", script, str(path), str(commit)],
                             cwd=Path(__file__).resolve().parents[1], timeout=15, check=False)
    assert process.returncode == (73 if commit else 72)
    recovered = ActiveStationStore(path, paths.mode)
    assert recovered.read_pair() == (([], []) if commit else (fleet, swarm))
    assert recovered.pending_receipts() == ({"exited": {"state": "replace"}} if commit else {})


def test_concurrent_exports_and_prepares_publish_once(station, tmp_path):
    source, paths, _, _ = station
    for operation, args in ((prepare_station, (source, paths)), (export_station, (paths, tmp_path / "out"))):
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(operation, *args) for _ in range(2)]
        assert sum(isinstance(f.exception(), FileExistsError) for f in futures) == 1
        assert sum(f.exception() is None for f in futures) == 1
