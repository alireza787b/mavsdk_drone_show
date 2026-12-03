"""Resolve a single installed Skybrush generation for each station read."""
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from project_show import uses_project_shows
from show_management import build_show_info_payload, read_metrics_file
from src.project_data.show_installation import installed_show
from src.project_data.show_package_schema import show_summary
from station_show_review import station_project_service


@dataclass(frozen=True)
class InstalledSkybrush:
    root: Path
    summary: dict | None

    @property
    def raw(self):
        return self.root / "skybrush"

    @property
    def processed(self):
        return self.root / "processed"

    @property
    def plots(self):
        return self.root / "plots"

    def info(self):
        if not self.summary:
            raise HTTPException(404, "No station show is installed.")
        duration = self.summary["duration_ms"]
        height = self.summary.get("max_altitude")
        if duration is None or height is None:
            return build_show_info_payload(self.raw)
        return show_summary(self.summary["drone_count"], duration, height)

    def metrics(self):
        if not self.summary or not self.summary["has_metrics"]:
            return None
        return read_metrics_file(self.root / "comprehensive_metrics.json", self.processed, lambda *_: None)


def selected_skybrush(deps) -> InstalledSkybrush | None:
    # The standalone fleet API can own a SQLite roster without a show catalog.
    if not uses_project_shows(deps) or not callable(getattr(deps, "get_project_service", None)):
        return None
    legacy = Path(deps.skybrush_dir).parent
    try:
        root, summary = installed_show(station_project_service(deps), legacy)
    except (LookupError, OSError, RuntimeError, sqlite3.Error, ValueError) as exc:
        raise HTTPException(503, "Could not verify the installed Skybrush show.") from exc
    return None if root == legacy else InstalledSkybrush(root, summary)
