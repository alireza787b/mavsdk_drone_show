import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api_routes.core import create_core_router
from running_software import capture_running_software
from schemas import GCSRunningSoftware
from src.software_source import repository_identity
from station_software_update import StationSoftwareUpdates, StationUpdatePending


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "gcs_fast_forward_update.sh"


@pytest.mark.parametrize("change", ["tracking-advanced", "dirty", "different-branch", "head-changed", "failed-start"])
def test_worker_applies_only_the_reviewed_git_range(tmp_path, change):
    repo = tmp_path / "station"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True, stderr=subprocess.PIPE).strip()

    git("init", "--initial-branch=main")
    git("config", "user.name", "MDS fixture")
    git("config", "user.email", "mds-fixture@localhost")
    worker = repo / "tools" / SCRIPT.name
    worker.parent.mkdir()
    shutil.copy2(SCRIPT, worker)
    launcher = repo / "app" / "linux_dashboard_start.sh"
    launcher.parent.mkdir()
    launcher.write_text('#!/bin/sh\ngit rev-parse HEAD > "$MDS_TEST_LAUNCH_RECEIPT"\n')
    launcher.chmod(0o755)
    data = repo / "runtime.txt"

    def commit(value):
        data.write_text(value)
        git("add", ".")
        git("commit", "-m", value)
        return git("rev-parse", "HEAD")

    current = commit("A")
    reviewed = commit("B")
    git("update-ref", "refs/remotes/origin/main", reviewed)
    later = commit("C")
    git("update-ref", "refs/remotes/origin/main", later)
    git("reset", "--hard", current)
    deps = SimpleNamespace(MDS_VERSION="fixture", running_gcs_software=capture_running_software(repo))
    app = FastAPI()
    app.include_router(create_core_router(deps))
    client = TestClient(app)
    old = client.get("/api/v1/system/health").json()["running_software"]
    assert old["commit"] == current and old["tracked_changes"] is False
    store = StationSoftwareUpdates(tmp_path, repo)
    if change == "different-branch":
        git("switch", "-c", "other")
    elif change == "dirty":
        data.write_text("local edit")
    elif change == "head-changed":
        git("reset", "--hard", later)

    receipt = tmp_path / "launch"
    update_log = tmp_path / "update.log"
    env = {
        **os.environ,
        "MDS_GCS_SYSTEMD_UNIT": "",
        "MDS_GCS_UPDATE_LOG": str(update_log),
        "MDS_GCS_UPDATE_RESTART_DELAY_SECONDS": "0",
        "MDS_TEST_LAUNCH_RECEIPT": str(receipt),
    }
    result = subprocess.run(
        ["bash", str(worker), current, reviewed, "main", "sitl"], env=env, check=False, timeout=10,
    )
    if change in {"tracking-advanced", "failed-start"}:
        assert result.returncode == 0, update_log.read_text()
        assert data.read_text() == "B"
        assert git("rev-parse", "HEAD") == receipt.read_text().strip() == reviewed
        assert git("rev-parse", "origin/main") == later
        assert client.get("/api/v1/system/health").json()["running_software"] == old
        if change == "failed-start":
            before = GCSRunningSoftware.model_validate(old)
            store.begin(before, reviewed)
            data.write_text("operator edit")
            with pytest.raises(ValueError, match="checkout changed"):
                store.restore_previous_checkout()
            assert git("rev-parse", "HEAD") == reviewed and data.read_text() == "operator edit"
            git("restore", str(data))
            assert store.restore_previous_checkout() == current
            assert git("rev-parse", "HEAD") == current and data.read_text() == "A"
            assert store.read().phase == "restore_pending"
            assert store.restore_previous_checkout() == current
            restored = store.observe_startup(capture_running_software(repo))
            assert restored.phase == "restored" and restored.last_verified.commit == current
            with pytest.raises(ValueError, match="no interrupted"):
                store.restore_previous_checkout()
            return
        deps.running_gcs_software = capture_running_software(repo)
        relaunched = client.get("/api/v1/system/health").json()["running_software"]
        assert relaunched["commit"] == reviewed and relaunched["branch"] == "main"
        assert relaunched["launch_id"] != old["launch_id"]
    else:
        assert result.returncode != 0
        assert git("rev-parse", "HEAD") == (later if change == "head-changed" else current)
        assert not receipt.exists()
        if change == "dirty":
            assert data.read_text() == "local edit"


