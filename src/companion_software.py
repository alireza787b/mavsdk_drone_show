"""Station target and instance-path checks for the existing companion updater."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import httpx

from src.gcs_auth_client import gcs_api_url, gcs_auth_headers
from src.settings.env_registry import DEFAULT_ENV_REGISTRY_PATH, coerce_value, load_env_registry
from src.settings.runtime import preload_local_env
from src.software_approval import SoftwareApproval
from src.software_source import git_read


def validate_update_target(code_root, commit):
    """Check the target's declared updater contract before changing checkout."""
    manifest = f"{commit}:config/software-update.json"
    try:
        if int(git_read(code_root, "cat-file", "-s", manifest)) > 4096:
            raise ValueError("Software update declaration exceeds its size limit")
        payload = json.loads(git_read(code_root, "show", manifest))
        if not isinstance(payload, dict) or payload.get("protocol") != "mds-exact-software-v1":
            raise ValueError("Unsupported software update protocol")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise ValueError("Approved software lacks a compatible updater declaration; keeping installed software") from exc


def guard_local_change_preservation(code_root, environment_files=(), *, collisions=()):
    """Never stash configured installation data along with disposable software."""
    code = Path(code_root).resolve()

    def local_path(value):
        path = Path(value).expanduser()
        return Path(os.path.abspath(path if path.is_absolute() else code / path))

    candidates = [("installed environment", value) for value in environment_files]
    registry = load_env_registry(DEFAULT_ENV_REGISTRY_PATH)
    for entry in registry.list_entries(include_hidden=True, include_deprecated=True):
        value = os.environ.get(entry.name)
        if entry.value_type != "path" or not value or entry.name == "MDS_INSTALL_DIR":
            continue
        path = local_path(value)
        # Shipped relative defaults are software inputs, not installation overrides.
        if isinstance(entry.default, str) and entry.default and not Path(entry.default).is_absolute():
            if path == (code / entry.default).resolve():
                continue
        candidates.append((entry.name, value))
    for key in ("MDS_PYTHON_BIN", "MDS_SWARM_RUNTIME_ASSIGNMENT_PATH"):
        if os.environ.get(key):
            candidates.append((key, os.environ[key]))
    for name, value in candidates:
        if not value:
            continue
        lexical = local_path(value)
        for path in {lexical, lexical.resolve()}:
            if any(path == candidate or path.is_relative_to(candidate) or candidate.is_relative_to(path)
                   for candidate in collisions):
                raise ValueError(f"{name} overlaps incoming software; installed data retained")
            if path.is_relative_to(code):
                relative = path.relative_to(code).as_posix()
                if git_read(code, "status", "--porcelain", "--untracked-files=normal", "--", f":(literal){relative}"):
                    raise ValueError(f"{name} contains installation data inside the software changes; preserve it outside the checkout before updating")


def _git_paths(code, *args):
    raw = subprocess.check_output(['git', *args], cwd=code, stderr=subprocess.DEVNULL, timeout=4)
    return [os.fsdecode(name) for name in raw.split(b'\0') if name]


def preserve_update_changes(code_root, commit, protected_paths, timeout):
    """Use Git's literal NUL pathspecs to preserve only changes and collisions."""
    code = Path(code_root).resolve()
    validate_update_target(code, commit)
    paths = set(_git_paths(code, 'diff', '--name-only', '--no-renames', '-z', 'HEAD'))
    paths.update(_git_paths(code, 'ls-files', '--others', '--exclude-standard', '-z'))
    collisions = set()
    for name in _git_paths(code, 'diff', '--name-only', '--no-renames', '--diff-filter=A', '-z', 'HEAD', commit):
        leaf = code / name
        for candidate in (leaf, *leaf.parents):
            if candidate == code:
                break
            if os.path.lexists(candidate) and (candidate == leaf or not candidate.is_dir() or candidate.is_symlink()):
                relative = candidate.relative_to(code).as_posix()
                result = subprocess.run(['git', 'check-ignore', '-q', '--', relative], cwd=code, timeout=4)
                if result.returncode not in (0, 1):
                    raise ValueError('Could not inspect ignored software paths')
                if result.returncode == 0:
                    paths.add(relative)
                    collisions.add(candidate)
                break
    guard_local_change_preservation(code, protected_paths, collisions=collisions)
    if not paths:
        return 0, ''
    previous = subprocess.run(['git', 'rev-parse', '--verify', 'refs/stash'], cwd=code,
                              capture_output=True, text=True, timeout=4).stdout.strip()
    try:
        result = subprocess.run(['git', '--literal-pathspecs', 'stash', 'push', '--quiet', '--all',
            '--pathspec-from-file=-', '--pathspec-file-nul', '-m', f'MDS software update to {commit}'],
            cwd=code, input=b''.join(os.fsencode(name) + b'\0' for name in sorted(paths)),
            capture_output=True, timeout=timeout)
        sys.stderr.buffer.write(result.stderr)
        status = result.returncode
    except subprocess.TimeoutExpired:
        status = 124
    saved = subprocess.run(['git', 'rev-parse', '--verify', 'refs/stash'], cwd=code,
                           capture_output=True, text=True, timeout=4).stdout.strip()
    if status == 0 and git_read(code, 'status', '--porcelain', '--untracked-files=normal'):
        status = 1
    return status, saved if saved and saved != previous else ''


def fetch_station_approval(client):
    with client.stream("GET", gcs_api_url("/api/v1/system/software-approval"),
                       headers=gcs_auth_headers(), follow_redirects=False) as response:
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes(chunk_size=4096):
            body.extend(chunk)
            if len(body) > 16_384:
                raise ValueError("Station approval exceeds its size limit")
    payload = json.loads(body)
    return SoftwareApproval.model_validate(payload) if payload is not None else None


async def fetch_station_approval_async(client):
    """Use the same authenticated contract under the runtime's total timeout."""
    async with client.stream("GET", gcs_api_url("/api/v1/system/software-approval"),
                             headers=gcs_auth_headers(), follow_redirects=False) as response:
        response.raise_for_status()
        body = bytearray()
        async for chunk in response.aiter_bytes(chunk_size=4096):
            body.extend(chunk)
            if len(body) > 16_384:
                raise ValueError("Station approval exceeds its size limit")
    payload = json.loads(body)
    return SoftwareApproval.model_validate(payload) if payload is not None else None


def main():
    preload_local_env()
    try:
        setting = load_env_registry(DEFAULT_ENV_REGISTRY_PATH).require("MDS_SOFTWARE_UPDATE_POLICY")
        policy = coerce_value(setting, os.environ.get(setting.name, setting.default))
        if policy == "manual":
            print("manual")
            return 0
        with httpx.Client(timeout=4, trust_env=False) as client:
            try:
                approval = fetch_station_approval(client)
            except httpx.TransportError:
                # The interface can come up before the station route. Only
                # repeat the read, within the updater's existing total timeout.
                time.sleep(0.5)
                approval = fetch_station_approval(client)
        if approval is None:
            print("pending")
            return 0
        # Line-delimited values are consumed as arguments, never evaluated as shell code.
        print("approved", approval.branch, approval.commit, approval.source_ref, approval.repository, sep="\n")
        return 0
    except (OSError, KeyError, ValueError, httpx.HTTPError):
        print("Station software approval unavailable. Keeping installed software.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
