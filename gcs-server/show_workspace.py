"""Read-only Drone Show projections; tracker and fleet presence remain authoritative."""

import time
from pathlib import Path

from fastapi import HTTPException

from project_show import build_project_show_review
from show_management import (
    build_metrics_snapshot_payload, build_show_info_payload,
    list_show_plots_payload, validation_from_metrics,
)
from station_skybrush import selected_skybrush
from src.enums import Mission


SHOW_MISSIONS = {Mission.DRONE_SHOW_FROM_CSV.value, Mission.CUSTOM_CSV_DRONE_SHOW.value}


def build_workspace_snapshot(deps, *, project_design=False):
    """Use the import-produced cache, never recalculate trajectories while polling."""
    if project_design:
        return _with_analysis(build_project_show_review(deps))

    installed = selected_skybrush(deps)
    try:
        info = installed.info() if installed else build_show_info_payload(deps.skybrush_dir)
        package = {**info, "available": True}
    except (HTTPException, FileNotFoundError):
        package = {"available": False, "drone_count": 0}
    except (ValueError, OSError):
        package = {"available": False, "drone_count": 0, "error": "Show package could not be read"}
    if installed:
        package["content_revision"] = installed.root.name
        summary = installed.summary or {}
        package["filename"] = summary.get("filename")
        package["original_available"] = bool(summary.get("sha256"))
    files = sorted((installed.processed if installed else Path(deps.processed_dir)).glob("Drone *.csv"))
    package["position_ids"] = [p.stem.removeprefix("Drone ") for p in files]
    package["processed_count"] = len(files)
    try:
        metrics = build_metrics_snapshot_payload(
            metrics_available=bool(installed) or bool(deps.METRICS_AVAILABLE),
            load_saved_metrics_if_current_func=installed.metrics if installed else deps._load_saved_metrics_if_current,
        )
    except HTTPException:
        metrics = {"available": False}
    plots = list_show_plots_payload(installed.plots if installed else deps.plots_directory)
    if installed:
        plots["revision"] = installed.root.name
    return _with_analysis({
        "source": "station", "package": package, "metrics": metrics,
        "plots": plots,
    })


def _with_analysis(snapshot):
    metrics = snapshot["metrics"]
    cached = metrics.get("metrics") if metrics.get("available") else None
    return dict(snapshot,
                safety={"safety_analysis": cached.get("safety_metrics", {})} if cached else None,
                validation=validation_from_metrics(cached) if cached else None,
                timestamp=int(time.time() * 1000))


async def build_operation_snapshot(deps, mission_type=None):
    from mission_operation import build_mission_operation_snapshot
    return await build_mission_operation_snapshot(
        deps, mission_types={mission_type} if mission_type is not None else SHOW_MISSIONS,
        operation_kind='show')
