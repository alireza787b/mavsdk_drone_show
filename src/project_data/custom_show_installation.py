"""Station-local Custom Show selection.

A directory named by the digest of its complete package metadata is synced
before SQLite can select it. Readers may still hold older paths, so generations
are retained. A stopped station backup includes the catalog and its asset root.
"""
from functools import lru_cache
import hashlib
import io
import json
import math
import os
from pathlib import Path
import stat
import tempfile

from . import workspace
from .contracts import RevisionConflict, canonical_bytes, digest, label
from .custom_show_resources import read_custom_show
from .custom_show_schema import (
    CUSTOM_PREVIEW_NAMES, MAX_CUSTOM_SHOW_BYTES, CustomShowError, custom_source_filename,
    inspect_custom_show_artifact, verify_custom_show_artifacts, verify_custom_show_preview,
)
from .station_show_selection import StationSelection
from .station_files import sync_directory as _sync
from .runtime_paths import require_owned_directory
from .show_artifacts import open_regular, open_verified_asset


_CSV = "active.csv"
_NAMES = (_CSV, *CUSTOM_PREVIEW_NAMES.values())


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _inventory(path, *, managed):
    """Pin all names before reading any bytes, including absent legacy previews."""
    if not path.is_absolute() or path.resolve() != path:
        raise CustomShowError("Custom Show directories must not redirect through symlinks")
    try:
        directory = path.lstat()
    except FileNotFoundError:
        if managed:
            raise
        return None, ()
    if not stat.S_ISDIR(directory.st_mode):
        raise CustomShowError("Expected a Custom Show directory")
    if managed:
        require_owned_directory(path.parent)
        require_owned_directory(path)
        if any(item.name not in _NAMES for item in path.iterdir()):
            raise CustomShowError("Unexpected file in installed Custom Show")
    files = []
    for name in _NAMES:
        try:
            info = (path / name).lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_CUSTOM_SHOW_BYTES:
            raise CustomShowError("Custom Show requires bounded, non-shared regular files")
        if managed and (info.st_uid != os.geteuid() or info.st_mode & 0o222):
            raise CustomShowError("Installed Custom Show files must be owned and read-only")
        files.append((name, (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)))
    if files and files[0][0] != _CSV:
        raise CustomShowError("Custom Show previews are missing their CSV")
    return (directory.st_dev, directory.st_ino), tuple(files)


def _read_file(path):
    with open_regular(path) as (stream, size):
        if not 0 < size <= MAX_CUSTOM_SHOW_BYTES:
            raise CustomShowError("Custom Show file size exceeds its supported bounds")
        data = stream.read(size + 1)
        if len(data) != size:
            raise CustomShowError("Custom Show file changed while reading")
    return data


def _legacy_path(directory):
    path = Path(directory)
    if ".." in path.parts:
        raise CustomShowError("Custom Show paths must not contain parent traversal")
    return path.absolute()


def _legacy(path, identities):
    files = {name: _read_file(path / name) for name, _ in identities[1]}
    if _inventory(path, managed=False) != identities:
        raise RevisionConflict("Station Custom Show changed while reading")
    if not files:
        return {}, files
    summary = inspect_custom_show_artifact(io.BytesIO(files[_CSV]))
    for name, data in files.items():
        if name != _CSV:
            verify_custom_show_preview(io.BytesIO(data))
    package = {"filename": _CSV, "duration_sec": summary["elapsed_duration_sec"],
               "files": {name: _hash(data) for name, data in files.items()}}
    return package, files


def _directory(service, package):
    return service.assets.root / "station-custom-show" / _hash(canonical_bytes(package))


@lru_cache(maxsize=32)
def _verify_files(path, identities, expected):
    actual = {name: _hash(_read_file(path / name)) for name, _ in identities[1]}
    if actual != dict(expected):
        raise CustomShowError("Installed Custom Show differs from its reviewed package")


def _verified_directory(service, package):
    service.assets.require_storage_current()
    path = _directory(service, package)
    identities = _inventory(path, managed=True)
    _verify_files(path, identities, tuple(sorted(package.get("files", {}).items())))
    if _inventory(path, managed=True) != identities:
        raise CustomShowError("Installed Custom Show changed while reading")
    return path


