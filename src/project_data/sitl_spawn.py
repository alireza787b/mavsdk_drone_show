"""Container-side validation of the host's immutable SITL spawn snapshot."""

import math
import os
from pathlib import Path
import re

from multiple_sitl.calculate_spawn_coordinates import calculate_coordinates
from .container_boundary import _binding, _data_root, read_container_host_file


_SOURCES = {'installed-standard-show', 'simulator-starter', 'empty-standard-show'}
_ORIGIN_SOURCES = {'manual', 'drone', 'drone_global_position_msl', 'elevation_api', 'sitl_default'}
_POSE_FIELDS = {'source', 'pos_id', 'origin', 'north', 'east', 'latitude', 'longitude'}


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def validate_spawn(pose):
    if not isinstance(pose, dict) or not isinstance(pose.get('source'), str) or pose['source'] not in _SOURCES:
        raise ValueError('Invalid managed SITL spawn source')
    installed = pose['source'] == 'installed-standard-show'
    fields = _POSE_FIELDS | ({'show_revision', 'show_digest'} if installed else set())
    if set(pose) != fields:
        raise ValueError('Incomplete managed SITL spawn snapshot')
    position = pose['pos_id']
    if (installed or position is not None) and (type(position) is not int or position < 1):
        raise ValueError('Invalid managed SITL spawn position')
    if installed and (type(pose['show_revision']) is not int or pose['show_revision'] < 1
                      or not isinstance(pose['show_digest'], str)
                      or not re.fullmatch(r'[0-9a-f]{64}', pose['show_digest'])):
        raise ValueError('Invalid installed show spawn provenance')
    origin = pose['origin']
    if (not isinstance(origin, dict) or set(origin) != {'lat', 'lon', 'alt', 'alt_source'}
            or not isinstance(origin['alt_source'], str) or origin['alt_source'] not in _ORIGIN_SOURCES
            or not all(_number(origin[key]) for key in ('lat', 'lon', 'alt'))
            or not -90 <= origin['lat'] <= 90 or not -180 <= origin['lon'] <= 180):
        raise ValueError('Invalid managed SITL spawn origin')
    if (not all(_number(pose[key]) for key in ('north', 'east', 'latitude', 'longitude'))
            or not -90 <= pose['latitude'] <= 90 or not -180 <= pose['longitude'] <= 180
            or (pose['latitude'], pose['longitude']) != calculate_coordinates(
                origin['lat'], origin['lon'], pose['north'], pose['east'])):
        raise ValueError('Invalid managed SITL spawn coordinates')


def spawn_record(pose, binding, identity):
    validate_spawn(pose)
    hw_id = identity.get('hw_id')
    if type(hw_id) is not int or hw_id < 1:
        raise ValueError('Invalid managed SITL hardware identity')
    return dict(version=1, mode='sitl', hw_id=hw_id, node_uuid=binding['node_uuid'],
                container_id=binding['container_id'], pose=pose)


def read_spawn(launch_file, identity, data_root):
    root = _data_root(data_root)
    path = Path(launch_file)
    if path.name != 'launch.json' or path.resolve().is_relative_to(root):
        raise ValueError('Expected the managed SITL launch directory outside slot data')
    binding = _binding(read_container_host_file(path), identity, root)
    record = read_container_host_file(path.with_name('spawn.json'))
    expected = spawn_record(record.get('pose'), binding, identity)
    if record != expected or type(record['version']) is not int or type(record['hw_id']) is not int:
        raise ValueError('The spawn snapshot does not match the managed simulator identity')
    return expected['pose']


def main():
    from src.settings.identity import load_node_identity
    try:
        pose = read_spawn(os.environ['MDS_CONTAINER_LAUNCH_FILE'], load_node_identity() or {}, os.environ['MDS_DATA_ROOT'])
    except (OSError, ValueError, KeyError) as exc:
        raise SystemExit(f'Cannot verify the simulator spawn snapshot: {exc}') from None
    print(f"{pose['latitude']:.12f}\n{pose['longitude']:.12f}\n{pose['origin']['alt']}\n{pose['source']}")


if __name__ == '__main__':
    main()
