"""Canonical metadata for a saved standard SkyBrush show package."""

from __future__ import annotations

import math
import re
import unicodedata

from .assets import DEFAULT_MAX_BYTES
from .contracts import digest, label


SHOW_DOMAIN = "skybrush-show"
MAX_SHOW_ASSET_BYTES = DEFAULT_MAX_BYTES
MAX_SHOW_ASSET_TOTAL_BYTES = 1024 * 1024 * 1024
MAX_SHOW_METRICS_BYTES = 16 * 1024 * 1024
# With two plot themes per slot, 512 slots leave room in the existing 1 MiB
# manifest for the object inventory, fleet configuration and origin.
MAX_SHOW_SLOTS = 512
_TRAJECTORY_NAME = re.compile(r"Drone ([1-9][0-9]{0,15})\.csv\Z")


class ShowPackageError(ValueError):
    """The show does not have a complete and consistent set of artifacts."""


class ShowPackageTooLarge(ShowPackageError):
    """The show exceeds the portable artifact limits."""


def source_filename(value: str) -> str:
    name = label(value)
    if (not name.lower().endswith(".zip") or not name[:-4].strip()
            or any(char in "/\\" or unicodedata.category(char).startswith("C") for char in name)):
        raise ShowPackageError("Name the SkyBrush archive with a ZIP filename")
    return name


def trajectory_slot(filename: str) -> int:
    match = _TRAJECTORY_NAME.fullmatch(filename) if isinstance(filename, str) else None
    if match is None or int(match[1]) > 2**53 - 1:
        raise ShowPackageError("SkyBrush trajectories must be named Drone <positive slot>.csv")
    return int(match[1])


def plot_metadata(names: set[str], slots: list[int]) -> dict:
    light_plots = {"combined_drone_paths.jpg"} | {f"drone_{slot}_path.jpg" for slot in slots}
    light_names = sorted(names & light_plots)
    variants = {}
    used = set(light_names)
    for name in light_names:
        variant_names = {"light": name}
        dark_name = f"{name[:-4]}_dark.jpg"
        if dark_name in names:
            variant_names["dark"] = dark_name
            used.add(dark_name)
        variants[name] = variant_names
    if set(light_names) != light_plots or used != names:
        raise ShowPackageError("Plot files must match the show's combined and per-slot views")
    return {"filenames": light_names, "variants": variants}


def show_summary(slot_count: int, duration_ms: float, max_altitude: float) -> dict:
    return {"drone_count": slot_count, "duration_ms": duration_ms,
            "duration_minutes": round(duration_ms / 60_000, 2),
            "duration_seconds": round(duration_ms % 60_000 / 1_000, 2),
            "max_altitude": round(max_altitude, 2)}


def _exact(value, fields):
    if not isinstance(value, dict) or set(value) != fields:
        raise ShowPackageError("Invalid saved SkyBrush show fields")


def _asset(asset, *, max_bytes=MAX_SHOW_ASSET_BYTES):
    _exact(asset, {"name", "sha256", "size_bytes"})
    name, size = asset["name"], asset["size_bytes"]
    if not isinstance(name, str) or not name or len(name) > 160:
        raise ShowPackageError("Invalid SkyBrush asset filename")
    if type(size) is not int or size <= 0:
        raise ShowPackageError("SkyBrush assets must be nonempty")
    if size > max_bytes:
        raise ShowPackageTooLarge("SkyBrush asset exceeds its size limit")
    return {"name": name, "sha256": digest(asset["sha256"]), "size_bytes": size}


def _file_assets(values, *, max_count):
    if not isinstance(values, list) or not 1 <= len(values) <= max_count:
        raise ShowPackageError("Invalid SkyBrush file count")
    result = [_asset(value) for value in values]
    if len({value["name"] for value in result}) != len(values):
        raise ShowPackageError("Duplicate SkyBrush asset filename")
    return sorted(result, key=lambda value: value["name"])


def show_asset_refs(data):
    refs = [data["source"], *data["raw"], *data["processed"], *data["plots"]]
    if data["metrics"] is not None:
        refs.append(data["metrics"])
    return refs


def show_asset_sizes(data):
    sizes = {}
    for asset in show_asset_refs(data):
        checksum, size = asset["sha256"], asset["size_bytes"]
        if sizes.setdefault(checksum, size) != size:
            raise ShowPackageError("SkyBrush assets disagree about the same object size")
    if sum(sizes.values()) > MAX_SHOW_ASSET_TOTAL_BYTES:
        raise ShowPackageTooLarge("SkyBrush assets exceed the aggregate size limit")
    return sizes


def validate_show_payload(payload: dict | list) -> dict:
    _exact(payload, {"filename", "source", "raw", "processed", "plots", "slots",
                     "plot_metadata", "metrics", "summary"})
    filename = source_filename(payload["filename"])
    source = _asset(payload["source"])
    if source["name"] != filename:
        raise ShowPackageError("Archive filename does not match the saved show")
    raw = _file_assets(payload["raw"], max_count=MAX_SHOW_SLOTS)
    processed = _file_assets(payload["processed"], max_count=MAX_SHOW_SLOTS)
    raw_names = {trajectory_slot(value["name"]): value["name"] for value in raw}
    if {value["name"] for value in processed} != set(raw_names.values()):
        raise ShowPackageError("Raw and processed trajectories must cover the same show slots")
    slots = [{"pos_id": pos_id, "raw": name, "processed": name} for pos_id, name in sorted(raw_names.items())]
    reviewed_slots = payload["slots"]
    if (not isinstance(reviewed_slots, list) or any(not isinstance(slot, dict)
            or type(slot.get("pos_id")) is not int for slot in reviewed_slots) or reviewed_slots != slots):
        raise ShowPackageError("SkyBrush slot mapping does not match the saved trajectories")
    plots = _file_assets(payload["plots"], max_count=2 * (MAX_SHOW_SLOTS + 1))
    meta = plot_metadata({value["name"] for value in plots}, sorted(raw_names))
    if payload["plot_metadata"] != meta:
        raise ShowPackageError("Plot metadata does not match the saved plot files")
    metrics = payload["metrics"]
    if metrics is not None:
        metrics = _asset(metrics, max_bytes=MAX_SHOW_METRICS_BYTES)
        if metrics["name"] != "comprehensive_metrics.json":
            raise ShowPackageError("Invalid SkyBrush metrics filename")
    reviewed_summary = payload["summary"]
    _exact(reviewed_summary, {"drone_count", "duration_ms", "duration_minutes", "duration_seconds", "max_altitude"})
    duration, altitude = reviewed_summary["duration_ms"], reviewed_summary["max_altitude"]
    if (type(reviewed_summary["drone_count"]) is not int or any(type(value) not in (int, float)
            or not math.isfinite(value) or value < 0 for value in reviewed_summary.values())):
        raise ShowPackageError("SkyBrush summary values must be finite and nonnegative")
    summary = show_summary(len(slots), float(duration), float(altitude))
    if reviewed_summary != summary or not duration:
        raise ShowPackageError("SkyBrush summary does not match the saved show")
    normalized = {"filename": filename, "source": source, "raw": raw, "processed": processed,
                  "plots": plots, "slots": slots, "plot_metadata": meta, "metrics": metrics, "summary": summary}
    show_asset_sizes(normalized)
    return normalized
