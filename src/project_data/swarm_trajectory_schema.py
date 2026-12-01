"""Portable authored Swarm Trajectory data and artifact contract.

The route is deliberately kept separate from the station's executable
trajectory workspace. A project revision contains the authored route, an
optional mission layout, and hashes for any source or generated artifacts.
It does not publish to Git or imply that a station has adopted the route.
"""

from __future__ import annotations

import copy
import math
import re
from typing import Any

from src.smart_swarm_contract import SwarmMember, normalize_topology

from .assets import DEFAULT_MAX_BYTES
from .contracts import canonical_bytes, digest, label


SWARM_TRAJECTORY_DOMAIN = "swarm-trajectory"
MAX_TRAJECTORY_WAYPOINTS = 100_000
MAX_TRAJECTORY_ASSETS = 10_000
MAX_TRAJECTORY_ASSET_BYTES = DEFAULT_MAX_BYTES
MAX_TRAJECTORY_TOTAL_BYTES = 1024 * 1024 * 1024
_REVISION = re.compile(r"[0-9a-f]{64}\Z")


class SwarmTrajectoryError(ValueError):
    """The authored route or one of its pinned artifacts is invalid."""


def _finite(value: Any, field: str, *, minimum: float | None = None,
            maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SwarmTrajectoryError(f"Trajectory {field} must be a finite number")
    try:
        number = float(value)
    except OverflowError:
        raise SwarmTrajectoryError(f"Trajectory {field} must be a finite number") from None
    if not math.isfinite(number):
        raise SwarmTrajectoryError(f"Trajectory {field} must be a finite number")
    if minimum is not None and number < minimum:
        raise SwarmTrajectoryError(f"Trajectory {field} is below its minimum")
    if maximum is not None and number > maximum:
        raise SwarmTrajectoryError(f"Trajectory {field} is above its maximum")
    return number


def _asset(value: Any) -> dict:
    if not isinstance(value, dict) or set(value) != {"name", "sha256", "size_bytes"}:
        raise SwarmTrajectoryError("Each trajectory artifact must identify its name, digest and size")
    name = label(value["name"])
    if "/" in name or "\\" in name:
        raise SwarmTrajectoryError("Trajectory artifact names must be plain filenames")
    size = value["size_bytes"]
    if type(size) is not int or size <= 0 or size > MAX_TRAJECTORY_ASSET_BYTES:
        raise SwarmTrajectoryError("Trajectory artifact size is outside the supported limit")
    return {"name": name, "sha256": digest(value["sha256"]), "size_bytes": size}


def _assets(values: Any, field: str) -> list[dict]:
    if not isinstance(values, list) or len(values) > MAX_TRAJECTORY_ASSETS:
        raise SwarmTrajectoryError(f"Invalid trajectory {field} artifact list")
    result = [_asset(value) for value in values]
    if len({item["name"] for item in result}) != len(result):
        raise SwarmTrajectoryError(f"Trajectory {field} contains duplicate artifact names")
    return sorted(result, key=lambda item: item["name"])


def trajectory_asset_refs(data: dict) -> list[dict]:
    refs = []
    if data["source"] is not None:
        refs.append(data["source"])
    refs.extend(data["outputs"]["processed"])
    refs.extend(data["outputs"]["plots"])
    if data["outputs"]["session"] is not None:
        refs.append(data["outputs"]["session"])
    return refs


def trajectory_asset_sizes(data: dict) -> dict[str, int]:
    sizes: dict[str, int] = {}
    for item in trajectory_asset_refs(data):
        if sizes.setdefault(item["sha256"], item["size_bytes"]) != item["size_bytes"]:
            raise SwarmTrajectoryError("Trajectory artifacts disagree about the same object size")
    if sum(sizes.values()) > MAX_TRAJECTORY_TOTAL_BYTES:
        raise SwarmTrajectoryError("Trajectory artifacts exceed the aggregate size limit")
    return sizes


def _route(value: Any) -> dict:
    if not isinstance(value, dict) or "format" not in value or "waypoints" not in value:
        raise SwarmTrajectoryError("A trajectory route requires a format and waypoints")
    route = copy.deepcopy(value)
    route["format"] = label(route["format"], maximum=80)
    waypoints = route["waypoints"]
    if not isinstance(waypoints, list) or not 1 <= len(waypoints) <= MAX_TRAJECTORY_WAYPOINTS:
        raise SwarmTrajectoryError("A trajectory route must contain between one and 100000 waypoints")
    normalized = []
    previous_time = -1.0
    for index, value in enumerate(waypoints):
        if not isinstance(value, dict):
            raise SwarmTrajectoryError(f"Waypoint {index + 1} must be an object")
        waypoint = copy.deepcopy(value)
        waypoint["latitude"] = _finite(value.get("latitude"), "latitude", minimum=-90, maximum=90)
        waypoint["longitude"] = _finite(value.get("longitude"), "longitude", minimum=-180, maximum=180)
        waypoint["altitude"] = _finite(value.get("altitude"), "altitude")
        time_value = value.get("timeFromStart", value.get("time"))
        waypoint["timeFromStart"] = _finite(time_value, "timeFromStart", minimum=0)
        if waypoint["timeFromStart"] < previous_time:
            raise SwarmTrajectoryError("Waypoint arrival times must be nondecreasing")
        previous_time = waypoint["timeFromStart"]
        normalized.append(waypoint)
    route["waypoints"] = normalized
    canonical_bytes(route)
    return route


def _layout(value: Any) -> dict | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"revision", "assignments"}:
        raise SwarmTrajectoryError("A mission layout requires its reviewed revision and assignments")
    if not isinstance(value["revision"], str) or _REVISION.fullmatch(value["revision"]) is None:
        raise SwarmTrajectoryError("Mission layout revision must be a SHA-256 digest")
    try:
        assignments = normalize_topology([
            SwarmMember.model_validate(row, strict=True).model_dump() for row in value["assignments"]
        ])
    except (TypeError, ValueError) as exc:
        raise SwarmTrajectoryError("Mission layout assignments are invalid") from exc
    return {"revision": value["revision"], "assignments": assignments}


