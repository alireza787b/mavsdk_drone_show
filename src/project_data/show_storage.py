"""Stopped-station maintenance of immutable installed show generations.

The caller must hold the exclusive station storage lease and stop any older
readers that do not participate in that lease. Project objects and legacy show
folders are outside this operation.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat

from . import custom_show_installation as custom
from . import show_installation as skybrush
from .contracts import RevisionConflict
from .runtime_paths import require_owned_directory
from .custom_show_schema import CUSTOM_SHOW_DOMAIN
from .show_package_schema import SHOW_DOMAIN
from .station_files import open_directory, publish_directory


_FORMATS = (("custom", "station-custom-show", custom),
            ("skybrush", "station-skybrush-show", skybrush))
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _mounts():
    # Linux mountinfo includes same-device bind mounts, which st_dev alone misses.
    with open("/proc/self/mountinfo", "rb") as stream:
        escaped = [line.split()[4] for line in stream]
    paths = (re.sub(rb"\\([0-7]{3})", lambda match: bytes([int(match[1], 8)]), path) for path in escaped)
    return tuple(Path(os.fsdecode(path)) for path in paths)


def _require_unmounted(path, mounts):
    if any(mount.is_relative_to(path) for mount in mounts):
        raise ValueError("Show generation contains a mount point")


def _inventory(path, kind):
    if kind == "custom":
        directory, files = custom._inventory(path, managed=True)
        return (("", *directory),), files
    return skybrush._inventory(path, managed=True)


def _known_packages(service, names):
    """Recover the install metadata from history without opening project objects."""
    domains = {CUSTOM_SHOW_DOMAIN: ("custom", custom), SHOW_DOMAIN: ("skybrush", skybrush)}
    packages = {kind: {} for kind in names}
    if not any(names.values()):
        return packages
    rows = service.catalog._db.execute("SELECT * FROM revisions WHERE domain IN (?,?)", tuple(domains))
    for row in rows:
        kind, module = domains[row["domain"]]
        if not names[kind]:
            continue
        record = service.catalog._decode_revision(row)
        service.validate_record(record, verify_assets=False)
        package, _ = module._project_metadata(record)
        generation = module._directory(service, package).name
        if generation in names[kind]:
            packages[kind][generation] = package
    return packages


def _verify_candidate(service, kind, module, path, inventory, known):
    if path.name in known:
        package = known[path.name]
    elif not inventory[1]:
        package = {}
    elif kind == "custom":
        identity = inventory[0][0][1:]
        package, _ = custom._legacy(path, (identity, inventory[1]))
    elif not any(name == skybrush._SOURCE for name, _ in inventory[1]):
        # Legacy capture validates raw/processed slot names and permitted plots
        # before reading any artifact. A source ZIP requires catalog metadata.
        package = skybrush._legacy_package(path, inventory)
    else:
        raise ValueError("No saved show revision identifies this generation")
    if module._directory(service, package) != path:
        raise ValueError("Show generation digest does not match verified package metadata")
    module._verified_directory(service, package)
    if _inventory(path, kind) != inventory:
        raise RevisionConflict("Show generation changed during verification")


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _token_update(token, value):
    token.update(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii"))
    token.update(b"\n")


def _remove(path, kind, inventory):
    _require_unmounted(path, _mounts())
    if _inventory(path, kind) != inventory:
        raise RevisionConflict("Show generation changed since storage review")
    # Move out of the content-addressed namespace before deleting. An interrupted
    # cleanup cannot leave an incomplete package blocking a future installation.
    retired = path.with_name(f".reclaim-{path.name}")
    publish_directory(path, retired)
    directories, files = inventory
    _require_unmounted(retired, _mounts())
    # Remove only the reviewed names from no-follow directory descriptors. A new
    # unexpected file prevents rmdir; it is never recursively removed.
    with open_directory(retired.parent) as parent:
        with open_directory(Path(retired.name), parent=parent) as root:
            for folder, device, inode in reversed(directories):
                with open_directory(Path(folder), parent=root) as descriptor:
                    info = os.fstat(descriptor)
                    if (info.st_dev, info.st_ino) != (device, inode):
                        raise RevisionConflict("Show generation directory changed during reclamation")
                    for name, identity in files:
                        relative = Path(name)
                        if relative.parent != Path(folder):
                            continue
                        info = os.stat(relative.name, dir_fd=descriptor, follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _identity(info) != identity:
                            raise RevisionConflict("Show generation file changed during reclamation")
                        os.unlink(relative.name, dir_fd=descriptor)
                    os.fsync(descriptor)
                owner, entry = (root, folder) if folder else (parent, retired.name)
                info = os.stat(entry, dir_fd=owner, follow_symlinks=False)
                if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != (device, inode):
                    raise RevisionConflict("Show generation directory changed during reclamation")
                os.rmdir(entry, dir_fd=owner)
                os.fsync(owner)


def show_storage(service, *, reclaim=None):
    """Review both format roots or remove exactly the reviewed orphan generations.

    Both retained and reclaimable generations must have verified content and
    matching package metadata from catalog history or verified legacy capture.
    Unrecognized paths, staging debris and interrupted cleanup stay untouched.
    Bytes are the logical sizes of generation files.
    """
    assets = service.assets.root
    mode = assets.parent.name
    catalog = service.catalog
    if (mode not in {"real", "sitl"} or assets != assets.parent / "assets"
            or catalog.path != assets.parent / "projects" / "catalog.sqlite3"):
        raise ValueError("Show storage maintenance requires one mode's station catalog and asset root")
    service.assets.require_storage_current()
    mounts = _mounts()
    sibling = assets.parent.parent / ("sitl" if mode == "real" else "real") / "assets"
    token = hashlib.sha256()
    generations, skipped, candidates = [], [], []
    removed_generations = []
    _token_update(token, (str(assets), mode))
    with catalog._transaction(write=False):
        catalog._require_backup_integrity()
        entries, root_identities = {}, {}
        for kind, folder, _ in _FORMATS:
            root = assets / folder
            if os.path.lexists(root):
                require_owned_directory(root)
                if root.resolve() != root or root in mounts:
                    raise ValueError("Show storage root must be an owned directory without links or mounts")
                try:
                    same_root = root.samefile(sibling / folder)
                except FileNotFoundError:
                    same_root = False
                if same_root:
                    raise ValueError("Both station modes share installed show storage")
                info = root.lstat()
                root_identities[kind] = info.st_dev, info.st_ino
                entries[kind] = sorted(root.iterdir())
            else:
                entries[kind] = []
        packages = _known_packages(service, {kind: {path.name for path in paths if _DIGEST.fullmatch(path.name)}
                                            for kind, paths in entries.items()})
        for kind, folder, module in _FORMATS:
            root = assets / folder
            selection = module._selection(catalog)
            _token_update(token, selection.token())
            retained = {}
            for status, package in (("current", selection.current), ("previous", selection.previous)):
                if package is not None:
                    path = module._directory(service, package)
                    _require_unmounted(path, mounts)
                    module._verified_directory(service, package)
                    retained[path.name] = "current_previous" if path.name in retained else status
            if kind not in root_identities:
                if retained or os.path.lexists(root):
                    raise RevisionConflict("Show generation root changed during review")
                continue
            info = root.lstat()
            if not stat.S_ISDIR(info.st_mode) or (info.st_dev, info.st_ino) != root_identities[kind]:
                raise RevisionConflict("Show generation root changed during review")
            _token_update(token, (kind, root_identities[kind]))
            for path in entries[kind]:
                status = retained.pop(path.name, None)
                try:
                    if not _DIGEST.fullmatch(path.name):
                        raise ValueError("Unrecognized generation name")
                    _require_unmounted(path, mounts)
                    inventory = _inventory(path, kind)
                    if status is None:
                        _verify_candidate(service, kind, module, path, inventory, packages[kind])
                    if os.path.lexists(path.with_name(f".reclaim-{path.name}")) and status is None:
                        raise ValueError("Previous interrupted reclamation exists for this generation")
                except (OSError, ValueError) as exc:
                    if status is not None:
                        raise
                    warning = {"format": kind, "name": path.name, "reason": str(exc)}
                    skipped.append(warning)
                    _token_update(token, warning)
                    continue
                row = {"format": kind, "digest": path.name, "status": status or "reclaimable",
                       "bytes": sum(identity[2] for _, identity in inventory[1])}
                generations.append(row)
                _token_update(token, (row, inventory))
                if status is None:
                    candidates.append((path, kind, inventory, row))
            if retained:
                raise ValueError("Selected show generation disappeared during review")
        review_token = token.hexdigest()
        service.assets.require_storage_current()
        catalog.require_storage_current()
        if reclaim is not None:
            if reclaim != review_token:
                raise RevisionConflict("Show storage changed since review")
            for path, kind, inventory, row in candidates:
                _remove(path, kind, inventory)
                removed_generations.append(row)
    return {"mode": mode, "review_token": review_token, "generations": generations,
            "reclaimable_bytes": sum(row["bytes"] for _, _, _, row in candidates),
            "removed_bytes": sum(row["bytes"] for row in removed_generations),
            "removed_generations": removed_generations, "skipped": skipped}
