import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api_routes import management
from api_routes.core import create_core_router
from running_software import capture_running_software
from schemas import GCSRunningSoftware
from src.software_source import repository_identity
from station_software_update import StationSoftwareUpdates, StationUpdatePending


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "gcs_fast_forward_update.sh"


def _runtime_checkout(tmp_path):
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
    git("remote", "add", "origin", "https://github.com/team/mds.git")
    git("branch", "--set-upstream-to=origin/main")
    return repo, git, current, reviewed, later


@pytest.mark.parametrize("change", ["tracking-advanced", "dirty", "different-branch", "head-changed", "failed-start"])
def test_worker_applies_only_the_reviewed_git_range(tmp_path, change):
    repo, git, current, reviewed, later = _runtime_checkout(tmp_path)
    worker = repo / "tools" / SCRIPT.name
    data = repo / "runtime.txt"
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
            before = deps.running_gcs_software  # Public health omits repository identity.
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


@pytest.mark.parametrize("case", ["self-stop", "manual", "dirty", "restart-spawn-failed", "superseded"])
def test_runtime_scheduler_hands_off_only_a_successful_current_update(tmp_path, monkeypatch, case):
    repo, git, current, reviewed, later = _runtime_checkout(tmp_path)
    monkeypatch.delenv("MDS_GCS_RUNTIME_DIR", raising=False)
    monkeypatch.delenv("MDS_GCS_UPDATE_LOG", raising=False)
    monkeypatch.setattr(management, "_REPO_ROOT", repo)
    monkeypatch.setattr(management, "_GCS_RUNTIME_UPDATE_SCRIPT", repo / "tools" / SCRIPT.name)
    monkeypatch.setattr(management, "_LAST_UPDATE_SCHEDULE_AT_MONOTONIC", 0)
    monkeypatch.setattr(management, "_LAST_RESTART_SCHEDULE_AT_MONOTONIC", 0)
    monkeypatch.setenv("MDS_GCS_SYSTEMD_UNIT", "" if case == "manual" else "mds-gcs.service")
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    restart = tmp_path / "systemctl"
    restart.write_text('#!/bin/sh\necho "$*" >> "$MDS_TEST_RESTART"\nkill -TERM "$$"\n')
    restart.chmod(0o755)
    restarted = tmp_path / "restart"
    monkeypatch.setenv("MDS_TEST_RESTART", str(restarted))
    monkeypatch.setenv("MDS_TEST_LAUNCH_RECEIPT", str(restarted))
    before = capture_running_software(repo)
    store = StationSoftwareUpdates(tmp_path, repo)
    store.observe_startup(before)
    if case == "dirty":
        (repo / "runtime.txt").write_text("local edit")

    # Run the real Git worker and control when its watcher sees completion.
    watchers = []
    monkeypatch.setattr(management, "threading", SimpleNamespace(
        Thread=lambda **kwargs: SimpleNamespace(start=lambda: watchers.append(kwargs["target"])),
    ))

    launchers = []

    def spawn(command, **kwargs):
        if command[0] == str(repo / "tools" / SCRIPT.name):
            return subprocess.Popen(command, **kwargs)
        assert git("rev-parse", "HEAD") == reviewed
        assert command[:2] == ["bash", "-lc"]
        if case == "restart-spawn-failed":
            raise OSError("Could not start launcher")
        if case == "manual":
            assert "linux_dashboard_start.sh --prod --sitl" in command[2]
        else:
            # Exercise the real restart scheduler with a terminating client, never host systemctl.
            assert "systemctl --no-block restart mds-gcs.service" in command[2]
            command[2] = command[2].replace("systemctl ", f'"{restart}" ')
        launchers.append(subprocess.Popen(command, **kwargs))
        return launchers[-1]

    monkeypatch.setattr(management, "subprocess", SimpleNamespace(Popen=spawn))
    assert management._schedule_gcs_runtime_update(
        target_mode="sitl", current_commit=current, target_commit=reviewed, branch="main",
        state_dir=tmp_path, running=before,
    )
    pending = store.read()
    assert pending.phase == "pending" and store.approval().commit == current
    if case == "superseded":
        store.mark_worker_failed(pending.operation_id)
        newer = store.begin(before, later)
    watchers.pop()()
    if case == "superseded":
        assert not restarted.exists() and store.read() == newer
        return
    if case not in {"self-stop", "manual"}:
        assert not restarted.exists()
        assert git("rev-parse", "HEAD") == (current if case == "dirty" else reviewed)
        assert store.read().phase == "unconfirmed" and store.approval().commit == current
        return

    assert len(launchers) == 1
    code = launchers[0].wait(timeout=10)
    if case == "manual":
        assert code == 0 and restarted.read_text().strip() == reviewed
    else:
        assert code != 0 and restarted.read_text().splitlines() == ["--no-block restart mds-gcs.service"]
    assert store.read() == pending and store.approval().commit == current
    assert git("rev-parse", "origin/main") == later
    assert store.observe_startup(before) == pending
    after = capture_running_software(repo)
    reopened = StationSoftwareUpdates(tmp_path, repo)
    assert reopened.observe_startup(after).phase == "verified"
    assert reopened.approval().commit == reviewed and reopened.approval().approval_id == after.launch_id