def _publish(service, package, files):
    """Sync every component before its catalog reference can be committed."""
    service.assets.require_storage_current()
    path = _directory(service, package)
    root = path.parent
    root.mkdir(mode=0o700, exist_ok=True)
    require_owned_directory(root)
    _sync(root.parent)
    if not os.path.lexists(path):
        with tempfile.TemporaryDirectory(dir=root, prefix=".stage-") as stage:
            for name, data in files.items():
                with (Path(stage) / name).open("xb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fchmod(stream.fileno(), 0o400)
                    os.fsync(stream.fileno())
            _sync(stage)
            os.rename(stage, path)
    _sync(root)
    _verified_directory(service, package)


def _decode_package(encoded):
    if encoded is None:
        return None
    package = json.loads(encoded)
    if package == {}:  # A captured empty station has its own immutable directory.
        return package
    if not isinstance(package, dict) or set(package) != {"filename", "duration_sec", "files"}:
        raise CustomShowError("Invalid station Custom Show package")
    custom_source_filename(package["filename"])
    duration, files = package["duration_sec"], package["files"]
    if (type(duration) not in (int, float) or not 0 <= duration < math.inf or not isinstance(files, dict)
            or _CSV not in files or files.keys() - set(_NAMES)):
        raise CustomShowError("Invalid station Custom Show metadata")
    for checksum in files.values():
        digest(checksum)
    return package


def _selection(catalog):
    return _Station.load(catalog, "station_custom_show", _decode_package,
                         CustomShowError("Station Custom Show selection is missing"))


def installed_custom_show_dir(service, legacy_dir) -> Path:
    """Resolve the whole station package once per request; old generations remain readable."""
    with service.catalog._transaction(write=False):
        station = _selection(service.catalog)
        if station.revision:
            return _verified_directory(service, station.current)
        return Path(legacy_dir)


def _project_metadata(record):
    data = record["payload"]["data"]
    assets = {_CSV: data["source"], **{a["name"]: a for a in data["previews"].values()}}
    package = {"filename": custom_source_filename(data["filename"]), "duration_sec": data["summary"]["elapsed_duration_sec"],
               "files": {name: asset["sha256"] for name, asset in assets.items()}}
    return package, assets


def _project_package(service, record, *, collect=False):
    if record is None:
        return None, {}
    data = record["payload"]["data"]
    package, assets = _project_metadata(record)
    files = {}
    if collect:
        for name, asset in assets.items():
            with open_verified_asset(service.assets, asset) as stream:
                contents = stream.read(asset["size_bytes"] + 1)
            if _hash(contents) != asset["sha256"] or len(contents) != asset["size_bytes"]:
                raise CustomShowError("Project Custom Show changed while reading")
            files[name] = contents
        by_digest = {asset["sha256"]: files[name] for name, asset in assets.items()}
        verify_custom_show_artifacts(data, lambda asset: io.BytesIO(by_digest[asset["sha256"]]))
    else:
        verify_custom_show_artifacts(data, lambda a: open_verified_asset(service.assets, a))
    return package, files


def _summary(package):
    if not package:
        return None
    return {"filename": package["filename"], "duration_sec": package["duration_sec"], "sha256": package["files"][_CSV]}


class _Station(StationSelection):
    def verify(self, service, legacy_dir):
        if self.previous is not None:
            _verified_directory(service, self.previous)
        if self.revision:
            _verified_directory(service, self.current)
            return {}
        self.current, files = _legacy(_legacy_path(legacy_dir), self.legacy_basis)
        return files

    def review(self, project_id, generation, show_revision, project):
        matches = bool(self.revision and project and project["files"] == self.current.get("files"))
        return self.describe((project_id, generation, show_revision), project, _summary, matches=matches)


def _bases(service, legacy_dir):
    generation, project_id = workspace.selection(service.catalog)
    record = read_custom_show(service, project_id) if project_id else None
    station = _selection(service.catalog)
    if not station.revision:
        station.legacy_basis = _inventory(_legacy_path(legacy_dir), managed=False)
    return (project_id, generation, record["revision"] if record else None), record, station


def review_installation(service, legacy_dir):
    with service.catalog._transaction(write=False):
        head, record, station = _bases(service, legacy_dir)
        project, _ = _project_package(service, record)
        station.verify(service, legacy_dir)
        return station.review(*head, project)


def apply_installation(service, legacy_dir, *, action, project_id, workspace_generation, show_revision,
                       station_revision, actor):
    """Compare both reviewed owners on the same writer connection, then select complete bytes."""
    if action not in {"install", "rollback"}:
        raise ValueError("Unknown Custom Show installation action")
    actor = label(actor, maximum=128)
    catalog = service.catalog
    with catalog._transaction():
        head, record, station = _bases(service, legacy_dir)
        station.check_review(head, project_id=project_id, workspace_generation=workspace_generation,
                             show_revision=show_revision, station_revision=station_revision)
        if action == "install" and record is None:
            raise RevisionConflict("The current project has no saved Custom Show")
        if action == "rollback" and station.previous is None:
            raise RevisionConflict("There is no previous station Custom Show to restore")
        project, project_files = _project_package(service, record, collect=action == "install")
        legacy_files = station.verify(service, legacy_dir)
        review = station.review(*head, project)
        if action == "install":
            if review["matches"]:
                return review
            if station.legacy_basis is not None:
                _publish(service, station.current, legacy_files)
            _publish(service, project, project_files)
            selected, backup = project, station.current
        else:
            selected, backup = station.previous, None
        if station.legacy_basis is not None:
            if station.legacy_basis != _inventory(_legacy_path(legacy_dir), managed=False):
                raise RevisionConflict("Station Custom Show changed since review")
        elif backup is not None:
            _verified_directory(service, backup)
        return station.commit(catalog, "station_custom_show", selected, backup, actor).review(*head, project)


def initialize_empty(service):
    """Publish an explicit empty choice during fresh unpublished station setup only."""
    with service.catalog._transaction(write=False):
        current = _selection(service.catalog)
    if current.revision:
        _verified_directory(service, current.current)
        return current
    _publish(service, {}, {})
    with service.catalog._transaction():
        latest = _selection(service.catalog)
        if latest.token() != current.token():
            raise RevisionConflict("Installed show changed during fresh initialization")
        _verified_directory(service, {})
        return current.commit(service.catalog, "station_custom_show", {}, None, "bootstrap")
