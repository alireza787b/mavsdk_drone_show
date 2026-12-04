"""Descriptor-pinned POSIX directories for station capture and exclusive publication."""
from contextlib import ExitStack, contextmanager
import ctypes
import fcntl
import os
import stat
from pathlib import Path

from .contracts import MAX_PAYLOAD_BYTES


@contextmanager
def open_directory(path: Path, *, parent=None):
    # All station reads, including the data directory and the caller's root,
    # walk pinned descriptors. Replacing a path with a symlink cannot redirect a read.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    with ExitStack() as stack:
        for component in path.parts:
            parent = os.open(component, flags, dir_fd=parent)
            stack.callback(os.close, parent)
        yield parent


class StationFileIssue(ValueError):
    def __init__(self, state, detail):
        super().__init__(detail)
        self.state = state


def read_station_file(root, relative, *, byte_limit=MAX_PAYLOAD_BYTES, private=False):
    path = Path(relative)
    with open_directory(path.parent, parent=root) as parent:
        with ExitStack() as stack:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=parent)
            stack.callback(os.close, fd)
            before = os.fstat(fd)
            if not stat.S_ISREG(before.st_mode):
                raise StationFileIssue("unsupported", "Only regular station files can be reviewed.")
            if private and (before.st_uid != os.geteuid() or before.st_nlink != 1 or before.st_mode & 0o077):
                raise StationFileIssue("unsupported", "Expected a private service-owned station file.")
            if before.st_size > byte_limit:
                raise StationFileIssue("unsupported", f"File exceeds the {byte_limit}-byte station input limit.")
            with open(fd, "rb", closefd=False) as stream:
                raw = stream.read(byte_limit + 1)
            try:
                after = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            except FileNotFoundError:
                raise StationFileIssue("ambiguous", "File changed during review. Refresh the preview.") from None
            if (len(raw) != before.st_size or before.st_dev != after.st_dev
                    or before.st_ino != after.st_ino or before.st_ctime_ns != after.st_ctime_ns):
                raise StationFileIssue("ambiguous", "File changed during review. Refresh the preview.")
    return raw


def sync_directory(path):
    with open_directory(Path(path)) as directory:
        os.fsync(directory)


@contextmanager
def station_storage_lease(mode_root: Path, *, maintenance: bool = False):
    """Keep installed files available to GCS readers until the process drains."""
    with open_directory(mode_root) as directory:
        lock = fcntl.LOCK_EX if maintenance else fcntl.LOCK_SH
        try:
            fcntl.flock(directory, lock | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(f"Station storage is busy at {mode_root}") from exc
        yield


def publish_directory(stage, target):
    # Linux renameat2(RENAME_NOREPLACE) atomically publishes the complete export
    # and cannot replace even an empty directory created by another exporter.
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        rename = libc.renameat2
    except AttributeError as exc:
        raise OSError("Atomic exclusive directory publication requires renameat2") from exc
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    with open_directory(stage.parent) as source, open_directory(target.parent) as directory:
        if rename(source, os.fsencode(stage.name), directory, os.fsencode(target.name), 1):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), str(target))
        os.fsync(directory)
