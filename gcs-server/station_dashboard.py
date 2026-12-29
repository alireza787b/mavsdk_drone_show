"""Bound the served-dashboard diagnostic independently of the recovery API."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from schemas import GCSRunningDashboard


def observe_running_dashboard(code_root, running):
    observation = {"launch_id": running.launch_id, "commit": running.commit,
                   "checked_at": int(time.time() * 1000)}
    if "MDS_DASHBOARD_ENV_FILE" not in os.environ:
        return GCSRunningDashboard(**observation, state="unmanaged")
    try:
        if running.tracked_changes is not False or not running.commit:
            raise ValueError("Running source is unverified")
        verifier = Path(code_root) / "tools/managed_dashboard.py"
        if not verifier.is_file():
            raise ValueError("Managed dashboard verifier is unavailable")
        port = int(os.environ.get("MDS_DASHBOARD_PORT") or os.environ.get("MDS_DEFAULT_DASHBOARD_PORT", "3030"))
        # A separate bounded process also covers slow filesystem reads and HTTP
        # peers that send occasional bytes without completing their response.
        result = subprocess.run([sys.executable, "-B", str(verifier), "verify-served",
            "--port", str(port), "--commit", running.commit], cwd=code_root,
            capture_output=True, text=True, timeout=20, check=True)
        hashes = json.loads(result.stdout)
        return GCSRunningDashboard(**observation, state="verified",
            index_sha256=hashes["index_sha256"], runtime_config_sha256=hashes["runtime_config_sha256"])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return GCSRunningDashboard(**observation, state="unconfirmed")


class StationDashboardVerification:
    """One coalescing diagnostic task; GETs only read its last observation."""

    def __init__(self, code_root, running):
        self.code_root, self.running = code_root, running
        self.observation = None
        self.task = None

    def request(self):
        if self.task is not None and not self.task.done():
            return False
        self.observation = None
        self.task = asyncio.create_task(self._run())
        return True

    async def _run(self):
        for attempt in range(3):
            observation = await asyncio.to_thread(observe_running_dashboard, self.code_root, self.running)
            if observation.state != "unconfirmed" or attempt == 2:
                self.observation = observation
                return
            await asyncio.sleep(1)

    async def close(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
