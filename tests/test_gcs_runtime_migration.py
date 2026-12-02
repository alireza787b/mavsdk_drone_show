"""Fresh and stopped-upgrade cutover of installation-owned GCS state."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from src.project_data.active_station import ActiveStationStore
from src.project_data.paths import ProjectPaths
from src.project_data.runtime_paths import ACTION_DB, ACTION_WAL, EVENTS, REGISTRY, resolve_gcs_runtime_dir
from tools import mds_station_data as station


def _registry(path):
    path.mkdir()
    (path / REGISTRY).write_text(json.dumps({"version": 1, "updated_at": 1, "candidates": [
        {"candidate_id": "archived-example", "first_seen": 1, "last_seen": 1,
         "registration_state": "pending_operator_review"},
    ]}))
    (path / EVENTS).write_bytes(b'{"candidate_id":"archived-example","event_type":"candidate.announced"}\n')


def _seed_wal(path):
    db = path / ACTION_DB
    # No parent connection may checkpoint the WAL during the offline copy.
    script = """import os, sqlite3, sys
sys.path.insert(0, sys.argv[2])
from agent_runtime.action_runs import ActionRunStore
store = ActionRunStore(sys.argv[1])
run, _ = store.create_or_get(actor="reviewer", session_id="offline", draft_id="retained",
                             plan_hash="opaque", plan={"steps": []}, total_steps=1)
