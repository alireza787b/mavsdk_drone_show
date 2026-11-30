"""Save and read a project's portable Custom Show review artifacts."""

from pathlib import Path

from . import workspace
from .assets import AssetTooLargeError
from .custom_show_csv import CustomShowError, CustomShowTooLarge
from .custom_show_schema import (
    CUSTOM_PREVIEW_NAMES, CUSTOM_SHOW_DOMAIN, MAX_CUSTOM_SHOW_BYTES, MAX_CUSTOM_SHOW_ROWS,
    custom_show_asset_sizes, custom_source_filename, inspect_custom_show_artifact,
)
from .show_artifacts import open_regular, open_verified_asset
from .show_resources import check_show_save_base


def _check_size(size):
    if size <= 0:
        raise CustomShowError("Custom Show artifacts must be nonempty")
    if size > MAX_CUSTOM_SHOW_BYTES:
        raise CustomShowTooLarge("Custom Show assets cannot exceed 16 MiB")


def inspect_custom_show_path(csv_path: Path, *, include_points=True) -> dict:
    """Inspect a staged project CSV within the portable source and sample limits."""
    with open_regular(Path(csv_path)) as (stream, size):
        _check_size(size)
        return inspect_custom_show_artifact(stream, include_points=include_points)


def _store_asset(assets, stream, size, name):
    _check_size(size)
    try:
        item = assets.put(stream, max_bytes=size)
    except AssetTooLargeError as exc:
        raise CustomShowError("Custom Show artifact changed while saving") from exc
    if item.size_bytes != size:
        raise CustomShowError("Custom Show artifact changed while saving")
    return {"name": name, "size_bytes": size, "sha256": item.sha256}


def save_custom_show(service, project_id: str, *, filename: str, csv_path: Path, previews: dict[str, Path],
                     expected_revision: int | None, expected_workspace_generation: int, actor: str) -> dict:
    """Commit a complete new review revision after verifying its immutable objects."""
    check_show_save_base(service.catalog, project_id, expected_workspace_generation, expected_revision,
                         domain=CUSTOM_SHOW_DOMAIN)
    filename = custom_source_filename(filename)
    if not isinstance(previews, dict) or set(previews) != set(CUSTOM_PREVIEW_NAMES):
        raise CustomShowError("Custom Show requires light and dark preview images")
    with open_regular(Path(csv_path)) as (stream, size):
        _check_size(size)
        summary = inspect_custom_show_artifact(stream)
        stream.seek(0)
        source = _store_asset(service.assets, stream, size, filename)
    preview_assets = {}
    for theme, path in previews.items():
        with open_regular(Path(path)) as (stream, size):
            preview_assets[theme] = _store_asset(service.assets, stream, size, CUSTOM_PREVIEW_NAMES[theme])
    payload = {"filename": filename, "source": source, "previews": preview_assets, "summary": summary}
    return service.save_resource(
        project_id, CUSTOM_SHOW_DOMAIN, payload, actor=actor, asset_digests=tuple(custom_show_asset_sizes(payload)),
        expected_revision=expected_revision, expected_workspace_generation=expected_workspace_generation,
    )


def read_custom_show(service, project_id: str, *, revision: int | None = None) -> dict | None:
    if revision is None:
        record = service.catalog.get_current(project_id, CUSTOM_SHOW_DOMAIN)
    else:
        record = service.catalog.get_revision(project_id, CUSTOM_SHOW_DOMAIN, revision)
    return service.validate_record(record, verify_assets=False) if record is not None else None


def read_current_custom_show_workspace(service) -> tuple[str | None, int, dict | None]:
    """Read current project identity and its Custom Show head from the same snapshot."""
    if service is None:
        return None, 0, None
    catalog = service.catalog
    with catalog._transaction(write=False):
        generation, project_id = workspace.selection(catalog)
        if project_id is None:
            return None, generation, None
        record = catalog.get_current(project_id, CUSTOM_SHOW_DOMAIN)
    return project_id, generation, service.validate_record(record, verify_assets=False) if record else None


def open_custom_show_artifact(service, record: dict, *, kind: str):
    """Open one verified source or preview object from a previously validated record."""
    if record["domain"] != CUSTOM_SHOW_DOMAIN:
        raise ValueError("Expected a Custom Show revision")
    data = record["payload"]["data"]
    asset = data["source"] if kind == "source" else data["previews"].get(kind)
    if asset is None:
        raise FileNotFoundError("No such Custom Show artifact")
    return open_verified_asset(service.assets, asset)


__all__ = ["CUSTOM_SHOW_DOMAIN", "MAX_CUSTOM_SHOW_BYTES", "MAX_CUSTOM_SHOW_ROWS", "CustomShowError",
           "CustomShowTooLarge", "custom_source_filename", "inspect_custom_show_path", "open_custom_show_artifact",
           "read_current_custom_show_workspace", "read_custom_show", "save_custom_show"]