@pytest.mark.parametrize("change", [
    {"repository": "github.com/other/mds"}, {"source_ref": "refs/heads/another"}, {"branch": "other"},
    {"commit": "f" * 40}, {"tracked_changes": True}, {"tracked_changes": None},
])
def test_failed_update_or_restore_never_promotes_a_later_manual_checkout(tmp_path, change):
    repo, git, current, reviewed, _ = _runtime_checkout(tmp_path)
    store = StationSoftwareUpdates(tmp_path, repo)
    before = capture_running_software(repo)
    store.begin(before, reviewed)
    git("merge", "--ff-only", reviewed)
    after = capture_running_software(repo)
    failed = store.observe_startup(after.model_copy(update=change))
    assert failed.phase == "unconfirmed" and store.observe_startup(after) == failed
    assert store.restore_previous_checkout() == current
    failed_restore = store.observe_startup(after)
    assert failed_restore.phase == "unconfirmed" and store.observe_startup(after) == failed_restore
    assert store.approval().commit == current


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


def _installed_station(tmp_path, monkeypatch):
    monkeypatch.delenv("MDS_GCS_RUNTIME_DIR", raising=False)
    root = tmp_path / "station"
    root.mkdir()
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    env = tmp_path / "gcs.env"
    branch = "feat/release"
    env.write_text(f"MDS_ACTIVE_CONFIG_BACKEND=sqlite\nMDS_GCS_RUNTIME_DIR={runtime}\n"
                   f"MDS_REPO_URL=https://github.com/team/mds.git\nMDS_BRANCH={branch}\n")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True, stderr=subprocess.PIPE).strip()

    git("init", "--initial-branch=main")
    git("config", "user.name", "MDS fixture")
    git("config", "user.email", "mds@localhost")
    git("remote", "add", "origin", "http://127.0.0.1:19461/mirror/mds.git")
    git("commit", "--allow-empty", "-m", "mirror")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("branch", "--set-upstream-to=origin/main")
    store = StationSoftwareUpdates(runtime, root)
    before = capture_running_software(root)
    store.observe_startup(before)
    git("remote", "set-url", "origin", "https://github.com/team/mds.git")
    git("checkout", "-b", branch)
    (root / "app.txt").write_text("candidate")
    git("add", "app.txt")
    git("commit", "-m", "official")
    git("update-ref", f"refs/remotes/origin/{branch}", "HEAD")
    git("branch", "--set-upstream-to=origin/" + branch)
    target = capture_running_software(root)
    return store, env, before, target, git


def test_installer_review_requires_matching_new_worker_before_replacing_mirror_approval(tmp_path, monkeypatch):
    store, env, before, target, git = _installed_station(tmp_path, monkeypatch)
    initial = store.read()
    assert store.observe_startup(target) == initial  # A manual checkout alone grants nothing.
    store.review_install(env, target.commit)
    pending = store.read()
    assert pending.phase == "pending" and pending.previous == before
    assert store.approval().commit == before.commit
    assert store.observe_startup(before) == pending
    store.review_install(env, target.commit)
    assert store.read() == pending
    after = capture_running_software(store.code_root)
    verified = StationSoftwareUpdates(store.path.parent, store.code_root).observe_startup(after)
    assert verified.phase == "verified" and verified.last_verified == after and verified.previous == before
    assert store.approval().repository == "github.com/team/mds"
    assert store.approval().source_ref == "refs/heads/feat/release" and store.approval().commit == target.commit
    assert store.approval().approval_id == after.launch_id
    store.review_install(env, target.commit)
    assert store.read() == verified


@pytest.mark.parametrize("change", ["dirty", "ref", "repository", "local_commit", "sha", "branch"])
def test_installer_review_declines_source_drift(tmp_path, monkeypatch, change):
    store, env, before, target, git = _installed_station(tmp_path, monkeypatch)
    if change == "dirty":
        (store.code_root / "app.txt").write_text("edited")
    elif change == "ref":
        git("branch", "--set-upstream-to=origin/main")
    elif change == "repository":
        git("remote", "set-url", "origin", "https://github.com/other/mds.git")
    elif change == "local_commit":
        git("commit", "--allow-empty", "-m", "unpublished")
        target = capture_running_software(store.code_root)
    elif change == "branch":
        env.write_text(env.read_text().replace("feat/release", "other"))
    with pytest.raises(ValueError):
        store.review_install(env, before.commit if change == "sha" else target.commit)
    assert store.read().phase == "verified" and store.approval().commit == before.commit


