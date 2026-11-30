"""Shared helpers for GCS drone-show management routes."""

import csv
import hashlib
import json
import math
import os
import shutil
import tempfile
import threading
import time
import zipfile
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from fastapi import HTTPException

_CUSTOM_SHOW_PUBLISH_LOCK = threading.RLock()

CUSTOM_SHOW_REQUIRED_COLUMNS = (
    "t", "px", "py", "pz",
    "vx", "vy", "vz",
    "ax", "ay", "az",
    "yaw", "mode",
)


def copy_directory_contents(src_dir: str, dst_dir: str) -> None:
    os.makedirs(dst_dir, exist_ok=True)
    for entry in os.listdir(src_dir):
        src_path = os.path.join(src_dir, entry)
        dst_path = os.path.join(dst_dir, entry)
        if os.path.isdir(src_path):
            shutil.copytree(src_path, dst_path, dirs_exist_ok=True)
        else:
            shutil.copy2(src_path, dst_path)


def swarm_directory(shapes_dir: str) -> str:
    return os.path.join(shapes_dir, "swarm")


def saved_metrics_path(shapes_dir: str) -> str:
    return os.path.join(swarm_directory(shapes_dir), "comprehensive_metrics.json")


def count_processed_drone_files(directory: str) -> int:
    if not os.path.exists(directory):
        return 0

    return len(
        [
            filename for filename in os.listdir(directory)
            if filename.startswith("Drone ") and filename.endswith(".csv")
        ]
    )


def custom_show_csv_path(shapes_dir: str) -> str:
    return os.path.join(shapes_dir, "active.csv")


def custom_show_preview_path(shapes_dir: str, theme: str = "light") -> str:
    if theme not in {"light", "dark"}:
        raise HTTPException(status_code=422, detail="Preview theme must be light or dark")
    return os.path.join(shapes_dir, "trajectory_plot_dark.png" if theme == "dark" else "trajectory_plot.png")


_CUSTOM_SHOW_PATH_METRICS = (
    "path_count", "elapsed_duration_sec", "max_height_above_start_m", "max_distance_from_start_m", "max_speed_m_s",
)


