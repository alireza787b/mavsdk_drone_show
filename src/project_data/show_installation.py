"""Install a reviewed SkyBrush package as one immutable, station-local generation."""
from contextlib import contextmanager
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import tempfile

from . import workspace
from .contracts import RevisionConflict, canonical_bytes, digest, label
from .runtime_paths import require_owned_directory
from .show_artifacts import open_regular, open_verified_asset, verify_show_artifacts, verify_show_outputs
from .show_package_schema import (
    MAX_SHOW_ASSET_BYTES, MAX_SHOW_ASSET_TOTAL_BYTES, MAX_SHOW_METRICS_BYTES, MAX_SHOW_SLOTS,
    SHOW_DOMAIN, ShowPackageError, ShowPackageTooLarge, source_filename, trajectory_slot,
)
from .station_files import open_directory, publish_directory, sync_directory
from .station_show_selection import StationSelection


_TABLE = "station_skybrush_show"
_FOLDERS = {"raw": "skybrush", "processed": "processed", "plots": "plots"}
_METRICS = "comprehensive_metrics.json"
_SOURCE = "source.zip"
_CHUNK = 1024 * 1024


class IncompleteStationShow(ShowPackageError):
    """The legacy station files need repair before making a rollback copy."""


def _decode(encoded):
    if encoded is None:
        return None
    package = json.loads(encoded)
    if package == {}:
        return package
    fields = {"filename", "drone_count", "duration_ms", "max_altitude", "files"}
    if not isinstance(package, dict) or set(package) != fields:
        raise ShowPackageError("Invalid station SkyBrush package")
    filename, files = package["filename"], package["files"]
    if (not isinstance(files, dict) or not files or (_SOURCE in files) != (filename is not None)
            or type(package["drone_count"]) is not int or not 1 <= package["drone_count"] <= MAX_SHOW_SLOTS
            or any(type(value) not in (int, float) or not 0 <= value < math.inf
                   for value in (package["duration_ms"], package["max_altitude"]))):
        raise ShowPackageError("Invalid station SkyBrush metadata")
    if filename is not None:
        source_filename(filename)
    for checksum in files.values():
        digest(checksum)
    return package


def _selection(catalog):
    return StationSelection.load(catalog, _TABLE, _decode,
                                 ShowPackageError("Station SkyBrush selection is missing"))


def _content_revision(package):
    return hashlib.sha256(canonical_bytes(package)).hexdigest()


def _directory(service, package):
    return service.assets.root / "station-skybrush-show" / _content_revision(package)


def _file_identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _inventory(path, *, managed):
    """Pin names, file identities and sizes, including optional absent components."""
    if not path.is_absolute() or path.resolve() != path:
        raise ShowPackageError("Station SkyBrush directories must not redirect through symlinks")
    directories, files = [], {}
    total = 0

    def directory(folder):
        location = path / folder
        try:
            info = location.lstat()
        except FileNotFoundError:
            if managed:
                raise ShowPackageError("An installed SkyBrush directory is missing")
            return False
        if not stat.S_ISDIR(info.st_mode):
            raise ShowPackageError("Station SkyBrush paths must be regular directories")
        if managed:
            require_owned_directory(location)
        directories.append((folder, info.st_dev, info.st_ino))
        return True

    def file(relative):
        nonlocal total
        info = (path / relative).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size <= 0:
            raise ShowPackageError("Station SkyBrush artifacts must be nonempty, non-shared regular files")
        if managed and (info.st_uid != os.geteuid() or info.st_mode & 0o222):
            raise ShowPackageError("Installed SkyBrush files must be owned and read-only")
        total += info.st_size
        if (info.st_size > (MAX_SHOW_METRICS_BYTES if relative == _METRICS else MAX_SHOW_ASSET_BYTES)
                or total > MAX_SHOW_ASSET_TOTAL_BYTES):
            raise ShowPackageTooLarge("Station SkyBrush package exceeds its size limit")
        files[relative] = _file_identity(info)

    if not directory(""):
        return (), ()
    if managed:
        require_owned_directory(path.parent)
        with os.scandir(path) as entries:
            if any(entry.name not in {*_FOLDERS.values(), _METRICS, _SOURCE} for entry in entries):
                raise ShowPackageError("Unexpected file in installed SkyBrush package")
    for folder in _FOLDERS.values():
        if not directory(folder):
            continue
        limit = 2 * (MAX_SHOW_SLOTS + 1) if folder == "plots" else MAX_SHOW_SLOTS
        with os.scandir(path / folder) as entries:
            for index, entry in enumerate(entries):
                if index >= limit:
                    raise ShowPackageTooLarge("Too many files in station SkyBrush directory")
                file(f"{folder}/{entry.name}")
    for name in ((_SOURCE, _METRICS) if managed else (_METRICS,)):
        if os.path.lexists(path / name):
            file(name)
    return tuple(directories), tuple(sorted(files.items()))


