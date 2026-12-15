"""Identify the source checkout when the GCS worker loads."""

import os
import re
import subprocess
from uuid import uuid4

from schemas import GCSRunningSoftware


def capture_running_software(code_root) -> GCSRunningSoftware:
    launch_id = uuid4()
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain=v2", "--branch", "--untracked-files=no"],
            cwd=code_root, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
            capture_output=True, text=True, errors="replace", timeout=4, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return GCSRunningSoftware(launch_id=launch_id)

    commit = branch = None
    dirty = False
    for line in result.stdout.splitlines():
        if line.startswith("# branch.oid "):
            value = line.removeprefix("# branch.oid ")
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value):
                commit = value
        elif line.startswith("# branch.head "):
            value = line.removeprefix("# branch.head ")
            branch = None if value == "(detached)" else value
        elif not line.startswith("# "):
            dirty = True
    return GCSRunningSoftware(
        launch_id=launch_id, commit=commit, branch=branch, tracked_changes=dirty if commit else None,
    )