def test_station_approval_survives_restart_and_requires_the_reviewed_worker(tmp_path):
    def software(commit, *, launch_id=None):
        return GCSRunningSoftware(launch_id=launch_id or uuid4(), commit=commit * 40,
                                  branch="main", tracked_changes=False)

    before = software("a")
    store = StationSoftwareUpdates(tmp_path, "/station")
    assert store.read() is None
    receipt = store.begin(before, "b" * 40)
    reopened = StationSoftwareUpdates(tmp_path, "/station")
    with pytest.raises(StationUpdatePending):
        reopened.begin(before, "c" * 40)
    assert reopened.observe_startup(software("b", launch_id=before.launch_id)) == receipt
    interrupted = reopened.observe_startup(software("a"))
    assert interrupted.phase == "unconfirmed" and interrupted.last_verified == before

    receipt = reopened.begin(before, "b" * 40)
    after = software("b")
    verified = reopened.observe_startup(after)
    assert verified.phase == "verified" and verified.last_verified == after
    reopened.mark_worker_failed(receipt.operation_id)
    assert store.read() == verified


def test_fresh_station_records_its_first_clean_running_version(tmp_path):
    running = GCSRunningSoftware(launch_id=uuid4(), commit='a' * 40, branch='main',
        repository='github.com/team/mds', source_ref='refs/heads/main', tracked_changes=False)
    store = StationSoftwareUpdates(tmp_path, '/station')
    assert store.approval() is None
    receipt = store.observe_startup(running)
    assert receipt.phase == 'verified' and receipt.last_verified == running
    approval = StationSoftwareUpdates(tmp_path, '/station').approval()
    assert approval.commit == running.commit and approval.approval_id == running.launch_id
    assert approval.repository == running.repository and approval.source_ref == running.source_ref
    # Routine restarts do not create a new approval or overwrite update history.
    later_worker = running.model_copy(update={'launch_id': uuid4()})
    assert store.observe_startup(later_worker) == receipt
    pending = store.begin(later_worker, 'b' * 40)
    assert store.observe_startup(later_worker) == pending


@pytest.mark.parametrize('change', [
    {'tracked_changes': True}, {'tracked_changes': None}, {'repository': None},
    {'source_ref': None}, {'branch': None}, {'commit': None}, {'commit': 'not-a-commit'},
])
def test_fresh_station_does_not_approve_incomplete_or_dirty_startup(tmp_path, change):
    running = GCSRunningSoftware(launch_id=uuid4(), commit='a' * 40, branch='main',
        repository='github.com/team/mds', source_ref='refs/heads/main', tracked_changes=False)
    store = StationSoftwareUpdates(tmp_path, '/station')
    assert store.observe_startup(running.model_copy(update=change)) is None
    assert store.approval() is None and not store.path.exists()


@pytest.mark.parametrize("remote", [
    "https://user:example-only@github.com/Team/MDS.git",
    "git@github.com:team/mds.git",
    "ssh://git@github.com:22/team/mds.git",
])
def test_approved_repository_identity_excludes_credentials_and_transport(remote):
    assert repository_identity(remote) == "github.com/team/mds"
    assert repository_identity("https://github.com/team/mds.git?secret=fixture") is None


def test_worker_captures_the_tracking_repository_and_public_health_keeps_it_private(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "--initial-branch=main")
    git("-c", "user.name=fixture", "-c", "user.email=fixture@localhost",
        "commit", "--allow-empty", "-m", "Initial")
    git("remote", "add", "upstream", "https://example:fixture@github.com/private-demo/mds.git")
    git("config", "branch.main.remote", "upstream")
    git("config", "branch.main.merge", "refs/heads/release")

    running = capture_running_software(tmp_path)
    assert running.repository == "github.com/private-demo/mds"
    assert running.source_ref == "refs/heads/release"
    store = StationSoftwareUpdates(tmp_path / 'state', tmp_path)
    assert store.observe_startup(running).last_verified == running
    assert store.approval().commit == running.commit
    deps = SimpleNamespace(MDS_VERSION="fixture", running_gcs_software=running)
    app = FastAPI()
    app.include_router(create_core_router(deps))
    response = TestClient(app).get("/api/v1/system/health")
    assert response.json()["running_software"]["commit"] == running.commit
    assert "private-demo" not in response.text and "refs/heads/release" not in response.text
