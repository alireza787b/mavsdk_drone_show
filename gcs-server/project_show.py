"""Stage and review a standard show in the current portable project."""

import json
import shutil
import sqlite3
import tempfile
import threading
import zipfile
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from auth_runtime import require_admin_request
from show_management import build_metrics_snapshot_payload, refresh_saved_show_metrics
from src.project_data.contracts import RevisionConflict
from src.project_data.show_package_schema import source_filename
from src.project_data.show_resources import (
    MAX_SHOW_ASSET_BYTES,
    ShowPackageError,
    ShowPackageTooLarge,
    open_show_artifact,
    read_current_show_workspace,
    save_show_package,
    stage_show_archive,
)


_PROJECT_SHOW_PROCESS_LOCK = threading.Lock()
_STORE_FAILURE = (LookupError, OSError, RuntimeError, sqlite3.Error, ValueError)
_NO_STORE = {"Cache-Control": "no-store"}


def uses_project_shows(deps):
    return getattr(deps, "active_station_store", lambda: None)() is not None


def project_show_actor(request):
    detail = "Admin role required to review or change a project show."
    auth = require_admin_request(request, detail=detail)
    for key in ("username", "token_id"):
        value = auth.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise HTTPException(403, detail)


def _current_review(deps):
    try:
        service = deps.get_project_service()
        return service, *read_current_show_workspace(service)
    except _STORE_FAILURE:
        deps.log_system_warning("Could not read the current project show.", "show")
        raise HTTPException(503, "Could not read the current project show.") from None


def import_project_show(deps, upload, *, project_id, expected_generation, expected_revision, actor):
    service, current, generation, record, _ = _current_review(deps)
    if current is None:
        raise HTTPException(409, "Create or restore a project in Mission Config before importing a show.")
    current_revision = record["revision"] if record else 0
    if (current, generation, current_revision) != (project_id, expected_generation, expected_revision):
        raise HTTPException(409, "The project or show changed. Review the current project show before importing.")

    filename = upload.filename or ""
    if not deps.allowed_file(filename):
        raise HTTPException(400, "Only ZIP archives are supported")
    try:
        filename = source_filename(filename)
    except ValueError:
        raise HTTPException(400, "Name the SkyBrush archive with a ZIP filename.") from None
    if upload.size is not None and upload.size > MAX_SHOW_ASSET_BYTES:
        raise HTTPException(413, "The show ZIP exceeds the project asset size limit.")

    warnings = []
    deps.log_system_event(f"Project show import requested: {filename}", "INFO", "show")
    try:
        with tempfile.TemporaryDirectory(prefix="mds-project-show-") as temporary:
            staging = Path(temporary)
            archive_path = staging / "source.zip"
            with archive_path.open("xb") as output:
                shutil.copyfileobj(upload.file, output)
            raw, processed, plots = (staging / name for name in ("raw", "processed", "plots"))
            for directory in (raw, processed, plots):
                directory.mkdir()
            nested_count = stage_show_archive(archive_path, raw, sample_interval=deps.Params.csv_dt)
            if nested_count:
                warnings.append(f"Flattened {nested_count} CSV file(s) from nested archive folders.")

            # The plotting engine uses process-wide Matplotlib state.
            with _PROJECT_SHOW_PROCESS_LOCK:
                result = deps.run_formation_process(
                    str(staging), skybrush_dir=str(raw), processed_dir=str(processed), plots_dir=str(plots),
                )
            if not result.get("success"):
                raise HTTPException(400, result.get("message", "Show processing failed"))

            metrics_path = _stage_project_metrics(deps, processed, filename, warnings)
            saved = save_show_package(
                service, project_id, filename=filename, archive_path=archive_path,
                raw_dir=raw, processed_dir=processed, plots_dir=plots, metrics_path=metrics_path,
                expected_revision=expected_revision or None, expected_workspace_generation=expected_generation,
                actor=actor,
            )
    except RevisionConflict:
        raise HTTPException(
            409, "The project or show changed during processing. Review the current project show.",
        ) from None
    except ShowPackageTooLarge as exc:
        raise HTTPException(413, str(exc)) from None
    except ShowPackageError as exc:
        raise HTTPException(400, str(exc)) from None
    except _STORE_FAILURE:
        deps.log_system_error("Could not confirm the project show import.", "show")
        raise HTTPException(503, "Could not confirm the import. Review the current project show.") from None

    data = saved["payload"]["data"]
    count = len(data["processed"])
    deps.log_system_event(f"Project show saved with {count} slots.", "INFO", "show")
    return {
        "success": True,
        "message": "Show imported and saved to the project.",
        "show_name": data["filename"],
        "files_processed": count,
        "drones_configured": 0,
        "raw_files_found": len(data["raw"]),
        "plots_generated": len(data["plots"]),
        "project_id": project_id,
        "show_revision": saved["revision"],
        "workspace_generation": generation,
        "operational_adoption": False,
        "warnings": warnings,
        "next_steps": ["Review trajectories and slot assignments in Design / Setup."],
    }


