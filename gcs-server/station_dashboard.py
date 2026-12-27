"""One startup observation of the managed dashboard served by this station."""

from http.client import HTTPException
import os
from pathlib import Path
import subprocess
import time

from schemas import GCSRunningDashboard


def observe_running_dashboard(code_root, running):
    observation = {"launch_id": running.launch_id, "commit": running.commit,
                   "checked_at": int(time.time() * 1000)}
    if "MDS_DASHBOARD_ENV_FILE" not in os.environ:
        return GCSRunningDashboard(**observation, state="unmanaged")
    try:
        # Migration rehearsals copy only gcs-server. The managed dashboard
        # verifier is optional there; the full station checkout supplies it.
        try:
            from tools.managed_dashboard import verify_served_build
        except ModuleNotFoundError:
            return GCSRunningDashboard(**observation, state="unconfirmed")
        if running.tracked_changes is not False or not running.commit:
            raise ValueError("Running source is unverified")
        root = Path(code_root)
        installed = subprocess.check_output(
            ["git", "-C", root, "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
        if installed != running.commit:
            raise ValueError("Installed source changed after worker startup")
        port = int(os.environ.get("MDS_DASHBOARD_PORT") or os.environ.get("MDS_DEFAULT_DASHBOARD_PORT", "3030"))
        hashes = verify_served_build(root, port)
    except (OSError, ValueError, HTTPException, subprocess.SubprocessError):
        return GCSRunningDashboard(**observation, state="unconfirmed")
    return GCSRunningDashboard(**observation, state="verified", **hashes)
