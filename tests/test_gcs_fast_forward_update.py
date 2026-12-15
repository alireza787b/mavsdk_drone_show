import os
from pathlib import Path
import shutil
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "gcs_fast_forward_update.sh"


@pytest.mark.parametrize("change", ["tracking-advanced", "dirty", "different-branch", "head-changed"])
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
    if change == "tracking-advanced":
        assert result.returncode == 0, update_log.read_text()
        assert data.read_text() == "B"
        assert git("rev-parse", "HEAD") == receipt.read_text().strip() == reviewed
        assert git("rev-parse", "origin/main") == later
    else:
        assert result.returncode != 0
        assert git("rev-parse", "HEAD") == (later if change == "head-changed" else current)
        assert not receipt.exists()
        if change == "dirty":
            assert data.read_text() == "local edit"