def _stream_digest(stream, size, target=None):
    checksum = hashlib.sha256()
    remaining = size
    while remaining:
        chunk = stream.read(min(_CHUNK, remaining))
        if not chunk:
            raise ShowPackageError("Station SkyBrush artifact changed size")
        checksum.update(chunk)
        if target is not None:
            target.write(chunk)
        remaining -= len(chunk)
    if stream.read(1):
        raise ShowPackageError("Station SkyBrush artifact grew while being read")
    return checksum.hexdigest()


@contextmanager
def _open_local(root, name, identity):
    path = root / name
    with open_directory(path.parent) as directory, open_regular(path.name, dir_fd=directory) as (stream, _):
        if _file_identity(os.fstat(stream.fileno())) != identity:
            raise ShowPackageError("Station SkyBrush artifact changed while opening")
        yield stream


def _checksums(path, inventory):
    checksums = {}
    for name, metadata in inventory[1]:
        with _open_local(path, name, metadata) as stream:
            checksums[name] = _stream_digest(stream, metadata[2])
    return checksums


def _package(filename, summary, checksums):
    return {"filename": filename, "drone_count": summary["drone_count"], "duration_ms": summary["duration_ms"],
            "max_altitude": summary["max_altitude"], "files": checksums}


@lru_cache(maxsize=4)
def _legacy_package(path, inventory):
    if not inventory[1]:
        return {}
    identities = dict(inventory[1])
    assets = {kind: [{"name": Path(name).name, "path": name} for name in identities
                     if name.startswith(folder + "/")] for kind, folder in _FOLDERS.items()}
    raw_names = {a["name"] for a in assets["raw"]}
    if not raw_names or raw_names != {a["name"] for a in assets["processed"]}:
        raise IncompleteStationShow("Restore matching raw and processed SkyBrush CSVs for every existing station slot, then review again.")
    slots = [trajectory_slot(name) for name in raw_names]
    plots = {"combined_drone_paths"} | {f"drone_{slot}_path" for slot in slots}
    allowed = {stem + suffix for stem in plots for suffix in (".jpg", "_dark.jpg")}
    if any(asset["name"] not in allowed for asset in assets["plots"]):
        raise IncompleteStationShow("Restore station SkyBrush plots matching its existing slots, then review again.")
    assets["metrics"] = {"path": _METRICS} if _METRICS in identities else None
    summary = verify_show_outputs(assets, lambda asset: _open_local(path, asset["path"], identities[asset["path"]]))
    return _package(None, summary, _checksums(path, inventory))


@lru_cache(maxsize=8)
def _check_installed(path, inventory, expected):
    if _checksums(path, inventory) != dict(expected):
        raise ShowPackageError("Installed SkyBrush files differ from their reviewed package")


def _verified_directory(service, package):
    service.assets.require_storage_current()
    path = _directory(service, package)
    inventory = _inventory(path, managed=True)
    _check_installed(path, inventory, tuple(sorted(package.get("files", {}).items())))
    if _inventory(path, managed=True) != inventory:
        raise ShowPackageError("Installed SkyBrush package changed while reading")
    return path, inventory


def _summary(package):
    if not package:
        return None
    return {key: package[key] for key in ("filename", "drone_count", "duration_ms", "max_altitude")} | {
        "sha256": package["files"].get(_SOURCE), "has_metrics": _METRICS in package["files"],
        "content_revision": _content_revision(package),
    }


def installed_show(service, legacy_dir):
    """Resolve the directory and display metadata from one selection, including empty rollbacks."""
    with service.catalog._transaction(write=False):
        station = _selection(service.catalog)
    if not station.revision:
        return Path(legacy_dir), None
    path, _ = _verified_directory(service, station.current)
    service.catalog.require_storage_current()
    return path, _summary(station.current)


def _project_metadata(record):
    data = record["payload"]["data"]
    files = {_SOURCE: data["source"]}
    for kind, folder in _FOLDERS.items():
        files.update((f"{folder}/{asset['name']}", asset) for asset in data[kind])
    if data["metrics"] is not None:
        files[_METRICS] = data["metrics"]
    if sum(asset["size_bytes"] for asset in files.values()) > MAX_SHOW_ASSET_TOTAL_BYTES:
        raise ShowPackageTooLarge("Station SkyBrush package exceeds its size limit")
    checksums = {name: asset["sha256"] for name, asset in files.items()}
    return _package(data["filename"], data["summary"], checksums), files


def _project_package(service, record):
    if record is None:
        return None, {}
    package, files = _project_metadata(record)
    verify_show_artifacts(record["payload"]["data"], lambda asset: open_verified_asset(service.assets, asset))
    return package, files


def _publish(service, package, open_file):
    service.assets.require_storage_current()
    path = _directory(service, package)
    root = path.parent
    root.mkdir(mode=0o700, exist_ok=True)
    require_owned_directory(root)
    sync_directory(root.parent)
    if not os.path.lexists(path):
        with tempfile.TemporaryDirectory(dir=root, prefix=".stage-") as staging:
            stage = Path(staging)
            for folder in _FOLDERS.values():
                (stage / folder).mkdir(mode=0o700)
            for name, expected in package.get("files", {}).items():
                with open_file(name) as source, (stage / name).open("xb") as target:
                    size = os.fstat(source.fileno()).st_size
                    if not 0 < size <= MAX_SHOW_ASSET_BYTES or _stream_digest(source, size, target) != expected:
                        raise ShowPackageError("Station SkyBrush artifact changed before installation")
                    target.flush()
                    os.fchmod(target.fileno(), 0o400)
                    os.fsync(target.fileno())
            for folder in _FOLDERS.values():
                sync_directory(stage / folder)
            sync_directory(stage)
            try:
                publish_directory(stage, path)
            except FileExistsError:
                # A concurrent installer may have published the same immutable bytes.
                pass
    sync_directory(root)
    return _verified_directory(service, package)


