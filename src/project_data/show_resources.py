"""Save and read a project's standard SkyBrush package without operational adoption."""

from __future__ import annotations

from pathlib import Path

from . import workspace
from .assets import AssetTooLargeError
from .contracts import RevisionConflict, revision_number
from .show_artifacts import inspect_csv, open_regular, open_verified_asset, stage_show_archive
from .show_package_schema import (
    MAX_SHOW_ASSET_BYTES, MAX_SHOW_ASSET_TOTAL_BYTES, MAX_SHOW_METRICS_BYTES, MAX_SHOW_SLOTS, SHOW_DOMAIN,
    ShowPackageError, ShowPackageTooLarge, plot_metadata, show_asset_sizes, show_summary,
    source_filename, trajectory_slot,
)


def _put_file(assets, stream, name, size, size_limit):
    if size <= 0:
        raise ShowPackageError(f"SkyBrush artifact {name} is empty")
    if size > size_limit:
        raise ShowPackageTooLarge(f"SkyBrush artifact {name} exceeds its size limit")
    try:
        asset = assets.put(stream, max_bytes=size)
    except AssetTooLargeError as exc:
        raise ShowPackageTooLarge(f"SkyBrush artifact {name} exceeds its size limit") from exc
    if asset.size_bytes != size:
        raise ShowPackageError(f"SkyBrush artifact {name} changed while saving")
    return {"name": name, "sha256": asset.sha256, "size_bytes": asset.size_bytes}


def check_show_save_base(catalog, project_id, generation, revision, *, domain):
    if type(generation) is not int or generation <= 0:
        raise RevisionConflict("Choose the station project before importing a show")
    if revision is not None:
        revision_number(revision)
    with catalog._transaction(write=False):
        workspace.check_edit(catalog, project_id, generation)
        current = catalog.get_current(project_id, domain)
        if (current["revision"] if current else None) != revision:
            raise RevisionConflict("The project show changed since review")


def save_show_package(service, project_id: str, *, filename: str, archive_path: Path,
                      raw_dir: Path, processed_dir: Path, plots_dir: Path,
                      expected_revision: int | None, expected_workspace_generation: int,
                      actor: str, metrics_path: Path | None = None) -> dict:
    """Publish one typed revision after validating the artifacts of a staged import."""
    check_show_save_base(service.catalog, project_id, expected_workspace_generation, expected_revision, domain=SHOW_DOMAIN)
    filename = source_filename(filename)
    raw_paths = sorted(Path(raw_dir).iterdir())
    processed_paths = sorted(Path(processed_dir).iterdir())
    plots_paths = sorted(Path(plots_dir).iterdir())
    slots = sorted((trajectory_slot(path.name), path.name) for path in raw_paths)
    if len(slots) > MAX_SHOW_SLOTS:
        raise ShowPackageTooLarge(f"SkyBrush packages support up to {MAX_SHOW_SLOTS} show slots")
    if not slots or {name for _, name in slots} != {path.name for path in processed_paths}:
        raise ShowPackageError("Raw and processed trajectories must cover the same show slots")
    meta = plot_metadata({path.name for path in plots_paths}, [pos_id for pos_id, _ in slots])
    artifact_paths = [Path(archive_path), *raw_paths, *processed_paths, *plots_paths]
    if metrics_path is not None:
        artifact_paths.append(Path(metrics_path))
    if sum(path.stat(follow_symlinks=False).st_size for path in artifact_paths) > MAX_SHOW_ASSET_TOTAL_BYTES:
        raise ShowPackageTooLarge("SkyBrush assets exceed the aggregate size limit")

    def put(path, name=None, *, limit=MAX_SHOW_ASSET_BYTES):
        with open_regular(path) as (stream, size):
            return _put_file(service.assets, stream, name or path.name, size, limit)

    source = put(Path(archive_path), filename)
    raw = []
    duration, altitude = 0.0, 0.0
    for path in raw_paths:
        with open_regular(path) as (stream, size):
            if size > MAX_SHOW_ASSET_BYTES:
                raise ShowPackageTooLarge(f"SkyBrush trajectory {path.name} exceeds its size limit")
            duration_ms, max_altitude = inspect_csv(stream, path.name)
            stream.seek(0)
            raw.append(_put_file(service.assets, stream, path.name, size, MAX_SHOW_ASSET_BYTES))
        duration, altitude = max(duration, duration_ms), max(altitude, max_altitude)
    data = {"filename": filename, "source": source, "raw": raw,
            "processed": [put(path) for path in processed_paths], "plots": [put(path) for path in plots_paths],
            "slots": [{"pos_id": pos_id, "raw": name, "processed": name} for pos_id, name in slots],
            "plot_metadata": meta, "summary": show_summary(len(slots), duration, altitude),
            "metrics": put(Path(metrics_path), "comprehensive_metrics.json", limit=MAX_SHOW_METRICS_BYTES)
            if metrics_path is not None else None}
    return service.save_resource(
        project_id, SHOW_DOMAIN, data, actor=actor, asset_digests=tuple(show_asset_sizes(data)),
        expected_revision=expected_revision, expected_workspace_generation=expected_workspace_generation,
    )


def read_show_package(service, project_id: str, *, revision: int | None = None) -> dict | None:
    """Read immutable package metadata and verify the record digest without opening its artifacts."""
    if revision is None:
        record = service.catalog.get_current(project_id, SHOW_DOMAIN)
    else:
        record = service.catalog.get_revision(project_id, SHOW_DOMAIN, revision)
    return service.validate_record(record, verify_assets=False) if record is not None else None


def read_current_show_workspace(service) -> tuple[str | None, int, dict | None, list]:
    """Return project, workspace generation, show metadata and fleet from one read snapshot."""
    if service is None:
        return None, 0, None, []
    catalog = service.catalog
    with catalog._transaction(write=False):
        generation, project_id = workspace.selection(catalog)
        if project_id is None:
            return None, generation, None, []
        show = catalog.get_current(project_id, SHOW_DOMAIN)
        fleet_plan = catalog.get_current(project_id, "fleet-plan")
    record = service.validate_record(show, verify_assets=False) if show else None
    fleet = service.validate_record(fleet_plan, verify_assets=False)["payload"]["data"]["fleet"] if fleet_plan else []
    return project_id, generation, record, fleet


def open_show_artifact(service, record: dict, *, kind: str, name: str | None = None):
    """Open one artifact of an already validated show record. The caller closes the reader."""
    if record["domain"] != SHOW_DOMAIN:
        raise ValueError("Expected a standard SkyBrush show revision")
    data = record["payload"]["data"]
    if kind in {"source", "metrics"}:
        asset = data[kind]
        if asset is None or name not in (None, asset["name"]):
            raise FileNotFoundError("No such SkyBrush artifact")
        return open_verified_asset(service.assets, asset)
    field = {"raw": "raw", "processed": "processed", "plot": "plots"}.get(kind)
    if field is None:
        raise ValueError("Unknown SkyBrush artifact type")
    for asset in data[field]:
        if asset["name"] == name:
            return open_verified_asset(service.assets, asset)
    raise FileNotFoundError("No such SkyBrush artifact")


__all__ = ["SHOW_DOMAIN", "MAX_SHOW_ASSET_BYTES", "MAX_SHOW_ASSET_TOTAL_BYTES",
           "ShowPackageError", "ShowPackageTooLarge", "open_show_artifact", "read_current_show_workspace",
           "read_show_package", "save_show_package", "stage_show_archive"]