def _stage_project_metrics(deps, processed, filename, warnings):
    if not deps.METRICS_AVAILABLE:
        return None
    try:
        metrics = refresh_saved_show_metrics(
            processed_dir=str(processed), metrics_available=True,
            metrics_engine_cls=deps.DroneShowMetrics, show_filename=filename,
        )
        if not metrics or metrics.get("error"):
            raise ValueError("Metrics calculation did not return a report")
        # Some measurements are undefined, such as separation for a one-drone show.
        metrics = json.loads(json.dumps(metrics, default=str), parse_constant=lambda _: None)
        metrics_path = processed.parent / "comprehensive_metrics.json"
        metrics_path.write_text(json.dumps(metrics, allow_nan=False), encoding="utf-8")
        return metrics_path
    except Exception as exc:
        deps.log_system_warning(f"Project show metrics failed: {exc}", "show")
        warnings.append("The show was processed, but trajectory metrics could not be saved.")
        return None


def build_project_show_review(deps):
    service, project_id, generation, record, fleet = _current_review(deps)
    package = {"available": False, "drone_count": 0, "position_ids": [], "processed_count": 0, "slots": []}
    plots = {"filenames": [], "variants": {}, "uploadTime": "unknown"}
    metrics = None
    if record is not None:
        data = record["payload"]["data"]
        assignments = {row["pos_id"]: row for row in fleet}
        slot_ids = [slot["pos_id"] for slot in data["slots"]]
        slots = []
        for pos_id in slot_ids:
            aircraft = assignments.get(pos_id, {})
            slot = {"pos_id": pos_id, "hw_id": aircraft.get("hw_id")}
            if aircraft.get("callsign"):
                slot["callsign"] = aircraft["callsign"]
            slots.append(slot)
        package.update(data["summary"], available=True, filename=data["filename"],
                       position_ids=[str(slot) for slot in slot_ids], processed_count=len(data["processed"]),
                       slots=slots)
        plots.update(data["plot_metadata"], revision=record["digest"], uploadTime=record["created_at"])
        if data["metrics"] is not None:
            try:
                with open_show_artifact(service, record, kind="metrics") as content:
                    metrics = json.load(content)
            except _STORE_FAILURE:
                deps.log_system_warning("Could not read the project show metrics.", "show")

    return {
        "source": "project",
        "project_id": project_id,
        "workspace_generation": generation,
        "show_revision": record["revision"] if record else None,
        "operational_adoption": False,
        "package": package,
        "plots": plots,
        "metrics": build_metrics_snapshot_payload(
            metrics_available=True, load_saved_metrics_if_current_func=lambda: metrics,
        ),
    }


def project_show_artifact(deps, *, project_id, show_revision, kind, name=None):
    if project_id is None or show_revision is None:
        raise HTTPException(428, "Review the current project show before opening its files.")
    service, current, _, record, _ = _current_review(deps)
    if current != project_id or record is None or record["revision"] != show_revision:
        raise HTTPException(409, "The project or show changed. Open the current review and try again.")

    data = record["payload"]["data"]
    try:
        if kind == "plot":
            stream = open_show_artifact(service, record, kind="plot", name=name)
            return _file_response(stream, "image/jpeg")
        if kind == "source":
            stream = open_show_artifact(service, record, kind="source")
            return _file_response(stream, "application/zip", data["filename"])
        stream = _build_archive(service, record, kind)
        return _file_response(stream, "application/zip", f"{kind}_show.zip")
    except (LookupError, FileNotFoundError):
        raise HTTPException(404, "Project show file not found.") from None
    except _STORE_FAILURE:
        deps.log_system_warning("Could not read a project show artifact.", "show")
        raise HTTPException(503, "Could not read the project show file.") from None


def _build_archive(service, record, kind):
    stream = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
    try:
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for artifact in record["payload"]["data"][kind]:
                name = artifact["name"]
                with open_show_artifact(service, record, kind=kind, name=name) as src, archive.open(name, "w") as dst:
                    shutil.copyfileobj(src, dst)
        stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise


def _file_response(stream, content_type, filename=None):
    headers = dict(_NO_STORE)
    if filename is not None:
        headers["Content-Disposition"] = f"attachment; filename*=utf-8''{quote(filename, safe='')}"

    def body():
        with stream:
            yield from iter(lambda: stream.read(64 * 1024), b"")

    return StreamingResponse(body(), media_type=content_type, headers=headers, background=BackgroundTask(stream.close))
