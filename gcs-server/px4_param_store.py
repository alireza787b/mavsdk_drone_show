"""GCS-side PX4 parameter snapshot orchestration."""

from __future__ import annotations

import json
import threading
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import requests
from node_http_sync import request_node, UNREVIEWED_CONNECTION

from src.drone_api_routes import DRONE_PX4_PARAMS_SNAPSHOT_REFRESH_ROUTE
from src.px4_param_models import (
    Px4ParamDiffEntry,
    Px4ParamDiffRequest,
    Px4ParamDiffResponse,
    Px4ParamFleetSnapshotError,
    Px4ParamFleetSnapshotRequest,
    Px4ParamFleetSnapshotResponse,
    Px4ParamImportRequest,
    Px4ParamImportResponse,
    Px4ParamImportWarning,
    Px4ParamPatchEntry,
    Px4ParamPatchJobRequest,
    Px4ParamPolicyResponse,
    Px4ParamProfileListResponse,
    Px4ParamProfileResponse,
    Px4ParamProfileSummary,
    Px4ParamSnapshotResponse,
    Px4ParamSnapshotRowsResponse,
)
from src.px4_params.service import Px4ParamService
from src.px4_param_values import parameter_values_match


_SNAPSHOT_STORE: dict[str, Px4ParamSnapshotResponse] = {}
_SNAPSHOT_STORE_LOCK = threading.Lock()
_MAV_PARAM_INT_TYPES = {1, 2, 3, 4, 5, 6, 7, 8}
_MAV_PARAM_FLOAT_TYPES = {9, 10}


def build_px4_param_policy_payload(params: Any) -> Px4ParamPolicyResponse:
    return Px4ParamService(params, hw_id="gcs").build_policy()


def _resolve_profile_dir(params: Any) -> Path:
    configured = getattr(params, "PX4_PARAMETER_PROFILE_DIR", "profiles/px4_params")
    path = Path(str(configured))
    if path.is_absolute():
        return path
    return Path(__file__).resolve().parents[1] / path