def _inspect_custom_show_stream(csv_file, *, include_points: bool) -> Dict[str, Any]:
    reader = csv.DictReader(csv_file)
    fieldnames = reader.fieldnames or []
    missing_columns = [column for column in CUSTOM_SHOW_REQUIRED_COLUMNS if column not in fieldnames]
    if missing_columns:
        raise HTTPException(
            status_code=400,
            detail=f"Custom CSV is missing required protocol columns: {', '.join(missing_columns)}",
        )

    row_count = 0
    duration_sec = max_altitude = max_height = max_distance = max_speed = 0.0
    start = None
    points: List[Dict[str, float]] = []

    for line_no, row in enumerate(reader, start=2):
        if None in row:
            raise HTTPException(status_code=400, detail=f"Invalid custom CSV row {line_no}: unexpected columns")
        if not any((value or "").strip() for value in row.values()):
            continue

        try:
            point = {key: float(row[key]) for key in CUSTOM_SHOW_REQUIRED_COLUMNS if key != "mode"}
            if not all(math.isfinite(value) for value in point.values()):
                raise ValueError("trajectory values must be finite")
            point["mode"] = int(row["mode"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"Invalid custom CSV row {line_no}: {exc}") from exc

        t = point["t"]
        if t < 0:
            raise HTTPException(status_code=400, detail=f"Invalid custom CSV row {line_no}: time must be non-negative")
        if t < duration_sec:
            raise HTTPException(status_code=400, detail=f"Invalid custom CSV row {line_no}: time values must be non-decreasing")

        if start is None:
            start = point
        north, east, down = (point[axis] - start[axis] for axis in ("px", "py", "pz"))
        row_count += 1
        duration_sec = t
        max_altitude = max(max_altitude, -point["pz"])
        max_height = max(max_height, -down)
        max_distance = max(max_distance, math.hypot(north, east, down))
        max_speed = max(max_speed, math.hypot(point["vx"], point["vy"], point["vz"]))
        if include_points:
            points.append(point)

    if start is None:
        raise HTTPException(status_code=400, detail="Custom CSV contains no executable trajectory rows")

    summary = {
        "row_count": row_count, "duration_sec": round(duration_sec, 2), "max_altitude": round(max_altitude, 2),
        "path_count": 1, "elapsed_duration_sec": round(duration_sec - start["t"], 2),
        "max_height_above_start_m": round(max_height, 2) if math.isfinite(max_height) else None,
        "max_distance_from_start_m": round(max_distance, 2) if math.isfinite(max_distance) else None,
        "max_speed_m_s": round(max_speed, 2) if math.isfinite(max_speed) else None,
    }
    if include_points:
        summary["points"] = points
    return summary


def inspect_custom_show_csv(csv_path: str) -> Dict[str, Any]:
    with open(csv_path, "r", encoding="utf-8-sig", newline="") as csv_file:
        return _inspect_custom_show_stream(csv_file, include_points=True)


def generate_custom_show_preview(points: List[Dict[str, float]], preview_path: str) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    start = points[0]
    times = [point["t"] - start["t"] for point in points]
    north_values = [point["px"] - start["px"] for point in points]
    east_values = [point["py"] - start["py"] for point in points]
    altitude_values = [start["pz"] - point["pz"] for point in points]

    fig, (path_ax, altitude_ax) = plt.subplots(1, 2, figsize=(13, 5.5), constrained_layout=True)

    path_ax.plot(east_values, north_values, color="#2563eb", linewidth=2.4)
    path_ax.scatter(east_values[0], north_values[0], color="#16a34a", s=60, label="Start", zorder=3)
    path_ax.scatter(east_values[-1], north_values[-1], color="#dc2626", s=60, label="End", zorder=3)
    path_ax.set_title("Launch-Frame XY Path")
    path_ax.set_xlabel("East (m)")
    path_ax.set_ylabel("North (m)")
    path_ax.grid(alpha=0.25)
    path_ax.legend(loc="best")
    path_ax.set_aspect("equal", adjustable="datalim")

    altitude_ax.plot(times, altitude_values, color="#7c3aed", linewidth=2.2)
    altitude_ax.fill_between(times, altitude_values, color="#c4b5fd", alpha=0.25)
    altitude_ax.set_title("Altitude Profile")
    altitude_ax.set_xlabel("Elapsed time (s)")
    altitude_ax.set_ylabel("Height relative to start (m)")
    altitude_ax.grid(alpha=0.25)

    fig.suptitle("Custom CSV Preview", fontsize=14, fontweight="bold")
    from functions.plot_drone_paths import save_plot_variants
    try:
        save_plot_variants(fig, preview_path, dpi=150, bbox_inches="tight")
    finally:
        plt.close(fig)


def load_saved_metrics_if_current(
    *,
    shapes_dir: str,
    processed_dir: str,
    log_warning: Callable[[str, str], None],
) -> Optional[Dict[str, Any]]:
    metrics_file = saved_metrics_path(shapes_dir)
    if not os.path.exists(metrics_file):
        return None

    try:
        with open(metrics_file, "r", encoding="utf-8") as file_obj:
            metrics_data = json.load(file_obj)
    except Exception as exc:
        log_warning(f"Failed to read saved show metrics, recalculating: {exc}", "show")
        return None

    cached_count = metrics_data.get("basic_metrics", {}).get("drone_count")
    current_count = count_processed_drone_files(processed_dir)
    try:
        cached_count = int(cached_count)
    except (TypeError, ValueError):
        cached_count = None

    if cached_count != current_count:
        log_warning(
            f"Saved show metrics are stale (cached drones={cached_count}, current drones={current_count}); recalculating.",
            "show",
        )
        return None

    return metrics_data


def refresh_saved_show_metrics(
    *,
    processed_dir: str,
    metrics_available: bool,
    metrics_engine_cls: Any,
    show_filename: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if not metrics_available:
        return None

    metrics_engine = metrics_engine_cls(processed_dir)
    comprehensive_metrics = metrics_engine.calculate_comprehensive_metrics()
    metrics_engine.save_metrics_to_file(
        comprehensive_metrics,
        show_filename=show_filename,
        upload_datetime=datetime.now().isoformat(),
    )
    return comprehensive_metrics


def import_show_archive(
    *,
    base_dir: str,
    filename: str,
    content: bytes,
    allowed_file_func: Callable[[str], bool],
    run_formation_process_func: Callable[..., Dict[str, Any]],
    clear_show_directories_func: Callable[[str], None],
    skybrush_dir: str,
    processed_dir: str,
    plots_directory: str,
    metrics_available: bool,
    refresh_saved_show_metrics_func: Callable[..., Optional[Dict[str, Any]]],
    log_event: Callable[[str, str, str], None],
    log_warning: Callable[[str, str], None],
) -> Dict[str, Any]:
    log_event(f"📤 Show import requested: {filename}", "INFO", "show")

    if not filename:
        raise HTTPException(status_code=400, detail="No file part or empty filename")
    if not allowed_file_func(filename):
        raise HTTPException(status_code=400, detail="Only ZIP archives are supported")

    warnings: List[str] = []

    temp_root = os.path.join(base_dir, "temp")
    os.makedirs(temp_root, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="show-import-", dir=temp_root) as staging_root:
        zip_path = os.path.join(staging_root, "uploaded.zip")
        extract_dir = os.path.join(staging_root, "extracted")
        staging_skybrush_dir = os.path.join(staging_root, "skybrush")
        staging_processed_dir = os.path.join(staging_root, "processed")
        staging_plots_dir = os.path.join(staging_root, "plots")

        os.makedirs(extract_dir, exist_ok=True)
        os.makedirs(staging_skybrush_dir, exist_ok=True)
        os.makedirs(staging_processed_dir, exist_ok=True)
        os.makedirs(staging_plots_dir, exist_ok=True)

        with open(zip_path, "wb") as file_obj:
            file_obj.write(content)

        if not zipfile.is_zipfile(zip_path):
            raise HTTPException(status_code=400, detail="Uploaded file is not a valid ZIP archive")

        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            zip_ref.extractall(extract_dir)

        extracted_csvs = sorted(path for path in Path(extract_dir).rglob("*.csv") if path.is_file())
        if not extracted_csvs:
            raise HTTPException(status_code=400, detail="ZIP archive does not contain any SkyBrush CSV files")

        basename_map: Dict[str, List[Path]] = {}
        for csv_path in extracted_csvs:
            basename_map.setdefault(csv_path.name, []).append(csv_path)

        duplicate_names = sorted(name for name, paths in basename_map.items() if len(paths) > 1)
        if duplicate_names:
            raise HTTPException(
                status_code=400,
                detail=(
                    "ZIP archive contains duplicate CSV filenames. "
                    f"Each drone CSV must be uniquely named. Duplicates: {duplicate_names}"
                ),
            )

        nested_csv_count = sum(1 for csv_path in extracted_csvs if csv_path.parent != Path(extract_dir))
        if nested_csv_count:
            warnings.append(
                f"Detected {nested_csv_count} CSV file(s) in nested archive folders; "
                "they were flattened during import."
            )

        for csv_path in extracted_csvs:
            shutil.copy2(csv_path, os.path.join(staging_skybrush_dir, csv_path.name))

        log_event(f"⚙️ Processing show files from staged import ({len(extracted_csvs)} CSVs)", "INFO", "show")
        process_result = run_formation_process_func(
            base_dir,
            skybrush_dir=staging_skybrush_dir,
            processed_dir=staging_processed_dir,
            plots_dir=staging_plots_dir,
        )
        if not process_result.get("success"):
            raise HTTPException(status_code=400, detail=process_result.get("message", "Show processing failed"))

        clear_show_directories_func(base_dir)
        copy_directory_contents(staging_skybrush_dir, skybrush_dir)
        copy_directory_contents(staging_processed_dir, processed_dir)
        copy_directory_contents(staging_plots_dir, plots_directory)

        processed_count = count_processed_drone_files(processed_dir)
        plots_generated = len([file for file in os.listdir(plots_directory) if file.endswith(".jpg")])

        if metrics_available:
            try:
                refresh_saved_show_metrics_func(show_filename=filename)
            except Exception as metrics_error:
                warnings.append(f"Metrics refresh failed: {metrics_error}")
                log_warning(f"Failed to refresh show metrics after import: {metrics_error}", "show")

        log_event(f"✅ Show processing completed: {processed_count} drones", "INFO", "show")


    return {
        "success": True,
        "message": "Show imported and processed successfully",
        "show_name": filename,
        "files_processed": processed_count,
        "drones_configured": processed_count,
        "raw_files_found": len(extracted_csvs),
        "plots_generated": plots_generated,
        "warnings": warnings,
        "next_steps": [
            "Review launch positions and origin in Mission Config.",
            "Confirm telemetry and readiness in Overview before launch.",
        ],
    }


def build_show_info_payload(skybrush_dir: str) -> Dict[str, Any]:
    drone_csv_files = [
        filename
        for filename in os.listdir(skybrush_dir)
        if filename.startswith("Drone ") and filename.endswith(".csv")
    ]

    if not drone_csv_files:
        raise HTTPException(status_code=404, detail="No drone CSV files found")

    drone_count = len(drone_csv_files)
    max_duration_ms = 0.0
    max_altitude = 0.0

    for csv_file in drone_csv_files:
        csv_path = os.path.join(skybrush_dir, csv_file)

        with open(csv_path, "r", encoding="utf-8") as file_obj:
            next(file_obj)
            lines = file_obj.readlines()
            if not lines:
                continue

            last_line = lines[-1].strip().split(",")
            duration_ms = float(last_line[0])
            if duration_ms > max_duration_ms:
                max_duration_ms = duration_ms

            for line in lines:
                parts = line.strip().split(",")
                if len(parts) < 4:
                    continue
                z_val = float(parts[3])
                if z_val > max_altitude:
                    max_altitude = z_val

    duration_minutes = max_duration_ms / 60000
    duration_seconds = (max_duration_ms % 60000) / 1000

    return {
        "drone_count": drone_count,
        "duration_ms": max_duration_ms,
        "duration_minutes": round(duration_minutes, 2),
        "duration_seconds": round(duration_seconds, 2),
        "max_altitude": round(max_altitude, 2),
    }


def _custom_csv_identity(metadata):
    return (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)


@lru_cache(maxsize=8)
def _read_custom_csv_summary(csv_path, identity):
    """Inspect and fingerprint the same file handle once per file identity."""
    try:
        with open(csv_path, "r", encoding="utf-8-sig", newline="") as csv_file:
            if _custom_csv_identity(os.fstat(csv_file.fileno())) != identity:
                raise HTTPException(status_code=409, detail="Custom CSV changed during inspection; refresh before review")
            summary = _inspect_custom_show_stream(csv_file, include_points=False)
            digest = hashlib.sha256()
            csv_file.buffer.seek(0)
            for chunk in iter(lambda: csv_file.buffer.read(65536), b""):
                digest.update(chunk)
            unchanged = _custom_csv_identity(os.fstat(csv_file.fileno())) == identity
        unchanged = unchanged and _custom_csv_identity(os.stat(csv_path)) == identity
    except FileNotFoundError:
        unchanged = False
    if not unchanged:
        raise HTTPException(status_code=409, detail="Custom CSV changed during inspection; refresh before review")
    # Review identity only: the legacy type-3 command does not bind file bytes.
    return dict(summary, sha256=digest.hexdigest())


def build_custom_show_info_payload(shapes_dir: str) -> Dict[str, Any]:
    csv_path = custom_show_csv_path(shapes_dir)
    with _CUSTOM_SHOW_PUBLISH_LOCK:
        try:
            identity = _custom_csv_identity(os.stat(csv_path))
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="Custom CSV not found") from None
        summary = _read_custom_csv_summary(csv_path, identity)
        previews = {theme: os.path.exists(custom_show_preview_path(shapes_dir, theme)) for theme in ("light", "dark")}
    return {
        "exists": True,
        "filename": "active.csv",
        **summary,
        "preview_exists": previews["light"],
        "preview_themes": previews,
        "execution_mode": "local per-drone replay",
        "required_columns": list(CUSTOM_SHOW_REQUIRED_COLUMNS),
    }


def import_custom_show_csv(
    *,
    shapes_dir: str,
    filename: str,
    content: bytes,
    inspect_custom_show_csv_func: Callable[[str], Dict[str, Any]],
    generate_custom_show_preview_func: Callable[[List[Dict[str, float]], str], None],
) -> Dict[str, Any]:
    if not filename:
        raise HTTPException(status_code=400, detail="No file part or empty filename")
    if not filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Only CSV files are supported for Custom CSV mode")

    warnings: List[str] = []
    os.makedirs(shapes_dir, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=".custom-show-import-", dir=shapes_dir) as staging_root:
        staged_csv_path = os.path.join(staging_root, "active.csv")
        staged_preview_path = os.path.join(staging_root, "trajectory_plot.png")

        with open(staged_csv_path, "wb") as staged_csv:
            staged_csv.write(content)

        inspected = inspect_custom_show_csv_func(staged_csv_path)
        generate_custom_show_preview_func(inspected["points"], staged_preview_path)

        active_csv_path = custom_show_csv_path(shapes_dir)
        preview_path = custom_show_preview_path(shapes_dir)
        if os.path.exists(active_csv_path):
            warnings.append("Existing active custom CSV was replaced.")

        with _CUSTOM_SHOW_PUBLISH_LOCK:
            os.replace(staged_csv_path, active_csv_path)
            os.replace(staged_preview_path, preview_path)
            staged_dark = custom_show_preview_path(staging_root, "dark")
            active_dark = custom_show_preview_path(shapes_dir, "dark")
            if os.path.exists(staged_dark):
                os.replace(staged_dark, active_dark)
            elif os.path.exists(active_dark):
                os.unlink(active_dark)  # Never retain a dark image of the previous CSV.


    return {
        "success": True,
        "message": "Custom CSV validated and activated successfully",
        "filename": filename,
        "stored_as": "active.csv",
        "row_count": inspected["row_count"],
        "duration_sec": inspected["duration_sec"],
        "max_altitude": inspected["max_altitude"],
        **{key: inspected.get(key) for key in _CUSTOM_SHOW_PATH_METRICS},
        "preview_generated": True,
        "warnings": warnings,
        "next_steps": [
            "Review the generated preview and confirm the path is correct.",
            "Remember: every drone will execute the same CSV in its own local launch frame.",
            "Use Mission Config and Overview to confirm spacing and readiness before launch.",
        ],
    }


def build_comprehensive_metrics_payload(
    *,
    metrics_available: bool,
    load_saved_metrics_if_current_func: Callable[[], Optional[Dict[str, Any]]],
    refresh_saved_show_metrics_func: Callable[[], Optional[Dict[str, Any]]],
) -> Dict[str, Any]:
    if not metrics_available:
        raise HTTPException(status_code=503, detail="Enhanced metrics engine not available")

    metrics_data = load_saved_metrics_if_current_func()
    if metrics_data is not None:
        return metrics_data

    return refresh_saved_show_metrics_func()


def build_metrics_snapshot_payload(
    *,
    metrics_available: bool,
    load_saved_metrics_if_current_func: Callable[[], Optional[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Read the current metrics cache without recalculating or writing files."""

    if not metrics_available:
        raise HTTPException(status_code=503, detail="Enhanced metrics engine not available")

    metrics_data = load_saved_metrics_if_current_func()
    if metrics_data is None:
        return {
            "available": False,
            "snapshot_only": True,
            "cache_current": False,
            "detail": (
                "No current cached SkyBrush metrics snapshot is available. "
                "Use the reviewed metrics refresh/import workflow before relying on metrics through MCP."
            ),
        }

    return {
        "available": True,
        "snapshot_only": True,
        "cache_current": True,
        "metrics": metrics_data,
    }


def build_safety_report_payload(
    *,
    metrics_available: bool,
    metrics_engine_cls: Any,
    processed_dir: str,
) -> Dict[str, Any]:
    if not metrics_available:
        raise HTTPException(status_code=503, detail="Enhanced metrics engine not available")

    metrics_engine = metrics_engine_cls(processed_dir)
    if not metrics_engine.load_drone_data():
        raise HTTPException(status_code=404, detail="No drone data available for safety analysis")

    safety_metrics = metrics_engine.calculate_safety_metrics()
    if safety_metrics.get("error") or safety_metrics.get("safety_status") == "UNKNOWN":
        return {"safety_analysis": safety_metrics,
                "recommendations": [safety_metrics.get("error") or "Reprocess the show to obtain trajectory analysis."]}
    recommendations = (
        [
            "Maintain minimum 2m separation between drones",
            "Revise the flagged aircraft paths or timing, then reprocess the show",
            "Monitor collision warnings during flight",
        ]
        if safety_metrics.get("collision_warnings_count", 0) > 0
        else [
            "Safety analysis complete - no issues detected",
            "Formation maintains safe separation distances",
        ]
    )

    return {
        "safety_analysis": safety_metrics,
        "recommendations": recommendations,
    }


def build_trajectory_validation_payload(
    *,
    metrics_available: bool,
    metrics_engine_cls: Any,
    processed_dir: str,
) -> Dict[str, Any]:
    if not metrics_available:
        raise HTTPException(status_code=503, detail="Enhanced metrics engine not available")

    metrics_engine = metrics_engine_cls(processed_dir)
    if not metrics_engine.load_drone_data():
        raise HTTPException(status_code=404, detail="No drone data available for validation")

    all_metrics = metrics_engine.calculate_comprehensive_metrics()
    return validation_from_metrics(all_metrics)


def validation_from_metrics(all_metrics: Dict[str, Any]) -> Dict[str, Any]:
    """One trajectory assessment shared by explicit validation and cache reads."""
    validation_status = "PASS"
    issues: List[str] = []
    findings: List[Dict[str, Any]] = []
    safety = all_metrics.get("safety_metrics")
    safety = safety if isinstance(safety, dict) else {}

    if not safety:
        validation_status = "UNKNOWN"
        issues.append("Trajectory analysis unavailable; reprocess the show")
        findings.append({"severity": "warning", "title": "Analysis unavailable",
                         "detail": "Reprocess the package in Design / Setup to run trajectory checks."})

    if safety:
        status = safety.get("safety_status")
        collisions = safety.get("collision_warnings_count", 0)
        if status != "SAFE" and not collisions:
            validation_status = "FAIL"
            issues.append(f"Safety issue: {status}; reprocess the show analysis")
            findings.append({"severity": "error", "title": "Trajectory safety needs review",
                             "detail": safety.get("error") or "Reprocess the package in Design / Setup to obtain current analysis."})
        elif status not in {"SAFE", "CAUTION"}:
            validation_status = "FAIL"
            issues.append(f"Safety issue: {status}")

        if collisions > 0:
            validation_status = "FAIL"
            issues.append(f"{collisions} collision warnings; review the closest aircraft pair")
            findings.append({"severity": "error", "title": "Aircraft separation below analysis limit",
                             "count": collisions, "detail": "Review the closest pair and trajectory time; revise the show before launch.",
                             "threshold_m": safety.get("separation_threshold_m", 2.0),
                             "evidence": safety.get("min_distance_details", {})})

    if "performance_metrics" in all_metrics:
        perf = all_metrics["performance_metrics"]
        if perf.get("max_velocity_ms", 0) > 15:
            if validation_status == "PASS":
                validation_status = "WARNING"
            issues.append(f"High velocity: {perf['max_velocity_ms']} m/s")
            findings.append({"severity": "warning", "title": "High trajectory speed",
                             "detail": f"{perf['max_velocity_ms']} m/s; verify aircraft capability."})

    return {
        "validation_status": validation_status,
        "issues": issues,
        "findings": findings,
        "metrics_summary": {
            "safety_status": safety.get("safety_status", "Unknown"),
            "max_velocity": all_metrics.get("performance_metrics", {}).get("max_velocity_ms", 0),
            "formation_quality": all_metrics.get("formation_metrics", {}).get("formation_quality", "Unknown"),
        },
    }


def resolve_show_plot_path(plots_directory: str, filename: str) -> Path:
    plots_root = Path(plots_directory).resolve()
    candidate = (plots_root / filename).resolve()

    try:
        candidate.relative_to(plots_root)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Plot image not found") from exc

    return candidate


def list_show_plots_payload(plots_directory: str) -> Dict[str, Any]:
    if not os.path.exists(plots_directory):
        return {"filenames": [], "uploadTime": "unknown"}

    files = sorted(filename for filename in os.listdir(plots_directory) if filename.endswith(".jpg"))
    # Variants are presentation choices, not additional gallery entries.
    filenames = [name for name in files if not name.endswith('_dark.jpg')]
    variants = {}
    for name in filenames:
        dark_name = Path(name).stem + '_dark.jpg'
        variants[name] = {"light": name}
        if dark_name in files:
            variants[name]["dark"] = dark_name
    upload_time = "unknown"

    combined_path = os.path.join(plots_directory, "combined_drone_paths.jpg")
    if os.path.exists(combined_path):
        upload_time = time.ctime(os.path.getctime(combined_path))

    revision = str(max((os.stat(os.path.join(plots_directory, name)).st_mtime_ns for name in files), default=0))
    return {"filenames": filenames, "variants": variants, "revision": revision, "uploadTime": upload_time}


def refresh_custom_show_preview(shapes_dir: str) -> Dict[str, Any]:
    """Explicit image-only regeneration; never reimport or modify the flight CSV."""
    with _CUSTOM_SHOW_PUBLISH_LOCK:
        csv_path = custom_show_csv_path(shapes_dir)
        if not os.path.isfile(csv_path):
            raise HTTPException(status_code=404, detail="Custom CSV not found")
        # Stage beside the destination so publication is atomic on the same device.
        with tempfile.TemporaryDirectory(prefix=".custom-preview-", dir=shapes_dir) as staging:
            inspected = inspect_custom_show_csv(csv_path)
            generate_custom_show_preview(inspected["points"], custom_show_preview_path(staging))
            for theme in ("light", "dark"):
                os.replace(custom_show_preview_path(staging, theme), custom_show_preview_path(shapes_dir, theme))
    return {"success": True, "preview_generated": True, "preview_themes": {"light": True, "dark": True}}


def resolve_custom_show_image_path(shapes_dir: str, theme: str = "light") -> str:
    image_path = custom_show_preview_path(shapes_dir, theme)
    if not os.path.exists(image_path):
        raise HTTPException(status_code=404, detail="Custom show preview unavailable; refresh the preview in Design / Setup")
    return image_path
