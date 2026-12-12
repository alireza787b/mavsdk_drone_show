"""Isolated filesystem contracts; no runtime, Docker or aircraft discovery."""

import hashlib
import io
import os
import stat
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from threading import Barrier

import pytest

from src.project_data.assets import (
    DEFAULT_MAX_BYTES,
    AssetCorruptionError,
    AssetError,
    AssetInfo,
    AssetStore,
    AssetTooLargeError,
)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _object_path(store, digest):
    return store.root / "objects" / digest[:2] / digest


def _staging(store):
    return list((store.root / ".staging").iterdir())


def test_roundtrip_empty_and_binary_bytes_and_frozen_info(tmp_path):
    store = AssetStore(tmp_path / "assets")
    assert DEFAULT_MAX_BYTES == 256 * 1024 * 1024
    for data in (b"", b"\x00\xffbinary\n"):
        info = store.put(data)
        assert info == AssetInfo(sha256=_digest(data), size_bytes=len(data))
        assert store.verify(info.sha256) == info
        with store.open(info.sha256) as handle:
            assert handle.tell() == 0
            assert handle.read() == data
        assert stat.S_IMODE(_object_path(store, info.sha256).stat().st_mode) == 0o444
        with pytest.raises(FrozenInstanceError):
            info.size_bytes = 42
    assert not _staging(store)


def test_dedup_preserves_existing_inode_and_caller_stream(tmp_path):
    store = AssetStore(tmp_path / "assets")
    info = store.put(b"same object")
    path = _object_path(store, info.sha256)
    before = path.stat()
    stream = io.BytesIO(b"same object")
    assert store.put(stream) == info
    assert not stream.closed
    assert path.stat().st_ino == before.st_ino
    assert path.stat().st_mtime_ns == before.st_mtime_ns
    assert not _staging(store)


class BoundedReader:
    def __init__(self, size):
        self.remaining = size
        self.consumed = 0
        self.requests = []

    def read(self, size):
        assert 0 < size <= 1024 * 1024
        self.requests.append(size)
        chunk = b"a" * min(size, self.remaining)
        self.remaining -= len(chunk)
        self.consumed += len(chunk)
        return chunk


def test_streaming_never_requests_unbounded_read(tmp_path):
    store = AssetStore(tmp_path / "assets")
    size = 3 * 1024 * 1024 + 15
    reader = BoundedReader(size)
    info = store.put(reader, max_bytes=size)
    checksum = hashlib.sha256()
    for _ in range(3):
        checksum.update(b"a" * (1024 * 1024))
    checksum.update(b"a" * 15)
    assert info == AssetInfo(checksum.hexdigest(), size)
    assert len(reader.requests) >= 4
    assert not _staging(store)


def test_limit_is_checked_during_stream_and_consumes_at_most_one_extra_byte(tmp_path):
    store = AssetStore(tmp_path / "assets")
    reader = BoundedReader(100_000)
    with pytest.raises(AssetTooLargeError):
        store.put(reader, max_bytes=10)
    assert reader.consumed == 11
    assert not list((store.root / "objects").rglob("*"))
    assert not _staging(store)
    assert store.put(b"ten bytes!", max_bytes=10).size_bytes == 10


@pytest.mark.parametrize("limit", [0, -1, True, False, 1.5, "10", None])
def test_invalid_limits_do_not_create_staging_files(tmp_path, limit):
    store = AssetStore(tmp_path / "assets")
    with pytest.raises(AssetError, match="positive integer"):
        store.put(b"", max_bytes=limit)
    assert not _staging(store)


@pytest.mark.parametrize("source", [None, "text", 17, io.StringIO("text")])
def test_invalid_source_rejected_and_cleaned(tmp_path, source):
    store = AssetStore(tmp_path / "assets")
    with pytest.raises(AssetError):
        store.put(source)
    assert not _staging(store)


def test_reader_cannot_exceed_requested_chunk(tmp_path):
    class InvalidReader:
        def read(self, size):
            return b"x" * (size + 1)

    store = AssetStore(tmp_path / "assets")
    with pytest.raises(AssetError, match="requested size"):
        store.put(InvalidReader(), max_bytes=10)
    assert not _staging(store)


def test_source_failure_cleans_only_own_stage_and_preserves_other_work(tmp_path):
    class BrokenReader:
        def __init__(self):
            self.calls = 0

        def read(self, size):
            self.calls += 1
            if self.calls == 1:
                return b"partial content"
            raise OSError("injected source failure")

    store = AssetStore(tmp_path / "assets")
    unrelated = store.root / ".staging" / "other-writer.part"
    unrelated.write_bytes(b"retained")
    with pytest.raises(OSError, match="source failure"):
        store.put(BrokenReader())
    store.put(b"another object")
    assert _staging(store) == [unrelated]
    assert unrelated.read_bytes() == b"retained"


