"""Snapshot installed show selections into the existing immutable object store.

This is the station half of delivery preparation, not permission to execute a
mission. Copy outside SQLite, then recheck the selection in the publishing
transaction. Draft project heads and legacy checkout files are not input owners.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import io
import os
from pathlib import Path

from . import custom_show_installation as custom, show_installation as standard
from . import hover_installation as hover
from . import trajectory_installation as trajectory
from .assets import AssetInfo
from .contracts import RevisionConflict, canonical_bytes, revision_number
from .custom_show_schema import MAX_CUSTOM_SHOW_BYTES
from .mission_assets import MissionAsset, MissionAssets, CURRENT_MISSION_ASSETS_VERSION
from .show_artifacts import open_regular
from .show_package_schema import MAX_SHOW_ASSET_BYTES, trajectory_slot
from .station_files import open_directory
from .storage_identity import DirectoryIdentity


def _selections(service):
    return (standard._selection(service.catalog), custom._selection(service.catalog),
            hover.selection(service.catalog), trajectory.selection(service.catalog))


def _selection_digest(stations):
    value = {'mission_assets_version': CURRENT_MISSION_ASSETS_VERSION,
             'selections': [[station.revision, station.current] for station in stations[:2]]}
    if stations[2].revision:
        value['hover'] = [stations[2].revision, stations[2].current]
    if stations[3].revision:
        value['trajectory'] = [stations[3].revision, stations[3].current]
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _require_reviewed_pair(stations):
    if any(not station.revision for station in stations[:2]) and any(station.revision for station in stations[:2]):
        raise RevisionConflict('Review both station show installations before preparing mission delivery.')


def installed_show_selection_digest(service) -> str | None:
    """Cheap pin in the caller's transaction; two unreviewed selections stay fleet-only."""
    with service.catalog._access():
        if not service.catalog._db.in_transaction:
            raise RuntimeError('Installed mission source review requires the catalog transaction')
        stations = _selections(service)
        if all(not station.revision for station in stations):
            return None
        _require_reviewed_pair(stations)
        return _selection_digest(stations)


def _file_version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=8)
def _show_starts(directory, inventory):
    """Like package verification, reuse offsets only while every file identity matches."""
    from src.coordinate_utils import read_trajectory_start
    result = []
    for name, metadata in inventory[1]:
        if not name.startswith('processed/'):
            continue
        slot = trajectory_slot(Path(name).name)
        with standard._open_local(directory, name, metadata) as stream:
            text = io.TextIOWrapper(stream, encoding='utf-8-sig', newline='')
            try:
                north, east = read_trajectory_start(text)
            finally:
                text.detach()
        if north is None or east is None:
            raise ValueError('Installed show has no valid launch position')
        result.append((str(slot), north, east))
    return tuple(result)


@dataclass(frozen=True)
class InstalledShowSnapshot:
    _tokens: tuple[str, ...]
    _encoded_manifest: bytes
    _asset_identity: DirectoryIdentity
    _object_versions: tuple[tuple[str, tuple[int, ...]], ...]
    selection_digest: str

    @property
    def manifest(self) -> MissionAssets:
        return MissionAssets.model_validate_json(self._encoded_manifest)

    def require_current(self, service):
        """The publisher must call this inside its existing catalog transaction."""
        with service.catalog._access():
            if not service.catalog._db.in_transaction:
                raise RuntimeError('Installed show review requires the publishing transaction')
            if (tuple(station.token() for station in _selections(service)) != self._tokens
                    or service.assets._identity != self._asset_identity):
                raise RevisionConflict('Station show installation changed. Review its current selection.')
            service.assets.require_storage_current()
            for checksum, version in self._object_versions:
                if _file_version(service.assets.stat(checksum)) != version:
                    raise RevisionConflict('Mission object changed after verification. Review its current bytes.')


def _copy(service, directory, relative, checksum, limit):
    path = Path(directory) / relative
    with open_directory(path.parent) as parent, open_regular(path.name, dir_fd=parent) as (stream, size):
        if not 0 < size <= limit:
            raise ValueError('Installed mission CSV exceeds its supported size')
        try:
            with service.assets.open(checksum, expected_size=size) as cached:
                return AssetInfo(checksum, size), _file_version(os.fstat(cached.fileno()))
        except FileNotFoundError:
            stored = service.assets.put(stream, max_bytes=size, expected_sha256=checksum)
        if stored.sha256 != checksum or stored.size_bytes != size:
            raise ValueError('Installed mission CSV differs from its reviewed package')
    with service.assets.open(checksum, expected_size=size) as cached:
        return stored, _file_version(os.fstat(cached.fileno()))


def snapshot_installed_shows(service, *, hw_id: int, pos_id: int) -> InstalledShowSnapshot:
    """Pin installed show and Hover inputs; trajectory source ownership is separate."""
    revision_number(hw_id)
    revision_number(pos_id)
    with service.catalog._access():
        if service.catalog._db.in_transaction:
            raise RuntimeError('Copy installed mission objects outside the catalog transaction')
        with service.catalog._transaction(write=False):
            stations = _selections(service)
            tokens = tuple(station.token() for station in stations)
    _require_reviewed_pair(stations)
    if all(not station.revision for station in stations):
        raise RevisionConflict('Review the station show installation before preparing mission delivery.')

    assets, versions, starts = {}, {}, {}
    for role, station, relative, selector, limit in (
        ('standard_show', stations[0], f'processed/Drone {pos_id}.csv', pos_id, MAX_SHOW_ASSET_BYTES),
        ('custom_show', stations[1], 'active.csv', None, MAX_CUSTOM_SHOW_BYTES),
    ):
        if not station.revision:
            continue
        module = standard if role == 'standard_show' else custom
        directory = module._verified_directory(service, station.current)
        if role == 'standard_show':
            directory, inventory = directory
            starts = {slot: {'x': north, 'y': east} for slot, north, east in _show_starts(directory, inventory)}
        checksum = station.current.get('files', {}).get(relative)
        if checksum is not None:
            stored, version = _copy(service, directory, relative, checksum, limit)
            versions[checksum] = version
            assets[role] = MissionAsset(sha256=stored.sha256, size_bytes=stored.size_bytes,
                source_revision=hashlib.sha256(canonical_bytes(station.current)).hexdigest(),
                source_generation=station.revision, selector=selector)
    if stations[2].revision:
        descriptor, version = hover.verified_descriptor(service, stations[2])
        assets['hover'] = descriptor
        versions[descriptor.sha256] = version
    if stations[3].revision:
        selected = trajectory.verified_descriptor(service, stations[3], hw_id)
        if selected is not None:
            descriptor, version = selected
            assets['swarm_trajectory'] = descriptor
            versions[descriptor.sha256] = version
    manifest = MissionAssets(version=CURRENT_MISSION_ASSETS_VERSION, assets=assets, show_starts=starts)
    manifest.require_receiver(hw_id=hw_id, pos_id=pos_id)
    selection_digest = _selection_digest(stations)
    result = InstalledShowSnapshot(tokens, canonical_bytes(manifest.model_dump()),
                                   service.assets._identity, tuple(sorted(versions.items())), selection_digest)
    with service.catalog._transaction(write=False):
        result.require_current(service)
    return result