@pytest.mark.parametrize("change", [
    {"repository": "github.com/other/mds"}, {"source_ref": "refs/heads/another"}, {"branch": "main"},
    {"commit": "f" * 40}, {"tracked_changes": True},
])
def test_mismatched_installer_startup_preserves_prior_approval(tmp_path, monkeypatch, change):
    store, env, before, target, git = _installed_station(tmp_path, monkeypatch)
    store.review_install(env, target.commit)
    failed = store.observe_startup(target.model_copy(update=change))
    assert failed.phase == "unconfirmed" and failed.last_verified == before
    assert store.approval().commit == before.commit


@pytest.mark.parametrize("restoring", [False, True])
def test_installer_cannot_replace_pending_runtime_operation(tmp_path, monkeypatch, restoring):
    store, env, before, target, git = _installed_station(tmp_path, monkeypatch)
    pending = store.begin(before, "b" * 40)
    if restoring:
        with store._write() as db:
            pending = store._save(db, pending.model_copy(update={"phase": "restore_pending"}))
    with pytest.raises(StationUpdatePending):
        store.review_install(env, target.commit)
    assert store.read() == pending


def test_installer_hook_reviews_only_completed_station_verification(tmp_path, monkeypatch):
    import json
    import sys

    store, env, before, target, _ = _installed_station(tmp_path, monkeypatch)
    root = store.code_root
    for name in ("fleet_candidates.json", "fleet_candidate_events.jsonl"):
        (store.path.parent / name).touch(mode=0o600)
    for directory in ("src", "mds_logging", "functions", "resources", "config", "deployment"):
        (root / directory).symlink_to(SCRIPT.parents[1] / directory, target_is_directory=True)
    (root / "venv").symlink_to(Path(sys.executable).parent.parent, target_is_directory=True)
    server = root / "gcs-server"
    server.mkdir()
    for path in (SCRIPT.parents[1] / "gcs-server").iterdir():
        if path.name == "station_software_update.py":
            shutil.copyfile(path, server / path.name)
        else:
            (server / path.name).symlink_to(path, target_is_directory=path.is_dir())
    checkpoint = tmp_path / "installer.json"
    script = """
        set -eu
        for part in common services nodejs_env python_env env_config verify; do
            source "$TOOLS/mds_gcs_init_lib/gcs_$part.sh"
        done
        review_installed_gcs_source
    """
    for verified, skip, dry in [("false", "false", "false"), ("partial", "false", "false"),
                                ("true", "true", "false"), ("true", "false", "true"),
                                ("true", "false", "false")]:
        checkpoint.write_text(json.dumps({"values": {"verified": verified, "repo_full_commit": target.commit}}))
        subprocess.run(["bash", "-c", script], check=True, env={
            **os.environ, "TOOLS": str(SCRIPT.parent), "GCS_CONFIG_FILE": str(env),
            "GCS_INSTALL_DIR": str(root), "GCS_STATE_FILE": str(checkpoint),
            "SKIP_REPO": skip, "DRY_RUN": dry,
        })
        expected = "pending" if verified == "true" and skip == dry == "false" else "verified"
        assert store.read().phase == expected and store.approval().commit == before.commit
    assert store.observe_startup(capture_running_software(root)).last_verified.commit == target.commit


def test_cross_source_restore_requires_explicit_prior_install_and_matching_worker(tmp_path, monkeypatch):
    store, env, before, target, git = _installed_station(tmp_path, monkeypatch)
    store.review_install(env, target.commit)
    with pytest.raises(ValueError, match="installer changed the software source"):
        store.restore_previous_checkout()
    assert git("rev-parse", "HEAD") == target.commit
    git("checkout", "main")
    git("remote", "set-url", "origin", "http://127.0.0.1:19461/mirror/mds.git")
    env.write_text(env.read_text().replace("https://github.com/team/mds.git",
                                           "http://127.0.0.1:19461/mirror/mds.git").replace("feat/release", "main"))
    store.review_install(env, before.commit)
    assert store.read().phase == "restore_pending" and store.read().last_verified == before
    restarted = capture_running_software(store.code_root)
    assert store.observe_startup(restarted).phase == "restored"
    assert store.approval().approval_id == restarted.launch_id
