"""Durable, no-clobber SHA-256 objects for the project-data foundation.

This store requires a POSIX filesystem supporting directory fsync and atomic
same-filesystem hard links. Objects are service-owned; it is not a sandbox
against a privileged process modifying an already-open regular file. Reads
verify content rather than trusting a digest-shaped filename. No garbage
collection or crash-debris scavenging is performed: each operation cleans up
only its own staging file, never another writer's work.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import stat
import uuid
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator

from .storage_identity import DirectoryIdentity


DEFAULT_MAX_BYTES = 256 * 1024 * 1024
_CHUNK_BYTES = 1024 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class AssetError(ValueError):
    """Invalid input or an unsafe asset-store path."""


class AssetTooLargeError(AssetError):
    """The stream exceeded the caller's byte limit; nothing was published."""


class AssetCorruptionError(AssetError):
    """An existing object's bytes do not match its immutable identity."""


@dataclass(frozen=True)
class AssetInfo:
    sha256: str
    size_bytes: int


def _validate_digest(digest: str) -> None:
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        raise AssetError("Asset digest must be exactly 64 lowercase hexadecimal characters")


@contextmanager
def _directory(
    parent_fd: int, name: str, *, create: bool = False, private: bool = False,
) -> Iterator[int]:
    """Walk a single directory component without following links."""
    if create:
        try:
            os.mkdir(name, mode=0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
    descriptor = os.open(
        name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
        dir_fd=parent_fd,
    )
    try:
        if private:
            _check_owned_directory(descriptor)
        if create:
            # Also sync when a competing writer created the directory. A
            # successful mkdir receipt in another process is not durability.
            os.fsync(descriptor)
            os.fsync(parent_fd)
        yield descriptor
    finally:
        os.close(descriptor)


def _check_owned_directory(descriptor: int) -> None:
    metadata = os.fstat(descriptor)
    if metadata.st_uid != os.geteuid() or metadata.st_mode & 0o022:
        raise AssetError("Asset directories must be service-owned and not writable by other users")


class AssetStore:
    """Immutable objects at ``root/objects/<first-two-hex>/<sha256>``.

    Any I/O/fsync failure propagates. In particular, a failure after atomic
    publication can leave a complete object present without a successful put
    receipt; callers may verify/retry the same bytes, never assume absence.
    Root ancestors and all store components must be real directories, not
    symlinks. Default constructor creation is intentional; ``create=False``
    requires the complete existing layout. Reads never create paths. Root
    identity stays pinned while legitimate atomic object publication continues.
    """

    def __init__(self, root: Path, *, create: bool = True):
        if os.name != "posix" or not all(
            hasattr(os, name) for name in ("O_DIRECTORY", "O_NOFOLLOW", "O_CLOEXEC")
        ):
            raise NotImplementedError("AssetStore requires POSIX no-follow directory operations")
        root = Path(root)
        if ".." in root.parts:
            raise AssetError("Asset root must not contain parent traversal")
        self.root = Path(os.path.abspath(root))
        self._identity: DirectoryIdentity | None = None
        with self._root(create=create) as root_fd:
            with _directory(root_fd, "objects", create=create, private=True):
                pass
            with _directory(root_fd, ".staging", create=create, private=True):
                pass

    def require_storage_current(self) -> None:
        with self._root():
            pass

    @contextmanager
    def _root(self, *, create: bool = False) -> Iterator[int]:
        # Keep every ancestor descriptor open until its child has been opened;
        # there is no path-based check/open race or implicit symlink resolution.
        descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        with ExitStack() as stack:
            stack.callback(os.close, descriptor)
            for component in self.root.parts[1:]:
                descriptor = stack.enter_context(_directory(descriptor, component, create=create))
            _check_owned_directory(descriptor)
            try:
                if self._identity is None:
                    self._identity = DirectoryIdentity.capture(self.root, descriptor=descriptor)
                self._identity.require_descriptor(descriptor)
                self._identity.require_current()
            except ValueError as exc:
                raise AssetError("Asset root identity changed") from exc
            yield descriptor
            try:
                self._identity.require_current()
            except ValueError as exc:
                raise AssetError("Asset root identity changed") from exc

    @staticmethod
    def _verify_handle(handle: BinaryIO, digest: str, expected_size: int | None = None) -> AssetInfo:
        before = os.fstat(handle.fileno())
        if expected_size is not None and before.st_size != expected_size:
            raise AssetCorruptionError('Asset length differs from its declared size')
        checksum = hashlib.sha256()
        size = 0
        while chunk := handle.read(_CHUNK_BYTES if expected_size is None else min(_CHUNK_BYTES, expected_size + 1 - size)):
            checksum.update(chunk)
            size += len(chunk)
            if expected_size is not None and size > expected_size:
                raise AssetCorruptionError('Asset grew beyond its declared size')
        after = os.fstat(handle.fileno())
        if (
            checksum.hexdigest() != digest
            or size != before.st_size
            or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
        ):
            raise AssetCorruptionError(f"Asset content does not match digest {digest}")
        handle.seek(0)
        return AssetInfo(sha256=digest, size_bytes=size)

    @staticmethod
    def _open_object(shard_fd: int, digest: str) -> BinaryIO:
        descriptor = os.open(
            digest, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
            dir_fd=shard_fd,
        )
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise AssetError("Asset object must be a regular file")
            return os.fdopen(descriptor, "rb")
        except BaseException:
            os.close(descriptor)
            raise

    def open_for_verification(self, digest: str, *, expected_size: int | None = None) -> BinaryIO:
        """Pin a readonly handle for a verifying consumer; metadata is not content proof."""
        _validate_digest(digest)
        if expected_size is not None and (type(expected_size) is not int or expected_size < 0):
            raise AssetError('Expected asset size must be a nonnegative integer')
        handle = None
        try:
            with self._root() as root_fd, _directory(root_fd, "objects", private=True) as objects_fd:
                with _directory(objects_fd, digest[:2], private=True) as shard_fd:
                    handle = self._open_object(shard_fd, digest)
                    if expected_size is not None and os.fstat(handle.fileno()).st_size != expected_size:
                        raise AssetCorruptionError('Asset length differs from its declared size')
        except BaseException:
            if handle is not None:
                handle.close()
            raise
        return handle

    def open(self, digest: str, *, expected_size: int | None = None) -> BinaryIO:
        """Return a verified binary reader at offset zero; caller closes it."""
        handle = self.open_for_verification(digest, expected_size=expected_size)
        try:
            self._verify_handle(handle, digest, expected_size)
            self.require_storage_current()
            return handle
        except BaseException:
            handle.close()
            raise

    def verify(self, digest: str, *, expected_size: int | None = None) -> AssetInfo:
        """Hash a stored object, rejecting missing, unsafe or corrupt objects."""
        with self.open(digest, **({'expected_size': expected_size} if expected_size is not None else {})) as handle:
            return AssetInfo(sha256=digest, size_bytes=os.fstat(handle.fileno()).st_size)

    def size(self, digest: str) -> int:
        """Inspect object size for preflight; use open or verify to trust its bytes."""
        return self.stat(digest).st_size

    def stat(self, digest: str) -> os.stat_result:
        """Inspect the pinned object handle; metadata alone does not verify bytes."""
        _validate_digest(digest)
        with self._root() as root_fd, _directory(root_fd, "objects", private=True) as objects_fd:
            with _directory(objects_fd, digest[:2], private=True) as shard_fd:
                with self._open_object(shard_fd, digest) as handle:
                    return os.fstat(handle.fileno())

    def put(self, source: BinaryIO | bytes, *, max_bytes: int = DEFAULT_MAX_BYTES,
            expected_sha256: str | None = None) -> AssetInfo:
        """Stream, sync and atomically publish bytes without replacing an inode.

        The byte limit is enforced while consuming the stream (at most one
        byte past the limit is requested). Caller-owned streams remain open.
        Deduplication verifies the winner's complete bytes before success.
        An expected digest is checked before any permanent object is linked.
        """
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
            raise AssetError("max_bytes must be a positive integer")
        if expected_sha256 is not None:
            _validate_digest(expected_sha256)
        if isinstance(source, bytes):
            source = io.BytesIO(source)
        if not callable(getattr(source, "read", None)):
            raise AssetError("Asset source must be bytes or a binary reader")
        with self._root() as root_fd, _directory(root_fd, ".staging", private=True) as staging_fd:
            stage_name = f"{uuid.uuid4().hex}.part"
            descriptor = os.open(
                stage_name,
                os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                0o600, dir_fd=staging_fd,
            )
            try:
                try:
                    staged = os.fdopen(descriptor, "wb")
                except BaseException:
                    os.close(descriptor)
                    raise
                with staged:
                    checksum = hashlib.sha256()
                    size = 0
                    while True:
                        requested = min(_CHUNK_BYTES, max_bytes - size + 1)
                        chunk = source.read(requested)
                        if not isinstance(chunk, bytes) or len(chunk) > requested:
                            raise AssetError("Binary reader must return bytes within the requested size")
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > max_bytes:
                            raise AssetTooLargeError(f"Asset exceeds {max_bytes} byte limit")
                        staged.write(chunk)
                        checksum.update(chunk)
                    staged.flush()
                    os.fchmod(staged.fileno(), 0o444)
                    os.fsync(staged.fileno())
                digest = checksum.hexdigest()
                if expected_sha256 is not None and digest != expected_sha256:
                    raise AssetCorruptionError('Incoming asset differs from its expected digest')
                os.fsync(staging_fd)
                with _directory(root_fd, "objects", private=True) as objects_fd:
                    with _directory(objects_fd, digest[:2], create=True, private=True) as shard_fd:
                        try:
                            os.link(
                                stage_name, digest, src_dir_fd=staging_fd,
                                dst_dir_fd=shard_fd, follow_symlinks=False,
                            )
                        except FileExistsError:
                            with self._open_object(shard_fd, digest) as existing:
                                self._verify_handle(existing, digest, expected_size=size)
                                # A concurrent winner might not yet have synced
                                # its publication; sync before our own receipt.
                                os.fsync(existing.fileno())
                        os.fsync(shard_fd)
                return AssetInfo(sha256=digest, size_bytes=size)
            finally:
                # Bounded cleanup: exactly this operation's file, even when
                # publication or durability failed. Crash debris is retained.
                os.unlink(stage_name, dir_fd=staging_fd)
                os.fsync(staging_fd)
