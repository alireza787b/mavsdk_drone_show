"""Identify the source checkout when the GCS worker loads."""

import subprocess
from uuid import uuid4

from schemas import GCSRunningSoftware
from src.software_source import checkout_state, git_read, repository_identity


def _tracked_source(code_root, branch):
    try:
        remote = git_read(code_root, "config", "--get", f"branch.{branch}.remote")
        source_ref = git_read(code_root, "config", "--get", f"branch.{branch}.merge")
        if not source_ref.startswith("refs/heads/"):
            return None, None
        repository = repository_identity(git_read(code_root, "remote", "get-url", "--", remote))
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None, None
    return (repository, source_ref) if repository else (None, None)


def capture_running_software(code_root) -> GCSRunningSoftware:
    commit, branch, dirty = checkout_state(code_root)
    repository, source_ref = _tracked_source(code_root, branch) if commit and branch else (None, None)
    return GCSRunningSoftware(
        launch_id=uuid4(), commit=commit, branch=branch, tracked_changes=dirty,
        repository=repository, source_ref=source_ref,
    )
