"""The installed pull owner's lock and its private exec handoff."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import re

from .storage_identity import FileIdentity


INHERITED_PULL_OWNER_FD_ENV = "_MDS_INHERITED_PULL_OWNER_FD"


def inherited_pull_owner_fd(*, consume: bool = False) -> int | None:
    """Seal the exec descriptor before use and remove its key when taking it."""
    raw = (os.environ.pop(INHERITED_PULL_OWNER_FD_ENV, None) if consume
           else os.environ.get(INHERITED_PULL_OWNER_FD_ENV))
    if raw is None:
        return None
    if re.fullmatch(r"[1-9][0-9]{0,9}", raw) is None or not 3 <= int(raw) <= 2**31 - 1:
        raise ValueError("Invalid inherited pull-owner descriptor")
    descriptor = int(raw)
    try:
        os.set_inheritable(descriptor, False)
    except OSError:
        raise ValueError("Inherited pull-owner descriptor is unavailable") from None
    return descriptor


def _lock_identity(path: Path, descriptor: int) -> FileIdentity:
    identity = FileIdentity.capture(path, descriptor=descriptor)
    info = os.fstat(descriptor)
    if info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_mode & 0o022:
        raise ValueError("Pull-owner lock must be service-owned, non-shared and privately writable")
    return identity


def open_pull_owner(path: Path, *, inherited_fd: int | None = None) -> tuple[int, FileIdentity]:
    """Return a locked descriptor. The caller retains custody of any supplied FD."""
    if inherited_fd is not None:
        identity = _lock_identity(path, inherited_fd)
        # fdinfo reports the locks of this open file description, not every lock on the inode.
        with Path(f"/proc/self/fdinfo/{inherited_fd}").open(encoding="ascii") as info:
            if not any(line.startswith("lock:") and line.split()[2:5] == ["FLOCK", "ADVISORY", "WRITE"]
                       for line in info):
                raise ValueError("Inherited pull-owner descriptor does not hold the exclusive flock")
        identity.require_current()
        return inherited_fd, identity

    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        identity = _lock_identity(path, descriptor)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        identity.require_current()
        return descriptor, identity
    except BaseException:
        os.close(descriptor)
        raise
