"""Protected station recovery mailbox and streamed archive format.

The HTTP owner may stage encrypted bytes and requests. Only the installed
systemd owner opens plaintext archives and selects replacement files.
"""
from __future__ import annotations

from contextlib import contextmanager, closing
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import subprocess
import tarfile
import tempfile
import time
from uuid import UUID, uuid4

from .station_files import sync_directory

MAX_ARCHIVE_BYTES = 64 * 1024**3
MAX_MANIFEST_BYTES = 16 * 1024**2
MANIFEST_VERSION = 2
INSTALLED_BUNDLE = Path("/usr/local/lib/mds/station-recovery")
BUNDLE_LEAVES = "tools/station_recovery_bundle.txt"
BUNDLE_RECEIPT = "bundle.sha256"
_RECEIPT_BYTES = 16 * 1024
_RECIPIENT = re.compile(r"age1[0-9a-z]{58}")
_IDENTITY = re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{58}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMPONENT = re.compile(r"[a-z][a-z0-9_]{0,40}")


class RecoveryError(ValueError):
    """An operator-visible validation failure, with no tool stderr or secret."""


def bundle_leaves(code):
    return (code / BUNDLE_LEAVES).read_text().splitlines()


def bundle_fingerprint(code):
    leaves = {name: digest_file(code / name) for name in bundle_leaves(code)}
    return hashlib.sha256(json.dumps(leaves, sort_keys=True).encode()).hexdigest()


def installed_bundle_matches(expected):
    receipt = INSTALLED_BUNDLE / BUNDLE_RECEIPT
    try:
        info = receipt.lstat()
        if info.st_uid != 0 or info.st_mode & 0o022 or not stat.S_ISREG(info.st_mode):
            return False
        with receipt.open("rb") as stream:
            return stream.read(66) == (expected + "\n").encode("ascii")
    except OSError:
        return False


def operation_id(value):
    try:
        if str(UUID(value)) == value:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise RecoveryError("Invalid station recovery request.")


def recipient_key(value):
    if not isinstance(value, str) or not _RECIPIENT.fullmatch(value):
        raise RecoveryError("Enter an age public recovery recipient.")
    return value