@pytest.mark.parametrize("digest", ["", "a" * 63, "a" * 65, "A" * 64, "g" * 64,
                                   "../" + "a" * 64, "/" + "a" * 64, "a" * 64 + "\n", None])
def test_invalid_digest_is_rejected_before_filesystem_access(tmp_path, digest):
    store = AssetStore(tmp_path / "assets")
    for operation in (store.open, store.verify):
        with pytest.raises(AssetError, match="lowercase hexadecimal"):
            operation(digest)


def test_missing_object_does_not_create_a_shard(tmp_path):
    store = AssetStore(tmp_path / "assets")
    with pytest.raises(FileNotFoundError):
        store.verify("1" * 64)
    assert not list((store.root / "objects").iterdir())


def test_corrupt_object_rejected_on_read_verify_and_dedup_without_overwrite(tmp_path):
    store = AssetStore(tmp_path / "assets")
    data = b"original"
    info = store.put(data)
    path = _object_path(store, info.sha256)
    path.chmod(0o600)
    path.write_bytes(b"modified")
    inode = path.stat().st_ino
    for operation in (lambda: store.open(info.sha256), lambda: store.verify(info.sha256),
                      lambda: store.put(data)):
        with pytest.raises(AssetCorruptionError):
            operation()
    assert path.read_bytes() == b"modified"
    assert path.stat().st_ino == inode
    assert not _staging(store)


def test_dedup_rejects_oversized_winner_before_reading(tmp_path, monkeypatch):
    store = AssetStore(tmp_path / 'assets')
    data = b'bounded duplicate'
    info = store.put(data)
    path = _object_path(store, info.sha256)
    path.chmod(0o600)
    with path.open('wb') as stream:
        stream.truncate(4 * 1024 * 1024)
    opened = store._open_object
    reads = []
    class Observed:
        def __init__(self, stream):
            self.stream = stream
        def __enter__(self):
            return self
        def __exit__(self, *_):
            self.stream.close()
        def fileno(self):
            return self.stream.fileno()
        def read(self, size):
            reads.append(size)
            return self.stream.read(size)
        def seek(self, offset):
            return self.stream.seek(offset)
    monkeypatch.setattr(store, '_open_object', lambda *args: Observed(opened(*args)))
    with pytest.raises(AssetCorruptionError):
        store.put(data)
    assert reads == []
    assert not _staging(store)


def test_expected_digest_is_checked_before_publication_and_keeps_caller_stream(tmp_path):
    store = AssetStore(tmp_path / 'assets')
    incoming = io.BytesIO(b'changed source')
    expected = _digest(b'reviewed source')
    with pytest.raises(AssetCorruptionError, match='expected digest'):
        store.put(incoming, expected_sha256=expected)
    assert not incoming.closed
    assert not list((store.root / 'objects').glob('*/*'))
    assert not _staging(store)
    accepted = store.put(b'reviewed source', expected_sha256=expected)
    assert accepted.sha256 == expected
    assert store.verify(expected) == accepted


@pytest.mark.parametrize("kind", ["symlink", "directory", "fifo"])
def test_unsafe_object_rejected_without_following_or_blocking(tmp_path, kind):
    store = AssetStore(tmp_path / "assets")
    data = b"safe data"
    digest = _digest(data)
    path = _object_path(store, digest)
    path.parent.mkdir()
    external = tmp_path / "external"
    external.write_bytes(data)
    if kind == "symlink":
        path.symlink_to(external)
    elif kind == "directory":
        path.mkdir()
    else:
        os.mkfifo(path)
    for operation in (lambda: store.open(digest), lambda: store.put(data)):
        with pytest.raises((AssetError, OSError)):
            operation()
    assert external.read_bytes() == data
    assert not _staging(store)


def test_symlink_root_or_ancestor_and_parent_traversal_rejected(tmp_path):
    external = tmp_path / "external"
    external.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(external, target_is_directory=True)
    for root in (alias, alias / "nested", tmp_path / ".." / "unsafe"):
        with pytest.raises((AssetError, OSError)):
            AssetStore(root)
    assert not list(external.iterdir())


@pytest.mark.parametrize("component", ["objects", ".staging", "shard"])
def test_symlink_store_components_rejected_even_after_construction(tmp_path, component):
    store = AssetStore(tmp_path / "assets")
    data = b"content"
    external = tmp_path / "external"
    external.mkdir()
    if component == "shard":
        path = store.root / "objects" / _digest(data)[:2]
    else:
        path = store.root / component
        path.rmdir()
    path.symlink_to(external, target_is_directory=True)
    with pytest.raises((AssetError, OSError)):
        store.put(data)
    assert not list(external.iterdir())


def test_existing_unsafe_directory_permissions_rejected_not_silently_chmodded(tmp_path):
    root = tmp_path / "assets"
    root.mkdir(mode=0o700)
    root.chmod(0o777)
    with pytest.raises(AssetError, match="service-owned"):
        AssetStore(root)
    assert stat.S_IMODE(root.stat().st_mode) == 0o777