def _bases(service, legacy_dir):
    catalog = service.catalog
    with catalog._transaction(write=False):
        generation, project_id = workspace.selection(catalog)
        record = catalog.get_current(project_id, SHOW_DOMAIN) if project_id else None
        station = _selection(catalog)
    if record:
        service.validate_record(record, verify_assets=False)
    if not station.revision:
        station.legacy_basis = _inventory(legacy_dir, managed=False)
    return (project_id, generation, record["revision"] if record else None), record, station


def _check_legacy(station, path):
    if station.legacy_basis != _inventory(path, managed=False):
        raise RevisionConflict("Station SkyBrush files changed since review")


def _verify_station(service, station, legacy_dir):
    verified = []
    if station.previous is not None:
        verified.append(_verified_directory(service, station.previous))
    if station.revision:
        verified.append(_verified_directory(service, station.current))
    else:
        station.current = _legacy_package(legacy_dir, station.legacy_basis)
        _check_legacy(station, legacy_dir)
    return verified


def _check_snapshot(service, head, station, path, verified):
    # Only identities, generation and revision numbers are compared under the catalog lock.
    catalog = service.catalog
    project_id, generation, revision = head
    row = catalog._db.execute("""SELECT revision FROM current_revisions
        WHERE project_id=? AND domain=? AND resource_id='default'""", (project_id, SHOW_DOMAIN)).fetchone()
    latest = _selection(catalog)
    if (workspace.selection(catalog) != (generation, project_id) or (row[0] if row else None) != revision
            or latest.scope != station.scope or latest.revision != station.revision or latest.previous != station.previous
            or (station.revision and latest.current != station.current)):
        raise RevisionConflict("Station project or SkyBrush show changed since review")
    service.assets.require_storage_current()
    for directory, inventory in verified:
        if _inventory(directory, managed=True) != inventory:
            raise ShowPackageError("Installed SkyBrush package changed before selection")
    if station.legacy_basis is not None:
        _check_legacy(station, path)


def _describe(station, head, project):
    matches = bool(station.revision and project and station.current == project)
    return station.describe(head, project, _summary, matches=matches)


def review_installation(service, legacy_dir):
    path = Path(legacy_dir).absolute()
    head, record, station = _bases(service, path)
    project, _ = _project_package(service, record)
    verified = _verify_station(service, station, path)
    with service.catalog._transaction(write=False):
        _check_snapshot(service, head, station, path, verified)
    return _describe(station, head, project)


def apply_installation(service, legacy_dir, *, action, project_id, workspace_generation, show_revision,
                       station_revision, actor):
    if action not in {"install", "rollback"}:
        raise ValueError("Unknown SkyBrush installation action")
    actor = label(actor, maximum=128)
    path = Path(legacy_dir).absolute()
    catalog = service.catalog
    head, record, station = _bases(service, path)
    station.check_review(head, project_id=project_id, workspace_generation=workspace_generation,
                         show_revision=show_revision, station_revision=station_revision)
    if action == "install" and record is None:
        raise RevisionConflict("The current project has no saved SkyBrush show")
    if action == "rollback" and station.previous is None:
        raise RevisionConflict("There is no previous station SkyBrush show to restore")
    project, assets = _project_package(service, record)
    verified = _verify_station(service, station, path)
    if action == "install":
        selected, previous = project, station.current
        if not station.revision or project != station.current:
            if station.legacy_basis is not None:
                identities = dict(station.legacy_basis[1])
                verified.append(_publish(service, station.current, lambda name: _open_local(path, name, identities[name])))
            verified.append(_publish(service, project, lambda name: open_verified_asset(service.assets, assets[name])))
    else:
        selected, previous = station.previous, None
    with catalog._transaction():
        _check_snapshot(service, head, station, path, verified)
        if action == "rollback" or not station.revision or selected != station.current:
            station = station.commit(catalog, _TABLE, selected, previous, actor)
    return _describe(station, head, project)


def initialize_empty(service):
    """Publish an explicit empty choice during fresh unpublished station setup only."""
    with service.catalog._transaction(write=False):
        current = _selection(service.catalog)
    if current.revision:
        _verified_directory(service, current.current)
        return current
    _publish(service, {}, lambda _: None)
    with service.catalog._transaction():
        latest = _selection(service.catalog)
        if latest.token() != current.token():
            raise RevisionConflict("Installed show changed during fresh initialization")
        _verified_directory(service, {})
        return current.commit(service.catalog, "station_skybrush_show", {}, None, "bootstrap")