def _load_profile_file(profile_path: Path) -> Px4ParamProfileResponse:
    payload = json.loads(profile_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Profile {profile_path.name} must contain a JSON object")

    profile_id = str(payload.get("profile_id") or profile_path.stem).strip().lower().replace(" ", "_")
    if profile_id != profile_path.stem:
        raise ValueError(
            f"Profile id {profile_id!r} must match filename {profile_path.stem!r}"
        )

    payload = {
        **payload,
        "profile_id": profile_id,
        "updated_at": int(profile_path.stat().st_mtime * 1000),
    }
    return Px4ParamProfileResponse.model_validate(payload)


def list_repo_profiles(params: Any) -> Px4ParamProfileListResponse:
    profile_dir = _resolve_profile_dir(params)
    if not profile_dir.exists():
        return Px4ParamProfileListResponse(
            profiles=[],
            total_profiles=0,
            timestamp=int(time.time() * 1000),
        )

    profiles: list[Px4ParamProfileSummary] = []
    for profile_path in sorted(profile_dir.glob("*.json")):
        if not profile_path.is_file():
            continue
        profile = _load_profile_file(profile_path)
        profiles.append(
            Px4ParamProfileSummary(
                profile_id=profile.profile_id,
                name=profile.name,
                description=profile.description,
                source=profile.source,
                recommended_scope=profile.recommended_scope,
                tags=profile.tags,
                entry_count=len(profile.entries),
                updated_at=profile.updated_at,
            )
        )

    return Px4ParamProfileListResponse(
        profiles=profiles,
        total_profiles=len(profiles),
        timestamp=int(time.time() * 1000),
    )


def get_repo_profile(params: Any, profile_id: str) -> Px4ParamProfileResponse | None:
    normalized_profile_id = str(profile_id or "").strip().lower().replace(" ", "_")
    if not normalized_profile_id:
        return None

    profile_path = _resolve_profile_dir(params) / f"{normalized_profile_id}.json"
    if not profile_path.exists() or not profile_path.is_file():
        return None
    return _load_profile_file(profile_path)


def save_snapshot(snapshot: Px4ParamSnapshotResponse) -> None:
    with _SNAPSHOT_STORE_LOCK:
        _SNAPSHOT_STORE[snapshot.snapshot.snapshot_id] = snapshot
        while len(_SNAPSHOT_STORE) > 128:
            _SNAPSHOT_STORE.pop(next(iter(_SNAPSHOT_STORE)))


def get_snapshot(snapshot_id: str) -> Px4ParamSnapshotResponse | None:
    with _SNAPSHOT_STORE_LOCK:
        return _SNAPSHOT_STORE.get(snapshot_id)


def build_snapshot_rows_response(snapshot_id: str) -> Px4ParamSnapshotRowsResponse | None:
    snapshot = get_snapshot(snapshot_id)
    if snapshot is None:
        return None
    return Px4ParamSnapshotRowsResponse(
        snapshot_id=snapshot.snapshot.snapshot_id,
        rows=snapshot.rows,
        total_rows=len(snapshot.rows),
        timestamp=int(time.time() * 1000),
    )


def fetch_snapshots_for_targets(deps: Any, request: Px4ParamFleetSnapshotRequest) -> Px4ParamFleetSnapshotResponse:
    drones = deps.load_config()
    lookup = {str(drone["hw_id"]): drone for drone in drones}
    snapshots = []
    errors = []
    # Allow for companion transport setup and optional vehicle metadata before bulk read.
    bulk_timeout_sec = float(getattr(deps.Params, "PX4_PARAMETER_MAVLINK_SNAPSHOT_TIMEOUT_SEC", 45.0))
    timeout_sec = max(
        float(getattr(deps.Params, "PX4_PARAMETER_HTTP_TIMEOUT_SEC", 20.0)),
        bulk_timeout_sec + 30.0,
    )
    port = int(getattr(deps.Params, "drone_api_port", 7070))

    for hw_id in request.hw_ids:
        drone = lookup.get(str(hw_id))
        if drone is None:
            errors.append(Px4ParamFleetSnapshotError(hw_id=str(hw_id), error="Target drone not found in config"))
            continue

        ip = str(drone.get("ip", "")).strip()
        if not ip:
            errors.append(Px4ParamFleetSnapshotError(hw_id=str(hw_id), error="Target drone has no configured IP"))
            continue

        url = f"http://{ip}:{port}{DRONE_PX4_PARAMS_SNAPSHOT_REFRESH_ROUTE}"
        try:
            snapshot_body = _request_json(
                "post",
                url,
                timeout_sec=timeout_sec,
                payload={"component_id": request.component_id},
                hw_id=str(hw_id), primary_ip=ip,
            )
            snapshot = Px4ParamSnapshotResponse.model_validate(snapshot_body)
            if snapshot.snapshot.hw_id != str(hw_id) or snapshot.snapshot.component_id != request.component_id:
                raise ValueError("PX4 snapshot aircraft/component identity does not match the requested target")
            if any(row.component_id != request.component_id for row in snapshot.rows):
                raise ValueError("PX4 snapshot contains an unexpected component")
            save_snapshot(snapshot)
            snapshots.append(snapshot)
        except requests.RequestException as exc:
            errors.append(Px4ParamFleetSnapshotError(hw_id=str(hw_id), error=str(exc)))
        except Exception as exc:
            errors.append(Px4ParamFleetSnapshotError(hw_id=str(hw_id), error=str(exc)))

    return Px4ParamFleetSnapshotResponse(
        snapshots=snapshots,
        errors=errors,
        total_targets=len(request.hw_ids),
        timestamp=int(time.time() * 1000),
    )


def _resolve_target_drone(deps: Any, hw_id: str) -> dict[str, Any] | None:
    drones = deps.load_config()
    lookup = {str(drone["hw_id"]): drone for drone in drones}
    return lookup.get(str(hw_id))


def _build_drone_api_url(ip: str, port: int, route: str) -> str:
    return f"http://{ip}:{port}{route}"


def _response_error_message(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return f"HTTP {response.status_code}: non-JSON error response from target omitted"

    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, dict):
            message = detail.get("message") or detail.get("error")
            if message:
                return str(message)
            return json.dumps(detail, sort_keys=True)
        if isinstance(detail, str) and detail.strip():
            return detail.strip()

        error = payload.get("error") or payload.get("message")
        if error:
            return str(error)

    return f"HTTP {response.status_code}"


def _request_json(method: str, url: str, *, timeout_sec: float, payload: dict[str, Any] | None = None,
                  hw_id=None, primary_ip=None, connection_revision=UNREVIEWED_CONNECTION) -> dict[str, Any]:
    response = (request_node(method, url, hw_id=hw_id, primary_ip=primary_ip,
                            expected_revision=connection_revision, json=payload, timeout=timeout_sec)
                if hw_id is not None else requests.request(method, url, json=payload, timeout=timeout_sec))
    if not response.ok:
        raise requests.HTTPError(_response_error_message(response), response=response)
    return response.json()


def run_patch_job_for_targets(deps: Any, request: Px4ParamPatchJobRequest):
    """Compatibility entry point; the durable review engine is the sole writer."""
    from px4_param_job_models import JobRequest
    from px4_param_jobs import get_px4_param_engine

    return get_px4_param_engine(deps).submit(JobRequest.model_validate(request.model_dump(mode="json")))


def import_qgc_parameter_file(request: Px4ParamImportRequest) -> Px4ParamImportResponse:
    entries: list[Px4ParamPatchEntry] = []
    warnings: list[Px4ParamImportWarning] = []
    skipped_count = 0

    for line_number, raw_line in enumerate(str(request.content).splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        parts = [part.strip() for part in line.split("\t")]
        if len(parts) != 5:
            parts = [part.strip() for part in line.split(",")]
        if len(parts) != 5:
            warnings.append(Px4ParamImportWarning(line=line_number, message="Skipping malformed parameter file row"))
            skipped_count += 1
            continue

        _, component_id_raw, name, value_raw, type_raw = parts
        try:
            component_id = int(component_id_raw)
            mav_type = int(type_raw)
        except ValueError:
            warnings.append(Px4ParamImportWarning(line=line_number, message="Skipping row with invalid component/type columns"))
            skipped_count += 1
            continue

        if mav_type in _MAV_PARAM_INT_TYPES:
            try:
                number = Decimal(value_raw)
                if not number.is_finite() or number != number.to_integral_value():
                    raise ValueError("integer parameter requires a whole finite value")
                value = int(number)
                value_type = "int"
            except (ValueError, InvalidOperation):
                warnings.append(Px4ParamImportWarning(line=line_number, message=f"Skipping {name}: invalid integer value"))
                skipped_count += 1
                continue
        elif mav_type in _MAV_PARAM_FLOAT_TYPES:
            try:
                value = float(value_raw)
                value_type = "float"
            except ValueError:
                warnings.append(Px4ParamImportWarning(line=line_number, message=f"Skipping {name}: invalid float value"))
                skipped_count += 1
                continue
        else:
            warnings.append(Px4ParamImportWarning(line=line_number, message=f"Skipping {name}: unsupported MAV_PARAM_TYPE {mav_type}"))
            skipped_count += 1
            continue

        try:
            entry = Px4ParamPatchEntry(
                component_id=component_id,
                name=name,
                value_type=value_type,
                value=value,
            )
        except ValueError:
            warnings.append(Px4ParamImportWarning(line=line_number, message=f"Skipping {name}: invalid typed parameter value"))
            skipped_count += 1
            continue
        entries.append(entry)

    return Px4ParamImportResponse(
        source="qgc",
        entries=entries,
        warnings=warnings,
        skipped_count=skipped_count,
        total_entries=len(entries),
        timestamp=int(time.time() * 1000),
    )


def import_mds_patch(request: Px4ParamImportRequest) -> Px4ParamImportResponse:
    import json

    try:
        payload = json.loads(request.content)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid MDS patch JSON: {exc}") from exc

    raw_entries = payload.get("entries") if isinstance(payload, dict) else payload
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ValueError("MDS patch import requires a non-empty entries list")

    entries = [Px4ParamPatchEntry.model_validate(entry) for entry in raw_entries]
    return Px4ParamImportResponse(
        source="mds",
        entries=entries,
        warnings=[],
        skipped_count=0,
        total_entries=len(entries),
        timestamp=int(time.time() * 1000),
    )


def build_param_diff_response(request: Px4ParamDiffRequest) -> Px4ParamDiffResponse:
    snapshot = get_snapshot(request.snapshot_id)
    if snapshot is None:
        raise KeyError(request.snapshot_id)

    current_rows = {
        (row.component_id, row.name): row
        for row in snapshot.rows
    }
    differences = []

    for entry in request.desired_entries:
        current_row = current_rows.get((entry.component_id, entry.name))
        current_value = current_row.value if current_row else None
        changed = (current_row is None or current_row.value_type != entry.value_type
                   or not parameter_values_match(entry.value_type, entry.value, current_value))
        if changed or request.include_unchanged:
            differences.append(
                Px4ParamDiffEntry(
                    name=entry.name,
                    component_id=entry.component_id,
                    value_type=entry.value_type,
                    current_value=current_value,
                    desired_value=entry.value,
                    changed=changed,
                )
            )

    return Px4ParamDiffResponse(
        differences=differences,
        total_changed=sum(1 for difference in differences if difference.changed),
        timestamp=int(time.time() * 1000),
    )