def validate_swarm_trajectory_payload(payload: dict | list) -> dict:
    """Return canonical authored route data without reading station files."""
    if not isinstance(payload, dict) or set(payload) != {"name", "route", "layout", "source", "outputs", "summary"}:
        raise SwarmTrajectoryError("Invalid saved Swarm Trajectory fields")
    name = label(payload["name"])
    route = _route(payload["route"])
    layout = _layout(payload["layout"])
    source = None if payload["source"] is None else _asset(payload["source"])
    outputs = payload["outputs"]
    if not isinstance(outputs, dict) or set(outputs) != {"processed", "plots", "session"}:
        raise SwarmTrajectoryError("Invalid generated trajectory outputs")
    processed = _assets(outputs["processed"], "processed")
    plots = _assets(outputs["plots"], "plots")
    session = None if outputs["session"] is None else _asset(outputs["session"])
    summary = copy.deepcopy(payload["summary"])
    if not isinstance(summary, dict):
        raise SwarmTrajectoryError("Trajectory summary must be an object")
    canonical_bytes(summary)
    normalized = {
        "name": name,
        "route": route,
        "layout": layout,
        "source": source,
        "outputs": {"processed": processed, "plots": plots, "session": session},
        "summary": summary,
    }
    trajectory_asset_sizes(normalized)
    return normalized


def prepare_trajectory_edit(proposed: dict, previous: dict | None) -> dict:
    """Edit authored inputs. Only the import path may introduce artifact references."""
    data = validate_swarm_trajectory_payload(proposed)
    empty_outputs = {"processed": [], "plots": [], "session": None}
    original = previous["source"] if previous else None
    reviewed_outputs = previous["outputs"] if previous else empty_outputs
    if data["source"] != original or data["outputs"] != reviewed_outputs:
        raise SwarmTrajectoryError("File references must match the reviewed route.")
    if previous and all(canonical_bytes(data[key]) == canonical_bytes(previous[key])
                        for key in ("route", "layout")):
        data["summary"] = previous["summary"]
    else:
        data["outputs"] = empty_outputs
        data["summary"] = {"waypoint_count": len(data["route"]["waypoints"])}
    return data


def verify_swarm_trajectory_artifacts(data: dict, open_asset) -> None:
    """Read every pinned object through the verified asset store."""
    for checksum, size in trajectory_asset_sizes(data).items():
        with open_asset({"sha256": checksum, "size_bytes": size}):
            pass