conn = sqlite3.connect(sys.argv[1])
conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
conn.execute("PRAGMA wal_autocheckpoint=0")
conn.execute("UPDATE action_runs SET summary=? WHERE run_id=?", ("retained in WAL", run.run_id))
conn.commit()
print(run.run_id, flush=True)
os._exit(0)
"""
    child = subprocess.run([sys.executable, "-c", script, str(db), str(station.CODE_ROOT / "gcs-server")],
                           capture_output=True, text=True, check=True, cwd=station.CODE_ROOT)
    assert (path / ACTION_WAL).stat().st_size > 32
    return child.stdout.strip()


def _hashes(path):
    return {file.relative_to(path): hashlib.sha256(file.read_bytes()).hexdigest()
            for file in path.rglob("*") if file.is_file()}


def test_fresh_shared_runtime_cli_replay_and_path_guards(tmp_path, capsys):
    root, missing = tmp_path / "external", tmp_path / "missing"
    args = ["prepare-runtime", "--data-root", str(root), "--check-legacy-runtime", str(missing)]
    assert station.main(args) == 0
    target = root / "runtime"
    assert capsys.readouterr().out == f"{target}\n"
    assert json.loads((target / REGISTRY).read_bytes())["candidates"] == []
    assert (target / EVENTS).read_bytes() == b""
    before = _hashes(target)
    assert station.prepare_runtime(root) == target and _hashes(target) == before
    for mode in ("real", "sitl"):
        assert resolve_gcs_runtime_dir(code_root=station.CODE_ROOT,
                                      environ={"MDS_MODE": mode, "MDS_GCS_RUNTIME_DIR": str(target)}) == target
    assert resolve_gcs_runtime_dir(code_root=station.CODE_ROOT, environ={}) == station.CODE_ROOT / "runtime_data"
    with pytest.raises(ValueError):
        station.prepare_runtime(root, legacy_runtime=missing)
    with pytest.raises(ValueError):
        station.prepare_runtime(station.CODE_ROOT)
    link = tmp_path / "symlink"
    link.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError):
        resolve_gcs_runtime_dir(code_root=station.CODE_ROOT, environ={"MDS_GCS_RUNTIME_DIR": str(link)})
    (target / EVENTS).unlink()
    with pytest.raises(ValueError, match="event journal is missing"):
        resolve_gcs_runtime_dir(code_root=station.CODE_ROOT, environ={"MDS_GCS_RUNTIME_DIR": str(target)})
    target.chmod(0o777)
    with pytest.raises(ValueError):
        resolve_gcs_runtime_dir(code_root=station.CODE_ROOT, environ={"MDS_GCS_RUNTIME_DIR": str(target)})


def test_stopped_registry_and_wal_survive_atomic_cutover(tmp_path):
    legacy, root = tmp_path / "legacy", tmp_path / "external"
    _registry(legacy)
    run_id = _seed_wal(legacy)
    (legacy / "unrelated.json").write_text("legacy-owner")
    before = _hashes(legacy)
    with pytest.raises(ValueError, match="Stop the GCS"):
        station.prepare_runtime(root, check_legacy_runtime=legacy)
    assert not (root / "runtime").exists()
    target = station.prepare_runtime(root, legacy_runtime=legacy)
    assert station.prepare_runtime(root, check_legacy_runtime=legacy) == target
    assert station.prepare_runtime(root, legacy_runtime=legacy) == target
    for rel in (ACTION_DB, ACTION_WAL, REGISTRY, EVENTS):
        assert (target / rel).read_bytes() == (legacy / rel).read_bytes()
    assert not (target / "unrelated.json").exists()
    with closing(sqlite3.connect(target / ACTION_DB)) as conn:
        assert conn.execute("SELECT summary FROM action_runs WHERE run_id=?", (run_id,)).fetchone() == ("retained in WAL",)
    (target / EVENTS).write_bytes((target / EVENTS).read_bytes() + b'{"event_type":"next"}\n')
    with pytest.raises(ValueError, match="destination runtime has changed"):
        station.prepare_runtime(root, legacy_runtime=legacy)
    assert (target / EVENTS).read_bytes().endswith(b'{"event_type":"next"}\n')
    assert station.prepare_runtime(root) == target
    assert _hashes(legacy) == before
    for rel in (ACTION_WAL, Path(f"{ACTION_DB}-shm"), ACTION_DB):
        (target / rel).unlink(missing_ok=True)
    with pytest.raises(ValueError, match="action database is missing"):
        resolve_gcs_runtime_dir(code_root=station.CODE_ROOT, environ={"MDS_GCS_RUNTIME_DIR": str(target)})


@pytest.mark.parametrize("case", ["missing-registry", "orphan-wal", "invalid-db", "bad-wal", "unsafe", "bad-registry"])
def test_failed_migration_leaves_unpublished_runtime_and_original_files(tmp_path, case):
    legacy, root = tmp_path / "legacy", tmp_path / "external"
    _registry(legacy)
    if case == "missing-registry":
        (legacy / REGISTRY).unlink()
    elif case == "orphan-wal":
        (legacy / ACTION_WAL.parent).mkdir()
        (legacy / ACTION_WAL).touch()
    elif case == "unsafe":
        original = legacy / "original"
        (legacy / REGISTRY).rename(original)
        (legacy / REGISTRY).symlink_to(original)
    elif case == "invalid-db":
        (legacy / ACTION_DB.parent).mkdir()
        (legacy / ACTION_DB).write_bytes(b"damaged")
    elif case == "bad-wal":
        _seed_wal(legacy)
        (legacy / ACTION_WAL).write_bytes(b"damaged")
    else:
        (legacy / REGISTRY).write_text('{"candidates":[{},{}]}')
    before = _hashes(legacy)
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        station.prepare_runtime(root, legacy_runtime=legacy)
    assert _hashes(legacy) == before and not (root / "runtime").exists()


def test_stopped_prepare_refuses_to_mask_prior_station_enrollment(tmp_path):
    root = tmp_path / "external"
    paths = ProjectPaths(root, "sitl")
    station.initialize_station(paths)
    ActiveStationStore(paths.active_station, "sitl").record_receipt("old-enrollment", {"identity": "retained"})
    with pytest.raises(ValueError, match="decision history"):
        station.prepare_runtime(root)
    assert not (root / "runtime").exists()
