"""The Custom Show installed on this ground station, scoped to its data mode."""

import sqlite3
from pathlib import Path
from fastapi import HTTPException

from project_show import uses_project_shows
from show_management import build_custom_show_info_payload, custom_show_publish_lock, refresh_custom_show_preview
from station_show_review import station_project_service
from src.project_data.custom_show_installation import installed_custom_show_dir


def station_custom_show_dir(deps, legacy_dir=None) -> Path:
    legacy = Path(deps.shapes_dir if legacy_dir is None else legacy_dir)
    if not uses_project_shows(deps):
        return legacy
    try:
        return installed_custom_show_dir(station_project_service(deps), legacy)
    except (LookupError, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        raise HTTPException(503, "Could not verify the installed station copy.") from exc


def station_custom_show_info(deps, legacy_dir=None):
    legacy = Path(deps.shapes_dir if legacy_dir is None else legacy_dir)
    installed = station_custom_show_dir(deps, legacy)
    info = build_custom_show_info_payload(installed)
    if installed != legacy:
        info["preview_regeneration_available"] = False
    return info


def refresh_station_custom_preview(deps):
    with custom_show_publish_lock:
        installed = station_custom_show_dir(deps)
        if installed != Path(deps.shapes_dir):
            raise HTTPException(409, "This station copy uses the previews saved with its CSV.")
        return refresh_custom_show_preview(installed)