def private_identity(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise RecoveryError("Enter the age recovery key saved with the backup.")
    lines = [line.strip() for line in value.splitlines() if line.strip() and not line.startswith("#")]
    if len(lines) != 1 or not _IDENTITY.fullmatch(lines[0]):
        raise RecoveryError("Enter the age recovery key saved with the backup.")
    return (lines[0] + "\n").encode()


def archive_digest(value):
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise RecoveryError("Enter the original backup's SHA-256.")
    return value


def identity_digest(value):
    private_identity(value)
    prefix = "# MDS archive SHA256: "
    found = [line[len(prefix):] for line in value.splitlines() if line.startswith(prefix)]
    if len(found) > 1:
        raise RecoveryError("Recovery key contains conflicting archive checksums.")
    return archive_digest(found[0]) if found else None


def digest_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def atomic_bytes(path, value, *, owner=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".recovery-", delete=False) as output:
        staged = Path(output.name)
        try:
            output.write(value)
            if owner is not None and os.geteuid() == 0:
                os.fchown(output.fileno(), *owner)
            output.flush()
            os.fsync(output.fileno())
            os.replace(staged, path)
            sync_directory(path.parent)
        finally:
            staged.unlink(missing_ok=True)


def atomic_json(path, value, *, owner=None):
    atomic_bytes(path, json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(), owner=owner)


def read_json(path, limit=_RECEIPT_BYTES):
    with path.open("rb") as stream:
        return decode_json(stream.read(limit + 1), limit)


def decode_json(value, limit):
    if not value or len(value) > limit:
        raise RecoveryError("Invalid station recovery record.")
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise RecoveryError("Duplicate field in station recovery record.")
        return result
    try:
        data = json.loads(value, object_pairs_hook=pairs)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise RecoveryError("Invalid station recovery record.") from exc
    if not isinstance(data, dict):
        raise RecoveryError("Invalid station recovery record.")
    return data


def spool_for(config):
    target = Path(config).resolve()
    return target.parent / (".station-recovery-" + target.name)


def owner_spool_for(config):
    installation = hashlib.sha256(os.fsencode(Path(config).resolve())).hexdigest()[:20]
    return Path("/var/lib/mds/station-recovery") / installation


class RecoveryMailbox:
    def __init__(self, path, *, uid=None, gid=None, owner_path=None):
        self.path = Path(path)
        self.owner = (os.geteuid() if uid is None else uid, os.getegid() if gid is None else gid)
        self.owner_path = Path(owner_path) if owner_path is not None else self.path.with_name(self.path.name + "-owner")
        self.marker = self.path / "installed"
        self.receipt = self.path / "receipt.json"
        self.queue = self.path / "queued.json"
        self.transaction = self.owner_path / "transaction.json"

    def initialize(self):
        try:
            self.path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        else:
            if os.geteuid() == 0:
                os.chown(self.path, *self.owner)
        if not self._private():
            raise RecoveryError("Station recovery storage permissions are unsafe.")
        self.owner_path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = self.owner_path.lstat()
        if (self.owner_path != self.owner_path.resolve() or not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise RecoveryError("Privileged station recovery storage permissions are unsafe.")
        atomic_bytes(self.marker, b"1\n", owner=self.owner)

    def _private(self):
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return False
        return (self.path == self.path.resolve() and stat.S_ISDIR(info.st_mode)
                and info.st_uid == self.owner[0] and not info.st_mode & 0o077)

    @property
    def available(self):
        return self._private() and self.marker.is_file() and not self.marker.is_symlink()

    @contextmanager
    def locked(self, name="mailbox", *, wait=False):
        if not self.available:
            raise RecoveryError("The installed station recovery helper is unavailable.")
        directory = self.owner_path if name == "worker" else self.path
        fd = os.open(directory / f"{name}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid not in {0, self.owner[0]}:
                raise RecoveryError("Invalid station recovery lock.")
            if name != "worker" and os.geteuid() == 0 and info.st_uid == 0:
                os.fchown(fd, *self.owner)
            fcntl.flock(fd, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
            yield
        except BlockingIOError as exc:
            raise RecoveryError("Station recovery is already busy.") from exc
        finally:
            os.close(fd)

    def state(self, ident=None):
        if not self.available:
            return None
        current = read_json(self.receipt) if self.receipt.exists() else None
        if ident is None or (current and current["id"] == ident):
            return current
        archived = self.path / f"{operation_id(ident)}.receipt.json"
        return read_json(archived) if archived.exists() else None

    def artifact(self, ident):
        return self.path / f"{operation_id(ident)}.tar.age"

    def key(self, ident):
        return self.path / f"{operation_id(ident)}.key"

    def stage(self, ident):
        return self.owner_path / f"{operation_id(ident)}.stage"

    def update(self, phase, **values):
        state = self.state()
        if not state:
            raise RecoveryError("No current station recovery request.")
        state.update(phase=phase, updated_at=time.time_ns() // 1_000_000, **values)
        atomic_json(self.receipt, state, owner=self.owner)
        return state

    def new(self, kind, phase, ident=None):
        ident = operation_id(ident) if ident is not None else str(uuid4())
        previous = self.state(ident)
        if previous:
            if previous["kind"] != kind:
                raise RecoveryError("Recovery request ID is already in use.")
            return previous
        current = self.state()
        if self.queue.exists() or (current and current["phase"] in {"queued", "running", "verified", "uploading", "uploaded"}):
            raise RecoveryError("Finish the current station recovery request.")
        if current:
            atomic_json(self.path / f'{current["id"]}.receipt.json', current, owner=self.owner)
        now = time.time_ns() // 1_000_000
        state = {"id": ident, "kind": kind, "phase": phase, "created_at": now, "updated_at": now}
        atomic_json(self.receipt, state, owner=self.owner)
        return state

    def enqueue(self, ident, action, **values):
        current = self.state()
        if current is None or current["id"] != operation_id(ident):
            raise RecoveryError("Station recovery request changed.")
        if self.queue.exists():
            raise RecoveryError("Station recovery work is already queued.")
        atomic_json(self.queue, {"id": ident, "action": action, **values}, owner=self.owner)
        return self.update("queued", action=action, detail=None)


@dataclass(frozen=True)
class InventoryItem:
    name: str
    label: str
    path: Path
    required: bool = True

    def view(self):
        try:
            info = self.path.lstat()
            state = "included" if (self.path == self.path.resolve() and
                (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode))) else "unsupported"
        except FileNotFoundError:
            state = "missing" if self.required else "not_created"
        except OSError:
            state = "unavailable"
        return {"name": self.name, "label": self.label, "path": str(self.path), "state": state}


def inventory_roots(items, *, capture):
    """Coalesce ownership groups without duplicating nested paths in a snapshot."""
    roots = {}
    locations = {}
    for item in sorted(items, key=lambda group: (len(group.path.parts), group.name)):
        if not _COMPONENT.fullmatch(item.name) or item.name in locations:
            raise RecoveryError("Invalid recovery inventory group.")
        path = item.path
        if not path.is_absolute() or path == Path(path.anchor) or path != path.resolve():
            raise RecoveryError(f"Recovery location is not a dedicated path: {item.label}.")
        state = item.view()["state"]
        if state not in {"included", "not_created", "missing"} or (
                capture and state == "missing"):
            raise RecoveryError(f"Check the recovery location and permissions: {item.label}.")
        container = next((name for name, existing in roots.items() if path.is_relative_to(existing)), None)
        if container is None:
            container = item.name
            roots[container] = path
        locations[item.name] = {"root": container, "relative": path.relative_to(roots[container]).as_posix()}
    return roots, locations


def _entry(path, *, uid, gid):
    info = path.lstat()
    if stat.S_ISDIR(info.st_mode):
        kind, size, digest = "directory", 0, None
    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
        kind, size, digest = "file", info.st_size, digest_file(path)
    else:
        raise RecoveryError("The station contains a linked or special file. Check its recovery inventory.")
    if info.st_uid not in {0, uid} or info.st_gid not in {0, gid}:
        raise RecoveryError("Station recovery needs an explicit plan for an additional file owner.")
    if os.listxattr(path, follow_symlinks=False):
        raise RecoveryError("Station recovery needs an explicit offline plan for files with ACLs or extended attributes.")
    return {"kind": kind, "size": size, "digest": digest, "mode": stat.S_IMODE(info.st_mode) & 0o777,
            "uid": info.st_uid, "gid": info.st_gid}


def _tree(path):
    yield path
    if path.is_dir() and not path.is_symlink():
        for child in sorted(path.iterdir()):
            yield from _tree(child)


def check_capture_space(roots, scratch, mailbox):
    # Reserve room for a full copy when reflinks are unavailable, plus tar/age overhead.
    copied = 0
    archive = MAX_MANIFEST_BYTES + 10240
    for root in roots.values():
        if not root.exists():
            continue
        for member in _tree(root):
            info = member.lstat()
            size = info.st_size if stat.S_ISREG(info.st_mode) else 0
            copied += size + 4096
            archive += size + 4096
    if (shutil.disk_usage(scratch).free < copied + archive
            or scratch.stat().st_dev != mailbox.stat().st_dev and shutil.disk_usage(mailbox).free < archive):
        raise RecoveryError("There is insufficient free space for the stopped snapshot and encrypted backup.")


def build_manifest(items, *, uid, gid, software, source_mode, external, snapshot=None):
    roots, locations = inventory_roots(items, capture=True)
    if snapshot is not None:
        roots = {name: snapshot / name for name in roots}
    records = {}
    total = 0
    for name, root in roots.items():
        if not root.exists():
            continue
        for path in _tree(root):
            relative = PurePosixPath(name) / path.relative_to(root).as_posix()
            entry = _entry(path, uid=uid, gid=gid)
            records[relative.as_posix()] = entry
            total += entry["size"]
            if total > MAX_ARCHIVE_BYTES:
                raise RecoveryError("Station recovery exceeds the installed backup size limit.")
    manifest = {"version": MANIFEST_VERSION, "software": software, "source_mode": source_mode,
                "uid": uid, "gid": gid, "locations": locations,
                "paths": {item.name: str(item.path) for item in items}, "external": external,
                "total_bytes": total, "entries": records}
    verify_manifest(manifest, locations, expected_software=software)
    validate_sqlite(roots)
    return manifest, roots


def validate_sqlite(roots):
    for root in roots.values():
        if not root.exists():
            continue
        for path in _tree(root):
            if path.suffix not in {".sqlite", ".sqlite3", ".db"} or not path.is_file():
                continue
            with path.open("rb") as stream:
                header = stream.read(16)
            if header != b"SQLite format 3\x00":
                if path.suffix != ".db" or header:
                    raise RecoveryError("Station recovery found an unreadable database.")
                continue
            sidecars = [path.with_name(path.name + suffix) for suffix in ("-wal", "-journal")
                        if path.with_name(path.name + suffix).is_file()]
            if sidecars:
                # SQLite may create or change SHM and recover a journal. Do
                # that on a disposable copy, never on a verified staged file.
                with tempfile.TemporaryDirectory(prefix="mds-recovery-sqlite-") as directory:
                    copy = Path(directory) / path.name
                    for part in (path, *sidecars):
                        shutil.copyfile(part, copy.with_name(part.name))
                    _database_check(copy, read_only=False)
            else:
                _database_check(path, read_only=True)


def _database_check(path, *, read_only):
    uri = path.as_uri() + ("?mode=ro" if read_only else "?mode=rw")
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise RecoveryError("Station recovery database verification failed.")


def encode_archive(output, manifest, roots, recipient):
    encoded = json.dumps(manifest, separators=(",", ":"), ensure_ascii=True).encode()
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise RecoveryError("Station recovery inventory is too large.")
    if shutil.disk_usage(output.parent).free < manifest["total_bytes"]:
        raise RecoveryError("Insufficient space to capture the station backup.")
    fd, stage_name = tempfile.mkstemp(dir=output.parent, prefix=".archive-", suffix=".tar.age")
    stage = Path(stage_name)
    try:
        with os.fdopen(fd, "wb") as target, subprocess.Popen(
                ["age", "--encrypt", "--recipient", recipient_key(recipient)], stdin=subprocess.PIPE,
                stdout=target, stderr=subprocess.DEVNULL) as process:
            import io
            with tarfile.open(fileobj=process.stdin, mode="w|") as archive:
                manifest_info = tarfile.TarInfo("manifest.json")
                manifest_info.size = len(encoded)
                archive.addfile(manifest_info, io.BytesIO(encoded))
                for name, expected in manifest["entries"].items():
                    group, _, relative = name.partition("/")
                    path = roots[group] / relative
                    info = archive.gettarinfo(path, arcname=name)
                    if expected["kind"] == "file":
                        with path.open("rb") as stream:
                            if not info.isfile() or info.size != expected["size"]:
                                raise RecoveryError("Station files changed during the stopped backup.")
                            guarded = _DigestReader(stream)
                            archive.addfile(info, guarded)
                            if guarded.digest.hexdigest() != expected["digest"]:
                                raise RecoveryError("Station files changed during the stopped backup.")
                    elif info.isdir():
                        archive.addfile(info)
                    else:
                        raise RecoveryError("Station files changed during the stopped backup.")
            process.stdin.close()
            if process.wait():
                raise RecoveryError("Could not encrypt the station backup.")
            target.flush()
            os.fsync(target.fileno())
        os.replace(stage, output)
        sync_directory(output.parent)
    finally:
        stage.unlink(missing_ok=True)


class _DigestReader:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def read(self, size):
        value = self.stream.read(size)
        self.digest.update(value)
        return value


def _member_name(value):
    path = PurePosixPath(value)
    if (path.is_absolute() or path.as_posix() != value or not path.parts or ".." in path.parts
            or not _COMPONENT.fullmatch(path.parts[0])):
        raise RecoveryError("Invalid path in the station backup.")
    return path


def verify_manifest(manifest, locations, *, expected_software):
    if manifest.get("version") != MANIFEST_VERSION:
        raise RecoveryError("Unsupported station backup format. Capture a new backup with this station software.")
    if manifest.get("software") != expected_software or manifest.get("locations") != locations:
        raise RecoveryError("Backup software or effective storage layout differs from this installed station.")
    source_mode = manifest.get("source_mode")
    if source_mode not in ("real", "sitl"):
        raise RecoveryError("Station backup has no verified source runtime mode.")
    entries = manifest.get("entries")
    if not isinstance(entries, dict) or type(manifest.get("total_bytes")) is not int:
        raise RecoveryError("Invalid backup file inventory.")
    if not all(type(manifest.get(key)) is int and manifest[key] >= 0 for key in ("uid", "gid")):
        raise RecoveryError("Invalid backup ownership inventory.")
    allowed_roots = {item["root"] for item in locations.values()}
    total = 0
    for name, entry in entries.items():
        path = _member_name(name)
        if path.parts[0] not in allowed_roots or not isinstance(entry, dict):
            raise RecoveryError("Unexpected group in the station backup.")
        if (set(entry) != {"kind", "size", "digest", "mode", "uid", "gid"}
                or type(entry["size"]) is not int or entry["size"] < 0
                or type(entry["mode"]) is not int or not 0 <= entry["mode"] <= 0o777
                or type(entry["uid"]) is not int or entry["uid"] not in (0, manifest["uid"])
                or type(entry["gid"]) is not int or entry["gid"] not in (0, manifest["gid"])):
            raise RecoveryError("Invalid backup file inventory.")
        if entry["kind"] == "file" and isinstance(entry["digest"], str) and _SHA256.fullmatch(entry["digest"]):
            total += entry["size"]
        elif entry != {**entry, "kind": "directory", "size": 0, "digest": None}:
            raise RecoveryError("Unsupported backup file entry.")
        if len(path.parts) > 1 and entries.get(path.parent.as_posix(), {}).get("kind") != "directory":
            raise RecoveryError("Backup inventory has an unlisted parent directory.")
    command_location = locations.get(f"commands_{source_mode}")
    if command_location is None:
        raise RecoveryError("Station backup has no command storage for its source mode.")
    command_db = PurePosixPath(command_location["root"], command_location["relative"], "commands.sqlite3")
    if entries.get(command_db.as_posix(), {}).get("kind") != "file":
        raise RecoveryError("Station backup is missing its source mode command journal.")
    if total != manifest["total_bytes"] or not 0 < total <= MAX_ARCHIVE_BYTES:
        raise RecoveryError("Station backup size inventory does not match.")


def decode_archive(source, expected_digest, identity, stage, *, locations, software):
    if source.stat().st_size > MAX_ARCHIVE_BYTES or digest_file(source) != archive_digest(expected_digest):
        raise RecoveryError("Encrypted backup does not match the trusted source checksum.")
    try:
        with subprocess.Popen(["age", "--decrypt", "--identity", str(identity), str(source)],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                with tarfile.open(fileobj=process.stdout, mode="r|") as tar:
                    first = tar.next()
                    if not first or first.name != "manifest.json" or not first.isfile() or first.size > MAX_MANIFEST_BYTES:
                        raise RecoveryError("Recovery key or protected station backup is invalid.")
                    manifest = decode_json(tar.extractfile(first).read(), MAX_MANIFEST_BYTES)
                    verify_manifest(manifest, locations, expected_software=software)
                    if shutil.disk_usage(stage).free < manifest["total_bytes"]:
                        raise RecoveryError("Insufficient space to verify the protected backup.")
                    remaining = dict(manifest["entries"])
                    while (member := tar.next()) is not None:
                        name = _member_name(member.name).as_posix()
                        expected = remaining.pop(name, None)
                        if expected is None or member.size != expected["size"]:
                            raise RecoveryError("Backup archive differs from its file inventory.")
                        target = stage / name
                        if member.isdir() and expected["kind"] == "directory":
                            target.mkdir(mode=0o700)
                        elif member.isfile() and expected["kind"] == "file":
                            with target.open("xb") as output, tar.extractfile(member) as supplied:
                                shutil.copyfileobj(supplied, output)
                                output.flush()
                                os.fsync(output.fileno())
                            if digest_file(target) != expected["digest"]:
                                raise RecoveryError("Protected backup contains a damaged file.")
                        else:
                            raise RecoveryError("Protected backup contains an unsupported file.")
                    if remaining:
                        raise RecoveryError("A required file is missing from the protected backup.")
                # age verifies the final authenticated chunk after tar's end marker.
                while process.stdout.read(65536):
                    pass
                if process.wait():
                    raise RecoveryError("Recovery key or protected station backup is invalid.")
            except BaseException:
                process.kill()
                raise
    except (OSError, tarfile.TarError) as exc:
        raise RecoveryError("Recovery key or protected station backup could not be verified.") from exc
    validate_sqlite({group: stage / group for group in {value["root"] for value in locations.values()}})
    return manifest
