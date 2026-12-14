"""Verify an installed pull-owner flock across the binder and a real exec."""
import asyncio
from contextlib import ExitStack
import errno
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import pytest

from src.project_data.companion_commands import bind_command_storage, prepare_command_storage
from src.project_data.companion_pull import CompanionConfigurationPull
from src.project_data.paths import ProjectPaths
from src.project_data.pull_owner_lock import INHERITED_PULL_OWNER_FD_ENV


@pytest.fixture
def installed(tmp_path, monkeypatch):
    paths = ProjectPaths(tmp_path / "data", "real")
    code = tmp_path / "software"
    code.mkdir()
    identity = {"node_uuid": str(uuid4()), "hw_id": "3", "runtime_mode": "real"}
    identity_file = tmp_path / "identity.json"
    identity_file.write_text(json.dumps(identity))
    monkeypatch.setenv("MDS_NODE_IDENTITY_FILE", str(identity_file))
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(tmp_path / "local.env"))
    monkeypatch.setenv("MDS_MODE", "real")
    monkeypatch.setenv("MDS_HW_ID", "3")
    monkeypatch.setenv("MDS_GCS_API_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.delenv(INHERITED_PULL_OWNER_FD_ENV, raising=False)
    assignment = prepare_command_storage(paths, identity=identity, code_root=code,
                                         fresh=True, stopped=True, environ={})
    return paths, identity, code, assignment


def _lock_path(paths):
    return paths.mode_root / "node/pull-owner.lock"


def _pull(paths, identity):
    return CompanionConfigurationPull(paths, identity=identity, process_boot_id=str(uuid4()))


def _contender(path):
    with path.open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return "busy"
    return "available"


def _external_contender(path):
    result = subprocess.run([sys.executable, __file__, "contender", str(path)],
                            check=True, capture_output=True, text=True, timeout=15)
    return result.stdout.strip()


def _exec_owner(stage, root, code, assignment, original_pid=None):
    paths = ProjectPaths(Path(root), "real")
    identity = json.loads(Path(os.environ["MDS_NODE_IDENTITY_FILE"]).read_text())
    lock = _lock_path(paths)
    if stage == "before":
        initial = _pull(paths, identity)
        descriptor = initial._owner_fd
        assert not os.get_inheritable(descriptor)
        assert _external_contender(lock) == "busy"
        environment = {**os.environ, INHERITED_PULL_OWNER_FD_ENV: str(descriptor)}
        os.set_inheritable(descriptor, True)
        os.execve(sys.executable, [sys.executable, __file__, "after", root, code,
                                   assignment, str(os.getpid())], environment)

    assert str(os.getpid()) == original_pid
    descriptor = int(os.environ[INHERITED_PULL_OWNER_FD_ENV])
    assert os.get_inheritable(descriptor)
    assert _external_contender(lock) == "busy"
    assert str(bind_command_storage(paths, identity=identity, code_root=code).assignment) == assignment
    assert not os.get_inheritable(descriptor)
    assert _external_contender(lock) == "busy"
    owner = _pull(paths, identity)
    try:
        assert owner._owner_fd == descriptor
        assert INHERITED_PULL_OWNER_FD_ENV not in os.environ
        assert not os.get_inheritable(descriptor)
        assert _external_contender(lock) == "busy"
        with pytest.raises(RuntimeError, match="owner is already running"):
            _pull(paths, identity)
    finally:
        asyncio.run(owner.aclose())
    assert _external_contender(lock) == "available"


def test_real_exec_keeps_the_same_pull_owner_across_installed_binding(installed):
    paths, _, code, assignment = installed
    repo = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, __file__, "before", str(paths.root), str(code),
                            str(assignment)], cwd=code, env={**os.environ, "PYTHONPATH": str(repo)},
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, (result.stdout, result.stderr)


async def test_normal_owner_without_exec_environment(installed):
    paths, identity, code, assignment = installed
    lock = _lock_path(paths)
    assert bind_command_storage(paths, identity=identity, code_root=code, environ={}).assignment == assignment
    assert _contender(lock) == "available"
    async with _pull(paths, identity):
        assert _contender(lock) == "busy"
        with pytest.raises(ValueError, match="busy"):
            bind_command_storage(paths, identity=identity, code_root=code, environ={})
    assert _contender(lock) == "available"


@pytest.mark.parametrize("value", ["", "2", "-5", "٣", "2147483648"])
def test_malformed_inherited_descriptor_fails_before_binding(installed, monkeypatch, value):
    paths, identity, code, _ = installed
    monkeypatch.setenv(INHERITED_PULL_OWNER_FD_ENV, value)
    with pytest.raises(ValueError, match="Invalid inherited pull-owner descriptor"):
        bind_command_storage(paths, identity=identity, code_root=code)


@pytest.mark.parametrize(("problem", "message"), [
    ("closed", "unavailable"),
    ("different_file", "identity changed"),
    ("replaced_path", "identity changed"),
    ("symlink", "path changed"),
    ("shared_permissions", "service-owned"),
    ("unlocked", "does not hold the exclusive flock"),
    ("shared_lock", "does not hold the exclusive flock"),
    ("separate_open", "does not hold the exclusive flock"),
])
def test_binder_and_pull_reject_invalid_inherited_descriptor(installed, monkeypatch, problem, message):
    paths, identity, code, _ = installed
    lock = _lock_path(paths)
    with ExitStack() as stack:
        if problem == "different_file":
            other_file = lock.with_name("another.lock")
            other_file.touch(mode=0o600)
            source = stack.enter_context(other_file.open("r+b"))
        else:
            source = stack.enter_context(lock.open("r+b"))
        descriptor = fcntl.fcntl(source, fcntl.F_DUPFD_CLOEXEC, 128)
        if problem == "closed":
            os.close(descriptor)
        elif problem == "replaced_path":
            lock.rename(lock.with_suffix(".before"))
            lock.touch(mode=0o600)
        elif problem == "symlink":
            lock.rename(lock.with_suffix(".before"))
            lock.symlink_to(lock.with_suffix(".before"))
        elif problem == "shared_permissions":
            lock.chmod(0o622)
        elif problem == "shared_lock":
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        elif problem == "separate_open":
            holder = stack.enter_context(lock.open("r+b"))
            fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if problem in {"different_file", "replaced_path", "symlink", "shared_permissions"}:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

        monkeypatch.setenv(INHERITED_PULL_OWNER_FD_ENV, str(descriptor))
        with pytest.raises(ValueError, match=message):
            bind_command_storage(paths, identity=identity, code_root=code)
        assert os.environ[INHERITED_PULL_OWNER_FD_ENV] == str(descriptor)
        with pytest.raises(ValueError, match=message):
            _pull(paths, identity)
        assert INHERITED_PULL_OWNER_FD_ENV not in os.environ
        with pytest.raises(OSError) as exc:
            os.fstat(descriptor)
        assert exc.value.errno == errno.EBADF


if __name__ == "__main__":
    if sys.argv[1] == "contender":
        print(_contender(Path(sys.argv[2])))
    else:
        _exec_owner(*sys.argv[1:])
