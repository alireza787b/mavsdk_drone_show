"""Stage and review a Custom CSV in the current portable project."""

import sqlite3
import tempfile
from pathlib import Path

from fastapi import HTTPException

from project_show import show_file_response
from show_management import CUSTOM_SHOW_REQUIRED_COLUMNS, custom_show_preview_path, show_processing
from src.project_data.contracts import RevisionConflict
from src.project_data.custom_show_resources import (
    MAX_CUSTOM_SHOW_BYTES,
    CustomShowError,
    CustomShowTooLarge,
    custom_source_filename,
    inspect_custom_show_path,
    open_custom_show_artifact,
    read_current_custom_show_workspace,
    save_custom_show,
)


_STORE_FAILURE = (LookupError, OSError, RuntimeError, ValueError, sqlite3.Error)
_THEMES = ("light", "dark")


def _current_review(deps):
    try:
        service = deps.get_project_service()
        return service, *read_current_custom_show_workspace(service)
    except _STORE_FAILURE:
        deps.log_system_warning("Could not read the current project Custom Show.", "show")
        raise HTTPException(503, "Could not read the current project Custom Show.") from None


def _project_identity(project_id, generation, record):
    return {
        "source": "project",
        "project_id": project_id,
        "workspace_generation": generation,
        "show_revision": record["revision"] if record else None,
        "operational_adoption": False,
    }


def empty_custom_show_info():
    return {
        "exists": False,
        "filename": None,
        "row_count": 0,
        "duration_sec": 0,
        "max_altitude": 0,
        "preview_exists": False,
        "preview_themes": {theme: False for theme in _THEMES},
        "execution_mode": "local per-drone replay",
        "required_columns": list(CUSTOM_SHOW_REQUIRED_COLUMNS),
    }


def build_project_custom_show_review(deps):
    _, project_id, generation, record = _current_review(deps)
    result = {**empty_custom_show_info(), **_project_identity(project_id, generation, record)}
    if record is not None:
        data = record["payload"]["data"]
        previews = {theme: theme in data["previews"] for theme in _THEMES}
        result.update(data["summary"], exists=True, filename=data["filename"], sha256=data["source"]["sha256"],
                      preview_exists=previews["light"], preview_themes=previews)
    return result


def import_project_custom_show(deps, upload, *, project_id, expected_generation, expected_revision, actor):
    service, current, generation, record = _current_review(deps)
    if current is None:
        raise HTTPException(409, "Create or restore a project in Mission Config before saving a Custom Show.")
    revision = record["revision"] if record else 0
    if (current, generation, revision) != (project_id, expected_generation, expected_revision):
        raise HTTPException(409, "The project or Custom Show changed. Review the current project before saving.")

    try:
        filename = custom_source_filename(upload.filename or "")
    except ValueError:
        raise HTTPException(400, "Choose a Custom Show CSV file.") from None
    if upload.size is not None and upload.size > MAX_CUSTOM_SHOW_BYTES:
        raise HTTPException(413, "The Custom Show CSV exceeds the project file size limit.")

    try:
        with show_processing(), tempfile.TemporaryDirectory(prefix="mds-project-custom-show-") as temporary:
            csv_path = Path(temporary) / "source.csv"
            remaining = MAX_CUSTOM_SHOW_BYTES + 1
            with csv_path.open("xb") as staged_csv:
                while remaining and (chunk := upload.file.read(min(64 * 1024, remaining))):
                    staged_csv.write(chunk)
                    remaining -= len(chunk)
            if not remaining:
                raise CustomShowTooLarge("The Custom Show CSV exceeds the project file size limit.")
            try:
                points = inspect_custom_show_path(csv_path, include_points=True)["points"]
            except CustomShowTooLarge:
                raise
            except CustomShowError as exc:
                raise HTTPException(400, str(exc)) from None

            previews = {theme: Path(custom_show_preview_path(temporary, theme)) for theme in _THEMES}
            try:
                deps._generate_custom_show_preview(points, str(previews["light"]))
            finally:
                del points
            saved = save_custom_show(
                service, project_id, filename=filename, csv_path=csv_path, previews=previews,
                expected_revision=expected_revision or None, expected_workspace_generation=expected_generation,
                actor=actor,
            )
    except RevisionConflict:
        raise HTTPException(409, "The project or Custom Show changed during processing. Review the current project.") from None
    except CustomShowTooLarge as exc:
        raise HTTPException(413, str(exc)) from None
    except _STORE_FAILURE:
        deps.log_system_error("Could not confirm the project Custom Show import.", "show")
        raise HTTPException(503, "Could not confirm the import. Review the current project Custom Show.") from None

    data = saved["payload"]["data"]
    return {
        **_project_identity(project_id, generation, saved),
        **data["summary"],
        "success": True,
        "message": "Custom Show saved to the project.",
        "filename": data["filename"],
        "sha256": data["source"]["sha256"],
        "preview_generated": True,
        "warnings": [],
        "next_steps": ["Review the preview and path metrics in Design / Setup."],
    }


def project_custom_show_artifact(deps, *, project_id, show_revision, kind):
    if project_id is None or show_revision is None:
        raise HTTPException(428, "Review the current project Custom Show before opening its files.")
    service, current, _, record = _current_review(deps)
    if current != project_id or record is None or record["revision"] != show_revision:
        raise HTTPException(409, "The project or Custom Show changed. Open the current review and try again.")

    try:
        stream = open_custom_show_artifact(service, record, kind=kind)
        if kind == "source":
            return show_file_response(stream, "text/csv", record["payload"]["data"]["filename"])
        return show_file_response(stream, "image/png")
    except (LookupError, FileNotFoundError):
        raise HTTPException(404, "Project Custom Show file not found.") from None
    except _STORE_FAILURE:
        deps.log_system_warning("Could not read a project Custom Show artifact.", "show")
        raise HTTPException(503, "Could not read the project Custom Show file.") from None
