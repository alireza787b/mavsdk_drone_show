"""Versioned read-only comparison between station files and one saved fleet plan."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from src.project_data.contracts import content_digest
from src.project_data.service import ProjectService

from .station_sources import inspect_station


MAX_DIFFERENCES = 50
_MAX_JS_INTEGER = (1 << 53) - 1


def _records(data, domain):
    if domain == "origin":
        if data is None:
            return {}
        origin = dict(data)
        if "timestamp" in origin:
            origin["timestamp"] = datetime.fromisoformat(origin["timestamp"])
        return {None: origin}
    rows = {}
    for row in data:
        if domain == "fleet" and "color" in row:
            row = {**row, "color": row["color"].lower()}
        rows[int(row["hw_id"])] = row
    return rows


def _differences(domain, station, saved):
    left, right = _records(station, domain), _records(saved, domain)
    differences = []
    count = 0
    for hw_id in sorted(left.keys() | right.keys()):
        station_row, saved_row = left.get(hw_id), right.get(hw_id)
        if station_row == saved_row:
            continue
        count += 1
        if len(differences) >= MAX_DIFFERENCES:
            continue
        if station_row is None:
            change, fields = "saved_only", []
        elif saved_row is None:
            change, fields = "station_only", []
        else:
            change = "changed"
            fields = sorted(key for key in station_row.keys() | saved_row.keys()
                            if station_row.get(key) != saved_row.get(key))
        # Keep the exact decimal identity on browsers that parse JSON numbers
        # as IEEE-754 doubles.
        identity = str(hw_id) if hw_id is not None and hw_id > _MAX_JS_INTEGER else hw_id
        differences.append({"hw_id": identity, "change": change, "fields": fields})
    return differences, count


def preview_station(code_root: Path, mode: str, project_service: ProjectService | None = None,
                    project_id: str | None = None) -> dict:
    """Inspect the explicit station mode. The caller supplies its mode-scoped service."""
    inputs = inspect_station(code_root, mode)
    record = None
    if project_id is not None:
        if project_service is None:
            raise LookupError("Project not found.")
        record = project_service.get_resource(project_id, "fleet-plan")

    fleet, swarm, origin = (inputs[name].data for name in ("fleet", "swarm", "origin"))
    if fleet is not None and swarm is not None:
        # A valid swarm in isolation can still refer to hardware absent from
        # this station's fleet. The typed project writer owns this invariant.
        try:
            plan = ProjectService.validate_resource_payload(
                "fleet-plan", {"fleet": fleet, "swarm": swarm, "origin": origin}, 1)
        except ValueError:
            inputs["swarm"].state = "malformed"
            inputs["swarm"].detail = "One or more relationship records refer to hardware outside the station fleet."
        else:
            try:
                content_digest({"schema_version": 1, "data": plan}, ())
            except ValueError:
                for source in inputs.values():
                    if source.data is not None:
                        source.state = "unsupported"
                        source.detail = "The combined records exceed the 1 MiB saved project limit."
    elif swarm:
        inputs["swarm"].detail += " Fleet membership could not be checked against the station fleet."

    domains = []
    for name, source in inputs.items():
        differences, difference_count = [], 0
        if project_id is None:
            comparison = "no_project"
        elif record is None:
            comparison = "no_saved_plan"
        elif source.state not in {"ready", "empty"}:
            comparison = "unavailable"
        else:
            differences, difference_count = _differences(name, source.data, record["payload"]["data"][name])
            comparison = "different" if difference_count else "same"
        domains.append({"domain": name, "state": source.state, "count": source.count,
                        "sources": source.sources, "detail": source.detail,
                        "unsupported_fields": source.unsupported_fields,
                        "comparison": comparison, "differences": differences,
                        "difference_count": difference_count})
    return {"schema_version": 1, "mode": mode, "project_id": project_id,
            "saved_revision": record["revision"] if record else None, "domains": domains}
