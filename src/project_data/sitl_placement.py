"""Review a managed simulator's physical spawn from installed station data."""

from contextlib import closing, contextmanager
from hashlib import sha256
import io
import json

from multiple_sitl.calculate_spawn_coordinates import calculate_coordinates
from src.coordinate_utils import read_trajectory_start

from . import show_installation as standard
from .active_station import ActiveStationStore
from .assets import AssetStore
from .catalog import ProjectCatalog
from .contracts import RevisionConflict, canonical_bytes
from .resources import _positive_id, native_origin_fields
from .service import ProjectService
from .sitl_spawn import validate_spawn
from .station_files import station_storage_lease


def _pose(code_root, hw_id, pos_id, origin, source, north=0, east=None, **package):
    if origin is None:
        origin = json.loads((code_root / 'data/origin.sitl.default.json').read_text())
    origin = native_origin_fields(origin)
    origin = {key: origin[key] for key in ('lat', 'lon', 'alt', 'alt_source')}
    east = (hw_id - 1) * 10 if east is None else east
    lat, lon = calculate_coordinates(origin['lat'], origin['lon'], north, east)
    pose = dict(source=source, pos_id=pos_id, origin=origin, north=north, east=east,
                latitude=lat, longitude=lon, **package)
    validate_spawn(pose)
    return pose


def _review(pose, *sources):
    return {'pose': pose, 'pin': sha256(canonical_bytes([pose, *sources])).hexdigest()}


@contextmanager
def review_spawn(paths, code_root, hw_id):
    """Keep the verified source snapshot pinned until the caller saves the pose."""
    if paths.mode != 'sitl':
        raise ValueError('SITL spawn placement requires the SITL station data path')
    try:
        paths.mode_root.lstat()
    except FileNotFoundError:
        yield _review(_pose(code_root, hw_id, None, None, 'simulator-starter'))
        try:
            paths.mode_root.lstat()
        except FileNotFoundError:
            return
        raise RevisionConflict('The SITL station was initialized during placement review')

    with station_storage_lease(paths.mode_root):
        station = ActiveStationStore(paths.active_station, 'sitl', read_only=True)
        with station.snapshot(), closing(ProjectCatalog(paths.catalog, read_only=True)) as catalog:
            origin = station.read_origin()
            matches = [row for row in station.read('fleet') if _positive_id(row.get('hw_id')) == hw_id]
            if len(matches) > 1:
                raise ValueError('Duplicate simulator hardware ID in the active station fleet')
            pos_id = _positive_id(matches[0].get('pos_id')) if matches else None
            if pos_id is None:
                yield _review(_pose(code_root, hw_id, None, origin, 'simulator-starter'), origin)
                return

            with catalog._transaction(write=False):
                selected = standard._selection(catalog)
            if not selected.revision:
                raise ValueError('Review the installed standard show before placing this simulator')
            token = selected.token()
            package = selected.current
            with catalog._transaction(write=False):
                if standard._selection(catalog).token() != token:
                    raise RevisionConflict('Installed standard show changed during simulator placement review')
                if package == {}:
                    yield _review(_pose(code_root, hw_id, pos_id, origin, 'empty-standard-show'), origin, token)
                    return
                if not package or origin is None:
                    raise ValueError('The installed standard show requires a valid saved station origin')
                service = ProjectService(catalog, AssetStore(paths.assets, create=False))
                directory, inventory = standard._verified_directory(service, package)
                name = f'processed/Drone {pos_id}.csv'
                metadata = dict(inventory[1]).get(name)
                if metadata is None or name not in package['files']:
                    raise ValueError(f'The installed standard show is missing position {pos_id}')
                with standard._open_local(directory, name, metadata) as stream:
                    text = io.TextIOWrapper(stream, encoding='utf-8-sig', newline='')
                    try:
                        north, east = read_trajectory_start(text)
                    finally:
                        text.detach()
                if north is None or east is None:
                    raise ValueError(f'The installed standard show has no valid spawn offset for position {pos_id}')
                if standard._inventory(directory, managed=True) != inventory:
                    raise RevisionConflict('Installed standard show bytes changed during simulator placement review')
                pose = _pose(code_root, hw_id, pos_id, origin, 'installed-standard-show', north, east,
                             show_revision=selected.revision, show_digest=standard._content_revision(package))
                yield _review(pose, origin, token)
