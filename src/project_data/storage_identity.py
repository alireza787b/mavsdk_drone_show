"""Normal local storage replacement detection, not privileged ABA attestation.

Pins describe canonical path/type/device/inode, not immutable file contents.
They do not attest SQLite's private descriptor or defeat a privileged actor
swapping paths away and back between checks.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import stat
from typing import ClassVar


@dataclass(frozen=True)
class FileIdentity:
    path: Path
    device: int
    inode: int
    _kind: ClassVar[int] = stat.S_IFREG

    @classmethod
    def capture(cls, path: Path, *, descriptor: int) -> "FileIdentity":
        info = os.fstat(descriptor)
        identity = cls(Path(path), info.st_dev, info.st_ino)
        identity.require_descriptor(descriptor)
        identity.require_current()
        return identity

    def require_descriptor(self, descriptor: int) -> None:
        self._require_metadata(os.fstat(descriptor))

    def _require_metadata(self, info: os.stat_result) -> None:
        if (stat.S_IFMT(info.st_mode) != self._kind
                or (info.st_dev, info.st_ino) != (self.device, self.inode)):
            raise ValueError("Project storage file/directory identity changed")

    def require_current(self) -> None:
        if not self.path.is_absolute() or self.path.resolve() != self.path:
            raise ValueError("Project storage path changed")
        self._require_metadata(self.path.lstat())


class DirectoryIdentity(FileIdentity):
    _kind = stat.S_IFDIR
