"""Versioned read-only comparison between station setup and one saved fleet plan."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
from pathlib import Path

from src.project_data.bundles import inline_resource_bundle
from src.project_data.contracts import canonical_bytes, content_digest
from src.project_data.resources import configuration_schema_version
from src.project_data.service import ProjectService

from .station_sources import Inspection, ActiveStationInputs, inspect_station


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
        if station_row is None:
            change, fields = "saved_only", []
        elif saved_row is None:
            change, fields = "station_only", []
        else:
            fields = []
            for key in sorted(station_row.keys() | saved_row.keys()):
                first, second = station_row.get(key), saved_row.get(key)
                # Python considers True and 1 equal. The saved JSON records
                # preserve that distinction, including nested fields.
                changed = canonical_bytes(first) != canonical_bytes(second) if key == "extensions" else first != second
                if changed:
                    fields.append(key)
            if not fields:
                continue
            change = "changed"
        count += 1
        if len(differences) >= MAX_DIFFERENCES:
            continue
        # Keep the exact decimal identity on browsers that parse JSON numbers
        # as IEEE-754 doubles.
        identity = str(hw_id) if hw_id is not None and hw_id > _MAX_JS_INTEGER else hw_id
        differences.append({"hw_id": identity, "change": change, "fields": fields})
    return differences, count


@dataclass(frozen=True)
class StationReview:
    domains: dict[str, Inspection]
    archive: bytes | None
    digest: str | None
    candidate_etag: str | None = None


def _report_plan_limit(inputs, message):
    for source in inputs.values():
        if source.data is not None:
            source.state = "unsupported"
            source.detail = message


def review_station(code_root: Path, mode: str, *, include_custom_fields=False, prepare_copy=True,
                   active_inputs: ActiveStationInputs | None = None) -> StationReview:
    inputs = inspect_station(code_root, mode, include_custom_fields=include_custom_fields, active_inputs=active_inputs)
    inventory = StationReview(inputs, None, None)
    fleet, swarm, origin = (inputs[name].data for name in ("fleet", "swarm", "origin"))
    # First use also produces a reviewed archive. Empty/missing station inputs
    # must still be checked again at download, including an optional origin.
    if all(inputs[key].state in {"missing", "empty"} for key in ("fleet", "swarm")):
        fleet, swarm = [], []
    if fleet is None or swarm is None:
        if swarm:
            inputs["swarm"].detail += " Fleet membership could not be checked against the station fleet."
        return inventory

    version = configuration_schema_version(fleet, origin)
    try:
        plan = ProjectService.validate_resource_payload(
            "fleet-plan", {"fleet": fleet, "swarm": swarm, "origin": origin}, version)
    except ValueError:
        # Individual sources have passed the typed validators. The combined
        # validation additionally checks membership across both domains.
        inputs["swarm"].state = "malformed"
        inputs["swarm"].detail = "One or more relationship records refer to hardware outside the station fleet."
        return inventory
    envelope = {"schema_version": version, "data": plan}
    try:
        plan_digest = content_digest(envelope, ())
    except ValueError:
        _report_plan_limit(inputs, "The combined records exceed the 1 MiB saved project limit.")
        return inventory

    if not prepare_copy or inputs["origin"].state not in {"ready", "missing"}:
        return inventory
    # Bind the bytes, actual source selection, reviewed policy, and interpreted
    # content. Different real/SITL modes and parser outcomes cannot share a copy.
    sources = {key: value for item in inputs.values() for key, value in item.source_digests.items()}
    identity = {"format": "mds-station-copy-v1", "mode": mode, "files": sources,
                "include_custom_fields": include_custom_fields, "plan_digest": plan_digest}
    snapshot_digest = hashlib.sha256(canonical_bytes(identity)).hexdigest()
    try:
        archive, candidate_etag = inline_resource_bundle(
            "station-" + snapshot_digest, "Station setup", "fleet-plan", envelope, with_review_tag=True,
        )
    except ValueError:
        _report_plan_limit(inputs, "These records could not be represented in a portable project bundle.")
        return inventory
    return StationReview(inputs, archive, snapshot_digest, candidate_etag)


def preview_station(code_root: Path, mode: str, project_service: ProjectService | None = None,
                    project_id: str | None = None, *, include_custom_fields=False,
                    active_inputs: ActiveStationInputs | None = None) -> dict:
    """Inspect the explicit station mode. The caller supplies its mode-scoped service."""
    review = review_station(code_root, mode, include_custom_fields=include_custom_fields,
                            prepare_copy=project_id is None, active_inputs=active_inputs)
    record = None
    if project_id is not None:
        if project_service is None:
            raise LookupError("Project not found.")
        record = project_service.get_resource(project_id, "fleet-plan")

    domains = []
    for name, source in review.domains.items():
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
                        "unsupported_fields": source.unsupported_fields, "reviewed_fields": sorted(source.reviewed_fields),
                        "comparison": comparison, "differences": differences,
                        "difference_count": difference_count})
    return {"schema_version": 1, "mode": mode, "project_id": project_id,
            "saved_revision": record["revision"] if record else None, "domains": domains,
            "candidate_etag": review.candidate_etag,
            "snapshot_digest": review.digest if project_id is None else None, "include_custom_fields": include_custom_fields,
            "can_review_custom_fields": any(item.can_review_fields for item in review.domains.values())}
