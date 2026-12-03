"""Resolve the station's show launch offsets from one selected package."""

from pathlib import Path

from src.coordinate_utils import read_trajectory_start
from station_skybrush import selected_skybrush


def _selected_resolver(selected):
    processed = selected.processed

    def resolve(pos_id, _sim_mode):
        return read_trajectory_start(Path(processed) / f"Drone {pos_id}.csv")

    return resolve


def station_trajectory_resolver(deps):
    """Pin the selected station package, or preserve the legacy resolver."""
    selected = selected_skybrush(deps)
    return _selected_resolver(selected) if selected is not None else deps.get_expected_position_from_trajectory


def station_processed_dir(deps):
    selected = selected_skybrush(deps)
    return Path(selected.processed if selected is not None else deps.processed_dir)


def station_geometry_options(deps):
    """Keep the legacy dependency call signature for file-backed stations."""
    selected = selected_skybrush(deps)
    return {} if selected is None else {"trajectory_resolver": _selected_resolver(selected)}
