"""Explicit external data roots, independent of source checkout and cwd."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class ProjectPaths:
    root: Path
    mode: str

    @classmethod
    def resolve(cls, *, code_root: Path, mode: str,
                environ: Mapping[str, str] | None = None) -> "ProjectPaths":
        if mode not in {"real", "sitl"}:
            raise ValueError("Explicit real or sitl mode is required")
        env = os.environ if environ is None else environ
        override = env.get("MDS_DATA_ROOT")
        if override is not None:
            candidate = Path(override)
            if not override.strip() or not candidate.is_absolute():
                raise ValueError("MDS_DATA_ROOT must be a nonempty absolute path")
        else:
            xdg = env.get("XDG_DATA_HOME")
            if xdg and not Path(xdg).is_absolute():
                raise ValueError("XDG_DATA_HOME must be absolute")
            candidate = (Path(xdg) if xdg else Path.home() / ".local" / "share") / "mds"
        root = candidate.resolve()
        code = Path(code_root).resolve()
        if root == Path(root.anchor) or root == Path.home().resolve():
            raise ValueError("Project storage requires a dedicated data directory")
        if root == code or root.is_relative_to(code) or code.is_relative_to(root):
            raise ValueError("Project storage must be separate from the source checkout")
        return cls(root, mode)

    @property
    def mode_root(self) -> Path:
        return self.root / self.mode

    @property
    def active_station(self) -> Path:
        return self.mode_root / "station" / "active.sqlite3"

    @property
    def catalog(self) -> Path:
        return self.mode_root / "projects" / "catalog.sqlite3"

    @property
    def assets(self) -> Path:
        return self.mode_root / "assets"

    def initialize(self) -> None:
        """Create only owned directories; never chmod or reconcile other state."""
        for path in (self.mode_root, self.catalog.parent, self.assets):
            if path.resolve() != path or path.is_symlink():
                raise ValueError("Project data subdirectories cannot redirect through symlinks")
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