@pytest.mark.parametrize("kind", ["object", "directory"])
def test_prepublication_fsync_failure_propagates_and_cleans_stage(tmp_path, monkeypatch, kind):
    store = AssetStore(tmp_path / "assets")
    real_fsync = os.fsync
    failed = False

    def fail_once(descriptor):
        nonlocal failed
        regular = stat.S_ISREG(os.fstat(descriptor).st_mode)
        if not failed and regular == (kind == "object"):
            failed = True
            raise OSError("injected fsync failure")
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", fail_once)
    with pytest.raises(OSError, match="fsync failure"):
        store.put(b"unpublished")
    assert failed
    assert not _object_path(store, _digest(b"unpublished")).exists()
    assert not _staging(store)


def test_publication_failure_propagates_without_object_or_staging(tmp_path, monkeypatch):
    store = AssetStore(tmp_path / "assets")

    def fail_link(*args, **kwargs):
        raise OSError("injected publication failure")

    monkeypatch.setattr(os, "link", fail_link)
    with pytest.raises(OSError, match="publication failure"):
        store.put(b"unpublished")
    assert not _object_path(store, _digest(b"unpublished")).exists()
    assert not _staging(store)


def test_postpublication_fsync_failure_has_no_false_receipt_and_preserves_complete_object(
    tmp_path, monkeypatch,
):
    store = AssetStore(tmp_path / "assets")
    real_link, real_fsync = os.link, os.fsync
    published = False
    failed = False

    def record_link(*args, **kwargs):
        nonlocal published
        real_link(*args, **kwargs)
        published = True

    def fail_after_publication(descriptor):
        nonlocal failed
        if published and not failed:
            failed = True
            raise OSError("injected publication sync failure")
        real_fsync(descriptor)

    monkeypatch.setattr(os, "link", record_link)
    monkeypatch.setattr(os, "fsync", fail_after_publication)
    with pytest.raises(OSError, match="publication sync failure"):
        store.put(b"complete")
    assert store.verify(_digest(b"complete")).size_bytes == 8
    assert store.put(b"complete").sha256 == _digest(b"complete")
    assert not _staging(store)


def test_constructor_directory_fsync_errors_are_not_ignored(tmp_path, monkeypatch):
    def fail_sync(descriptor):
        raise OSError("directory fsync unsupported")

    monkeypatch.setattr(os, "fsync", fail_sync)
    with pytest.raises(OSError, match="fsync unsupported"):
        AssetStore(tmp_path / "assets")


def test_object_and_parent_directories_synced_before_and_after_publication(tmp_path, monkeypatch):
    store = AssetStore(tmp_path / "assets")
    real_fsync, real_link = os.fsync, os.link
    events = []

    def record_sync(descriptor):
        metadata = os.fstat(descriptor)
        events.append(("sync", metadata.st_ino))
        real_fsync(descriptor)

    def record_link(*args, **kwargs):
        events.append(("publish", None))
        real_link(*args, **kwargs)

    monkeypatch.setattr(os, "fsync", record_sync)
    monkeypatch.setattr(os, "link", record_link)
    info = store.put(b"durable")
    boundary = events.index(("publish", None))
    object_path = _object_path(store, info.sha256)
    assert ("sync", object_path.stat().st_ino) in events[:boundary]
    for directory in (store.root / ".staging", object_path.parent, store.root / "objects"):
        assert ("sync", directory.stat().st_ino) in events[:boundary]
    for directory in (store.root / ".staging", object_path.parent):
        assert ("sync", directory.stat().st_ino) in events[boundary + 1:]


def test_concurrent_identical_writers_share_one_object_and_clean_own_stages(tmp_path):
    store = AssetStore(tmp_path / "assets")
    data = b"concurrent-content" * 100_000
    gate = Barrier(8)

    class ConcurrentReader(io.BytesIO):
        def __init__(self):
            super().__init__(data)
            self.first = True

        def read(self, size):
            if self.first:
                self.first = False
                gate.wait(timeout=10)
            return super().read(size)

    def write(_):
        return AssetStore(store.root).put(ConcurrentReader())

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(write, range(8)))
    assert results == [AssetInfo(_digest(data), len(data))] * 8
    assert store.verify(results[0].sha256) == results[0]
    assert [path.name for path in (store.root / "objects").rglob("*") if path.is_file()] == [
        results[0].sha256,
    ]
    assert not _staging(store)


def test_verified_open_rechecks_root_after_hash(tmp_path, monkeypatch):
    store = AssetStore(tmp_path / 'assets')
    info = store.put(b'pinned content')
    verify = store._verify_handle
    handles = []
    def replace(handle, *args):
        handles.append(handle)
        verify(handle, *args)
        store.root.rename(tmp_path / 'retired-assets')
        AssetStore(store.root)
    monkeypatch.setattr(store, '_verify_handle', replace)
    with pytest.raises(AssetError):
        store.open(info.sha256)
    assert handles[0].closed
