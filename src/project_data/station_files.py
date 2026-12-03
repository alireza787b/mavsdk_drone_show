"""Descriptor-pinned POSIX directories for station capture and exclusive publication."""
from contextlib import ExitStack, contextmanager
import ctypes
import fcntl
import os
from pathlib import Path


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
