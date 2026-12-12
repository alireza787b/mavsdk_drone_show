"""Pure global-coordinate trajectory parsing shared by storage and execution."""
import csv
import math
from src.project_data.swarm_trajectory_schema import MAX_TRAJECTORY_WAYPOINTS


def trajectory_padding_steps(first_time):
    if not math.isfinite(first_time) or first_time < 0 or first_time > MAX_TRAJECTORY_WAYPOINTS * 0.1:
        raise ValueError('Trajectory padding exceeds supported runtime samples')
    return max(int(first_time / 0.1), 1) if first_time > 1.0 else 0


def iter_global_trajectory(text, *, require_runtime=False):
    reader = csv.DictReader(text)
    columns = reader.fieldnames or []
    if len(set(columns)) != len(columns) or not {'t', 'lat', 'lon', 'alt'} <= set(columns):
        raise ValueError('Trajectory requires unique time, latitude, longitude and altitude columns')
    previous, first, count = None, None, 0
    for number, row in enumerate(reader, 2):
        try:
            if None in row or any(value is None for value in row.values()):
                raise ValueError('Inconsistent trajectory row width')
            values = tuple(float(row[key]) for key in ('t', 'lat', 'lon', 'alt')) + tuple(
                float(row.get(key, 0.0)) for key in ('vx', 'vy', 'vz', 'ax', 'ay', 'az', 'yaw'))
            if not all(math.isfinite(value) for value in values):
                raise ValueError('Trajectory coordinates and motion values must be finite')
            if not -90 <= values[1] <= 90 or not -180 <= values[2] <= 180:
                raise ValueError('Trajectory latitude/longitude is outside geographic bounds')
            if values[0] < 0 or (previous is not None and values[0] <= previous):
                raise ValueError('Trajectory time must be nonnegative and strictly increasing')
            previous = values[0]
            first = values[0] if first is None else first
            count += 1
            if require_runtime and count + trajectory_padding_steps(first) > MAX_TRAJECTORY_WAYPOINTS:
                raise ValueError('Trajectory exceeds supported runtime samples')
            yield values + (row.get('mode', '0'), *(row.get(key, 255) for key in ('ledr', 'ledg', 'ledb')))
        except (ValueError, KeyError, TypeError, OverflowError) as error:
            raise ValueError(f'Invalid trajectory row {number}: {error}') from error
    if previous is None:
        raise ValueError('Trajectory contains no executable samples')
    if require_runtime and count + trajectory_padding_steps(first) < 10:
        raise ValueError('Trajectory requires at least ten runtime samples')
