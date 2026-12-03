"""Typed metadata and artifact verification for a project's Custom Show."""

import io
import sys
import unicodedata

from .contracts import canonical_bytes, digest, label
from .custom_show_csv import (
    CUSTOM_SHOW_PATH_METRICS, CustomShowError, CustomShowTooLarge, inspect_custom_show_stream,
)


CUSTOM_SHOW_DOMAIN = "custom-show"
MAX_CUSTOM_SHOW_BYTES = 16 * 1024 * 1024
MAX_CUSTOM_SHOW_ROWS = 250_000
CUSTOM_PREVIEW_NAMES = {"light": "trajectory_plot.png", "dark": "trajectory_plot_dark.png"}
_SUMMARY_FIELDS = {"row_count", "duration_sec", "max_altitude", *CUSTOM_SHOW_PATH_METRICS}


def custom_source_filename(value):
    try:
        name = label(value)
    except ValueError as exc:
        raise CustomShowError("Name the Custom Show source with a CSV filename") from exc
    if (not name.lower().endswith(".csv") or not name[:-4].strip()
            or any(char in "/\\" or unicodedata.category(char).startswith("C") for char in name)):
        raise CustomShowError("Name the Custom Show source with a CSV filename")
    return name


def _checked_asset(asset, name):
    if not isinstance(asset, dict) or set(asset) != {"name", "sha256", "size_bytes"} or asset["name"] != name:
        raise CustomShowError("Invalid Custom Show artifact reference")
    size = asset["size_bytes"]
    if type(size) is not int or size <= 0:
        raise CustomShowError("Custom Show assets must be nonempty")
    if size > MAX_CUSTOM_SHOW_BYTES:
        raise CustomShowTooLarge("Custom Show assets cannot exceed 16 MiB")
    return {"name": name, "sha256": digest(asset["sha256"]), "size_bytes": size}


def custom_show_asset_sizes(data):
    sizes = {}
    for asset in (data["source"], *data["previews"].values()):
        checksum, size = asset["sha256"], asset["size_bytes"]
        if sizes.setdefault(checksum, size) != size:
            raise CustomShowError("Custom Show artifacts disagree about an object size")
    return sizes


def _checked_summary(summary):
    if not isinstance(summary, dict) or set(summary) != _SUMMARY_FIELDS:
        raise CustomShowError("Invalid Custom Show summary fields")
    count, paths = summary["row_count"], summary["path_count"]
    if type(count) is not int or not 1 <= count <= MAX_CUSTOM_SHOW_ROWS or type(paths) is not int or paths != 1:
        raise CustomShowError("A Custom Show must contain exactly one path with a valid sample count")

    checked = {"row_count": count, "path_count": paths}
    for key in sorted(_SUMMARY_FIELDS - set(checked)):
        value = summary[key]
        if value is None and key in {"max_height_above_start_m", "max_distance_from_start_m", "max_speed_m_s"}:
            checked[key] = None
        elif type(value) in (int, float) and 0 <= value <= sys.float_info.max:
            checked[key] = round(float(value), 2)
        else:
            raise CustomShowError("Custom Show metrics must be finite and nonnegative")
    return checked


def validate_custom_show_payload(payload):
    if not isinstance(payload, dict) or set(payload) != {"filename", "source", "previews", "summary"}:
        raise CustomShowError("Invalid saved Custom Show fields")
    filename = custom_source_filename(payload["filename"])
    source = _checked_asset(payload["source"], filename)
    previews = payload["previews"]
    if not isinstance(previews, dict) or set(previews) != set(CUSTOM_PREVIEW_NAMES):
        raise CustomShowError("Custom Show requires light and dark preview images")
    data = {"filename": filename, "source": source, "summary": _checked_summary(payload["summary"]),
            "previews": {theme: _checked_asset(previews[theme], name) for theme, name in CUSTOM_PREVIEW_NAMES.items()}}
    custom_show_asset_sizes(data)
    return data


def inspect_custom_show_artifact(stream, *, include_points=False):
    text = io.TextIOWrapper(stream, encoding="utf-8-sig", newline="")
    try:
        return inspect_custom_show_stream(text, include_points=include_points, max_rows=MAX_CUSTOM_SHOW_ROWS,
                                          preview_points_only=True)
    finally:
        text.detach()


def verify_custom_show_preview(stream):
    from PIL import Image

    try:
        with Image.open(stream, formats=("PNG",)) as image:
            if image.width * image.height > 16_000_000 or image.n_frames != 1:
                raise CustomShowError("Custom Show previews require a bounded still PNG image")
            image.verify()
        stream.seek(0)
        with Image.open(stream, formats=("PNG",)) as image:
            image.load()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise CustomShowError("Invalid Custom Show preview image") from exc


def verify_custom_show_artifacts(data, open_asset):
    with open_asset(data["source"]) as stream:
        summary = inspect_custom_show_artifact(stream)
    if canonical_bytes(summary) != canonical_bytes(data["summary"]):
        raise CustomShowError("Saved Custom Show summary differs from its CSV samples")
    for asset in data["previews"].values():
        with open_asset(asset) as stream:
            verify_custom_show_preview(stream)
