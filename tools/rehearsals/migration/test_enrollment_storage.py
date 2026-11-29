"""Rehearse moving an offline station's runtime directory with native registry restarts."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


REPO = Path(__file__).resolve().parents[3]
PROBE = Path(__file__).with_name("enrollment_storage_probe.py").resolve()
STATE = "fleet_candidates.json"
EVENTS = "fleet_candidate_events.jsonl"
OTHER_STATE = "other-owner/retained-state.bin"
ENROLLED = "real:rehearsal-node-18"
NEW_NODE = "real:rehearsal-node-19"


def _stage_software(source, destination):
    for name in ("functions", "gcs-server", "mds_logging", "src"):
        shutil.copytree(source / name, destination / name, ignore=shutil.ignore_patterns("__pycache__"))
    return destination


def _start_registry(bwrap, software, backing, action):
    child = subprocess.run(
        [bwrap, "--unshare-user", "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev",
         "--bind", str(backing), str(software / "runtime_data"), "--",
         sys.executable, "-I", "-B", str(PROBE), str(software), str(backing), action],
        capture_output=True, text=True, timeout=30,
    )
    assert child.returncode == 0, child.stderr
    return json.loads(child.stdout)


def _files(directory):
    return {path.relative_to(directory).as_posix(): path.read_bytes()
            for path in directory.rglob("*") if path.is_file()}


def _event_keys(event_bytes):
    return [(entry["event_type"], entry["candidate_id"])
            for entry in map(json.loads, event_bytes.splitlines())]


def _verify_enrolled(candidate):
    assert candidate["node_uuid"] == "rehearsal-node-18"
    assert candidate["hw_id"] == "18"
    assert candidate["runtime_mode"] == "real"
    assert candidate["registration_state"] == "accepted"
    assert candidate["resolution"] == "accepted_as_new"
    assert candidate["replacement_target_pos_id"] == "18"
    assert candidate["primary_control_ip"] == "203.0.113.18"
    assert candidate["ip_addresses"] == ["192.0.2.18", "198.51.100.18"]


def test_enrollment_storage_upgrade_and_rollback(tmp_path):
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        pytest.skip("Bubblewrap is required for the isolated runtime_data bind rehearsal")

    # Some CI kernels include bwrap but disable unprivileged user namespaces.
    capability = subprocess.run(
        [bwrap, "--unshare-user", "--unshare-net", "--ro-bind", "/", "/", "--", "/bin/true"],
        capture_output=True, text=True, timeout=10,
    )
    if capability.returncode and any(reason in capability.stderr.lower() for reason in (
        "no permissions to create", "operation not permitted", "permission denied",
    )):
        pytest.skip(f"Host disallows the isolated bind rehearsal: {capability.stderr.strip()}")
    assert capability.returncode == 0, capability.stderr

    previous_source = Path(os.environ.get("MDS_REHEARSAL_PREVIOUS_SOFTWARE", REPO)).resolve()
    previous_app = _stage_software(previous_source, tmp_path / "software-before")
    upgraded_app = _stage_software(REPO, tmp_path / "software-after")
    legacy = previous_app / "runtime_data"
    (legacy / OTHER_STATE).parent.mkdir(parents=True)
    (legacy / OTHER_STATE).write_bytes(b"other station owner\x00\n")

    # Let the previous release create the enrollment files at its legacy path.
    initial = _start_registry(bwrap, previous_app, legacy, "seed")
    _verify_enrolled(initial[ENROLLED])
    before = _files(legacy)
    assert set(before) == {STATE, EVENTS, OTHER_STATE}
    original_events = [("candidate.announced", ENROLLED), ("candidate.announced", ENROLLED),
                       ("candidate.accepted", ENROLLED)]
    assert _event_keys(before[EVENTS]) == original_events

    # Copy the entire offline directory, using an exclusive destination name.
    # A rejected repeated copy must leave the selected store intact.
    external = tmp_path / "installation" / "runtime_data"
    external.parent.mkdir()
    shutil.copytree(legacy, external, symlinks=True)
    assert _files(external) == before
    (upgraded_app / "runtime_data").mkdir()
    upgraded = _start_registry(bwrap, upgraded_app, external, "read")
    _verify_enrolled(upgraded[ENROLLED])
    restarted = _files(external)
    assert restarted[EVENTS] == before[EVENTS]
    assert restarted[OTHER_STATE] == before[OTHER_STATE]

    written = _start_registry(bwrap, upgraded_app, external, "append")
    _verify_enrolled(written[ENROLLED])
    assert written[NEW_NODE]["primary_control_ip"] == "192.0.2.19"
    assert written[NEW_NODE]["registration_state"] == "pending_operator_review"
    after = _files(external)
    assert set(after) == set(before)
    assert NEW_NODE in {record["candidate_id"] for record in json.loads(after[STATE])["candidates"]}
    assert after[EVENTS].startswith(before[EVENTS])
    assert _event_keys(after[EVENTS]) == original_events + [("candidate.announced", NEW_NODE)]
    assert after[OTHER_STATE] == before[OTHER_STATE]
    with pytest.raises(FileExistsError):
        shutil.copytree(legacy, external, symlinks=True)
    assert _files(external) == after

    # Software rollback retains the external mount containing the latest writes.
    rolled_back = _start_registry(bwrap, previous_app, external, "read")
    _verify_enrolled(rolled_back[ENROLLED])
    assert rolled_back[NEW_NODE]["primary_control_ip"] == "192.0.2.19"
    rollback_snapshot = _files(external)
    assert rollback_snapshot[EVENTS] == after[EVENTS]
    assert rollback_snapshot[OTHER_STATE] == after[OTHER_STATE]

    # If the layout itself must be rolled back, stage the latest data in a fresh
    # legacy tree. The original legacy copy is still an earlier snapshot.
    recovered_app = _stage_software(previous_source, tmp_path / "software-recovered")
    recovered = recovered_app / "runtime_data"
    shutil.copytree(external, recovered, symlinks=True)
    assert _files(recovered) == rollback_snapshot
    assert _start_registry(bwrap, recovered_app, recovered, "read") == rolled_back
    assert (recovered / EVENTS).read_bytes() == after[EVENTS]
    assert (recovered / OTHER_STATE).read_bytes() == after[OTHER_STATE]
    assert _files(external) == rollback_snapshot
    assert _files(legacy) == before
    assert list((upgraded_app / "runtime_data").iterdir()) == []
