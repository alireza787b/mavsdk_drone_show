"""One installed Hover CSV per station mode, retained in the station's asset store."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path

from .contracts import RevisionConflict, canonical_bytes, digest, label
from .custom_show_schema import MAX_CUSTOM_SHOW_BYTES, custom_source_filename, inspect_custom_show_artifact
from .mission_assets import MissionAsset
from .show_artifacts import open_regular
from .station_files import open_directory
from .station_show_selection import StationSelection


_TABLE = 'station_hover'
# Both packaged mode fixtures have these exact bytes. Only a fresh initializer uses this file.
_STOCK_PATH = Path(__file__).resolve().parents[2] / 'shapes' / 'hover_test.csv'
STOCK_SHA256 = '103204cefb9de540ce6b3f215436e24b2c3ee46eddb60227c17da4cd34a4ee2c'


def _decode(encoded):
    if encoded is None:
        return None
    record = json.loads(encoded)
    if (type(record) is not dict or set(record) != {'filename', 'sha256', 'size_bytes'}
            or type(record['size_bytes']) is not int or not 0 < record['size_bytes'] <= MAX_CUSTOM_SHOW_BYTES
            or custom_source_filename(record['filename']) != record['filename']
            or canonical_bytes(record).decode() != encoded):
        raise ValueError('Invalid installed Hover record')
    digest(record['sha256'])
    return record


def selection(catalog):
    with catalog._access():
        return StationSelection.load(catalog, _TABLE, _decode, ValueError('Missing station Hover selection'))


def _outside_transaction(service):
    with service.catalog._access():
        if service.catalog._db.in_transaction:
            raise RuntimeError('Verify Hover input outside the catalog transaction')


def _version(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _capture(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts or custom_source_filename(path.name) != path.name:
        raise ValueError('Use an absolute path to the legacy Hover CSV')
    with open_directory(path.parent) as parent, open_regular(path.name, dir_fd=parent) as (source, size):
        if not 0 < size <= MAX_CUSTOM_SHOW_BYTES:
            raise ValueError('Hover CSV exceeds its supported size or is empty')
        identity = _version(os.fstat(source.fileno()))
        raw = source.read(size + 1)
        if len(raw) != size:
            raise RevisionConflict('Hover CSV changed during capture')
    inspect_custom_show_artifact(io.BytesIO(raw))
    source = {'filename': path.name, 'sha256': hashlib.sha256(raw).hexdigest(), 'size_bytes': size}
    return raw, source, identity


def _check_path(path, version):
    with open_directory(path.parent) as parent:
        current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if _version(current) != tuple(version):
            raise RevisionConflict('Hover CSV changed since review')


def _check_selection(catalog, token):
    current = selection(catalog)
    if current.token() != token:
        raise RevisionConflict('Station Hover selection changed since review')
    return current


def _object_version(service, record):
    with service.assets.open(record['sha256'], expected_size=record['size_bytes']) as stream:
        return _version(os.fstat(stream.fileno()))


def _check_object(service, record, version):
    if _version(service.assets.stat(record['sha256'])) != version:
        raise RevisionConflict('Selected Hover object changed after verification')


def _review_fields(station, path, record, identity, token):
    return {'station_revision': token, 'station_scope': hashlib.sha256(canonical_bytes(station.scope)).hexdigest(),
            'source': record, 'path': str(path),
            'source_identity': hashlib.sha256(canonical_bytes(list(identity))).hexdigest()}


def review_import(service, path):
    """Review legacy bytes without changing the catalog or publishing an object."""
    _outside_transaction(service)
    path = Path(path)
    _, record, identity = _capture(path)
    with service.catalog._transaction(write=False):
        _check_path(path, identity)
        station = selection(service.catalog)
        return _review_fields(station, path, record, identity, station.token())


def apply_import(service, path, review, *, actor):
    """Publish exactly the reviewed bytes and retain the prior selection for rollback."""
    _outside_transaction(service)
    actor = label(actor, maximum=128)
    path = Path(path)
    if type(review) is not dict:
        raise ValueError('Expected the complete Hover import review')
    token = digest(review.get('station_revision'))
    current = selection(service.catalog)
    raw, record, identity = _capture(path)
    if canonical_bytes(review) != canonical_bytes(_review_fields(current, path, record, identity, token)):
        raise RevisionConflict('Station or Hover source differs from review')
    if current.current != record:
        if current.token() != token:
            raise RevisionConflict('Station Hover selection changed since review')
        service.assets.put(raw, max_bytes=record['size_bytes'], expected_sha256=record['sha256'])
    version = _object_version(service, record)
    previous = current.current
    previous_version = (_object_version(service, previous)
                        if previous and previous['sha256'] != record['sha256'] else None)
    with service.catalog._transaction():
        latest = selection(service.catalog)
        _check_path(path, identity)
        _check_object(service, record, version)
        if latest.scope == current.scope and latest.current == record:
            return latest  # Reconcile a lost response by reading the current selection.
        if latest.token() != token:
            raise RevisionConflict('Station Hover selection changed since review')
        if previous_version is not None:
            _check_object(service, previous, previous_version)
        return latest.commit(service.catalog, _TABLE, record, latest.current, actor)


def seed_stock(service):
    """Seed an unpublished fresh mode. An existing private selection can never be overwritten."""
    _outside_transaction(service)
    current = selection(service.catalog)
    if current.revision:
        if current.revision == 1 and current.current['sha256'] == STOCK_SHA256:
            verified_descriptor(service, current)
            return current
        raise RevisionConflict('Hover already has an installed selection')
    review = review_import(service, _STOCK_PATH)
    if review['station_revision'] != current.token():
        raise RevisionConflict('Station Hover selection changed before initialization')
    if review['source']['sha256'] != STOCK_SHA256:
        raise ValueError('Stock Hover CSV differs from its release digest')
    return apply_import(service, _STOCK_PATH, review, actor='bootstrap')


def rollback(service, station_revision, *, actor):
    _outside_transaction(service)
    actor = label(actor, maximum=128)
    token = digest(station_revision)
    current = _check_selection(service.catalog, token)
    if current.previous is None:
        raise ValueError('No previous Hover selection to restore')
    version = _object_version(service, current.previous)
    with service.catalog._transaction():
        current = _check_selection(service.catalog, token)
        _check_object(service, current.previous, version)
        return current.commit(service.catalog, _TABLE, current.previous, current.current, actor)


def verified_descriptor(service, station):
    """Return a verified descriptor and object version for the assignment's final cheap recheck."""
    _outside_transaction(service)
    current = _check_selection(service.catalog, station.token())
    if not current.revision:
        raise ValueError('Hover has no installed selection')
    record = current.current
    version = _object_version(service, record)
    with service.catalog._transaction(write=False):
        _check_selection(service.catalog, current.token())
        _check_object(service, record, version)
    return (MissionAsset(sha256=record['sha256'], size_bytes=record['size_bytes'],
                         source_revision=record['sha256'], source_generation=current.revision, selector=None),
            version)
