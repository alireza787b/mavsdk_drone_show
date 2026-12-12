"""
Swarm Trajectory Utilities
Common utilities for swarm trajectory processing
"""

import os
from pathlib import Path

from src.params import Params


def get_project_root(base_dir=None):
    """Return the repository root independent of the current working directory."""
    if base_dir is not None:
        return str(Path(base_dir).resolve())

    return str(Path(__file__).resolve().parents[1])


def get_swarm_trajectory_folders(sim_mode=None, base_dir=None):
    """Get swarm trajectory directories for the requested mode."""
    use_sim_mode = Params.sim_mode if sim_mode is None else sim_mode
    shared_dir = getattr(Params, "SWARM_TRAJECTORY_SHARED_DIR", "").strip()

    if base_dir is None and os.environ.get('MDS_ACTIVE_CONFIG_BACKEND') == 'sqlite':
        from src.project_data.paths import ProjectPaths
        paths = ProjectPaths.resolve(code_root=Path(get_project_root()), mode='sitl' if use_sim_mode else 'real')
        base_path = paths.mode_root / 'swarm_trajectory'
        if base_path.resolve() != base_path or not base_path.is_dir():
            raise ValueError('Prepare or restore the external station trajectory workspace before using it')
    elif base_dir is None and use_sim_mode and shared_dir:
        base_path = Path(shared_dir).resolve()
    else:
        root_dir = get_project_root(base_dir=base_dir)
        base_folder = 'shapes_sitl' if use_sim_mode else 'shapes'
        base_path = Path(root_dir) / base_folder / 'swarm_trajectory'

    return {
        'base': str(base_path),
        'raw': str(base_path / 'raw'),
        'processed': str(base_path / 'processed'),
        'plots': str(base_path / 'plots'),
    }
