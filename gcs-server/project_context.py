"""One lazy project-library store per GCS process, without operational selection."""
from __future__ import annotations

from contextlib import ExitStack
import os
from pathlib import Path
import threading
from typing import Mapping

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.paths import ProjectPaths
from src.project_data.service import ProjectService
from src.project_data.station_files import station_storage_lease


class ProjectServiceProvider:
    """Own the review store lifecycle, never a second aircraft/configuration owner.

    A read of an absent library returns None without making files. Project data
    roots are fixed for this process. Selecting/adopting a runtime project is a
    separate integration boundary, not a side effect of this provider.
    """

    def __init__(self, *, code_root: Path, mode: str,
                 environ: Mapping[str, str] | None = None):
        if mode not in {"real", "sitl"}:
            raise ValueError("Explicit GCS project mode is required")
        self.mode = mode
        # Freeze path resolution now, including HOME/defaults and symlink
        # targets. Laziness means no store creation, not a movable authority.
        # Keep an invalid review store from preventing unrelated legacy GCS
        # startup; repair requires a fresh provider/process, never retargeting
        # an existing one after a failed read.
        self._paths: ProjectPaths | None = None
        try:
            self._paths = ProjectPaths.resolve(
                code_root=Path(code_root), mode=mode,
                environ=dict(os.environ if environ is None else environ),
            )
        except (OSError, ValueError):
            pass
        self._lock = threading.RLock()
        self._service: ProjectService | None = None
        self._resources = ExitStack()

    @property
    def paths(self) -> ProjectPaths:
        if self._paths is None:
            raise ValueError("Project storage path is invalid; repair host configuration and restart")
        return self._paths

    def get(self, *, create: bool = False) -> ProjectService | None:
        with self._lock:
            if self._service is not None:
                return self._service
            paths = self.paths
            if paths.catalog.is_symlink():
                raise ValueError("Project catalog cannot be a symlink")
            try:
                if paths.catalog.stat().st_size == 0:
                    raise ValueError("Project catalog is empty. Recover the existing station data.")
            except FileNotFoundError:
                if not create:
                    return None
            paths.initialize()
            with ExitStack() as opening:
                opening.enter_context(station_storage_lease(paths.mode_root))
                catalog = ProjectCatalog(paths.catalog)
                opening.callback(catalog.close)
                self._service = ProjectService(catalog, AssetStore(paths.assets))
                self._resources = opening.pop_all()
            return self._service

    def close(self) -> None:
        with self._lock:
            self._resources.close()
            self._service = None
