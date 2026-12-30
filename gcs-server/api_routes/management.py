"""GCS management and network helper routes."""

import asyncio
import os
import re
import shlex
import sqlite3
import subprocess
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import httpx
from node_http import NodeHttpClient
from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from api_routes.enrollment_project import project_actor
from auth_runtime import require_admin_request
from api_routes.receiver_settings_preset import FleetNodeReviewRequest, checked_receiver_config
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from schemas import (
    GCSApprovedSoftware,
    GCSConfigApplyResponse,
    GCSConfigResponse,
    GCSConfigSaveResponse,
    GCSRuntimeUpdateResponse,
    GCSConfigUpdateRequest,
    EnvRegistryResponse,
    FleetRuntimeEnvNodePlan,
    FleetRuntimeEnvNodeResponse,
    FleetRuntimeEnvNodeReviewResponse,
    FleetRuntimeEnvNodeUpdateResponse,
    FleetRuntimeEnvPlanRequest,
    FleetRuntimeEnvPlanResponse,
    GCSRuntimeEnvApplyResponse,
    GCSRuntimeEnvEntryResponse,
    GCSRuntimeEnvResponse,
    GCSRuntimeEnvUpdateRequest,
    GCSRuntimeEnvUpdateResponse,
    RuntimeConnectivityRuntimeResponse,
    RuntimeDocsResponse,
    RuntimeFleetDefaultsResponse,
    RuntimeGitAuthHealthResponse,
    RuntimeMavlinkRuntimeResponse,
    RuntimeRepoSyncStatusResponse,
    RuntimeStatusResponse,
)
from src.drone_api_routes import DRONE_ENV_ROUTE
from src.px4_params.catalog import DOCS_CACHE_AGE_KEY, DOCS_CACHE_CAPACITY_KEY, DOCS_ONLINE_KEY
from src.settings.node_env_api import DroneEnvUpdateRequest
from src.settings.env_files import (
    EnvFileBindingError, env_assignments, env_file_revision, locked_env_target, persist_env_updates, publish_env_text, read_env_assignments,
    read_env_text, render_env_updates, resolve_env_target,
)
from src.settings.env_registry import EnvRegistryEntry, EnvRegistryError, coerce_value, load_env_registry, redact_value, shipped_setting
from src.managed_runtime_status import (
    build_connectivity_runtime_summary,
    build_mavlink_runtime_summary,
)
from src.settings.deployment_profile import load_deployment_profile
from src.settings.runtime import resolve_runtime_mode
from src.sitl_control_service import SitlControlService
from src.ulog_proxy_policy import drone_ulog_proxy_timeout_readback
from src.project_data.station_recovery import bundle_leaves
from src.project_data.settings_preset import current_gcs_overrides
from src.security.auth import BROWSER_AUTH_FLAG_DEFAULTS, browser_auth_flag_readback, session_ttl_readback
from station_software_update import StationSoftwareUpdates, StationUpdatePending, read_station_software_approval
from src.gcs_api_routes import GCS_SOFTWARE_APPROVAL_ROUTE

_PROCESS_START_MONOTONIC = time.monotonic()
_REPO_ROOT = Path(__file__).resolve().parents[2]
_RESTART_SCHEDULE_LOCK = threading.Lock()
_LAST_RESTART_SCHEDULE_AT_MONOTONIC = 0.0
_RESTART_DEBOUNCE_SECONDS = 15.0
_RESTART_DELAY_MS = 2000
_UPDATE_SCHEDULE_LOCK = threading.Lock()
_LAST_UPDATE_SCHEDULE_AT_MONOTONIC = 0.0
_UPDATE_DEBOUNCE_SECONDS = 15.0
_GCS_RUNTIME_UPDATE_SCRIPT = _REPO_ROOT / "tools" / "gcs_fast_forward_update.sh"
_GCS_RUNTIME_UPDATE_BLOCKED_PREFIXES = (
    "app/",
    "tools/",
    ".github/workflows/",
)
_GCS_RUNTIME_UPDATE_BLOCKED_BASENAMES = {
    "package.json",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "requirements.txt",
    "requirements-gcs.txt",
    "pyproject.toml",
    "poetry.lock",
    "Pipfile",
    "Pipfile.lock",
    "uv.lock",
}


def _get_gcs_config_path() -> Path:
    return Path(os.environ.get("MDS_GCS_SYSTEM_CONFIG", "/etc/mds/gcs.env"))


def _normalize_runtime_mode_value(value: str | None) -> str | None:
    if value is None:
        return None

    normalized = str(value).strip().lower()
    if normalized == "real":
        return "real"
    if normalized == "sitl":
        return "sitl"
    return None


def _persist_env_updates(path: Path, updates: dict[str, Any]) -> list[str]:
    return list(persist_env_updates(path, updates).changed_keys)


def _build_gcs_env_entry_response(entry: EnvRegistryEntry, values: dict[str, str], *, group_label: str | None = None) -> GCSRuntimeEnvEntryResponse:
    value_present = entry.name in values
    raw_value = values.get(entry.name)
    secret_configured = bool(entry.secret and raw_value)
    value = redact_value(entry, raw_value) if value_present else None
    effective_value = effective_source = None
    if entry.name == "MDS_ULOG_PROXY_TIMEOUT_SEC" and not entry.secret:
        timeout, effective_source = drone_ulog_proxy_timeout_readback()
        effective_value = str(timeout)
    elif entry.name == "MDS_AUTH_SESSION_TTL_HOURS" and not entry.secret:
        hours, effective_source = session_ttl_readback()
        effective_value = str(hours)
    elif entry.name in BROWSER_AUTH_FLAG_DEFAULTS and not entry.secret:
        enabled, effective_source = browser_auth_flag_readback(entry.name)
        effective_value = "true" if enabled else "false"
    return GCSRuntimeEnvEntryResponse(
        effective_value=effective_value,
        effective_source=effective_source,
        params_attribute=entry.params_attribute,
        minimum=entry.minimum,
        exclusive_minimum=entry.exclusive_minimum,
        maximum=entry.maximum,
        name=entry.name,
        title=entry.title,
        scope=entry.scope,
        domain=entry.domain,
        group_label=group_label,
        source_of_truth=entry.source_of_truth,
        value_type=entry.value_type,
        value=value,
        value_present=value_present,
        secret=entry.secret,
        secret_configured=secret_configured,
        default=redact_value(entry, entry.default),
        editable=entry.editable,
        ui_visibility=entry.ui_visibility,
        restart_required=entry.restart_required,
        apply_action=entry.apply_action,
        allowed_values=list(entry.allowed_values),
        docs=entry.docs,
        deprecated=entry.deprecated,
        replacement=entry.replacement,
        notes=entry.notes,
    )


def _checked_revision(config_path, target, original, registry_hash, mode, expected):
    revision = env_file_revision(config_path, target, original, registry_hash, mode)
    if expected is not None and revision != expected:
        raise HTTPException(status_code=409, detail="Station settings changed. Reload and review your changes again.")
    return revision


def _build_gcs_env_response() -> GCSRuntimeEnvResponse:
    registry = load_env_registry()
    config_path = _get_gcs_config_path()
    target = resolve_env_target(config_path)
    text = read_env_text(target)
    values = env_assignments(text)
    classified = registry.classify_keys(values)
    gcs_entries = [
        entry
        for entry in registry.list_entries(include_hidden=False)
        if "/etc/mds/gcs.env" in entry.source_of_truth or entry.source_of_truth == "/etc/mds/gcs.env"
    ]
    warnings: list[str] = []
    if classified["unknown"]:
        warnings.append(
            "This GCS env file contains unregistered keys. They are ignored by the env control plane until registered or removed."
        )
    for key in classified["deprecated"]:
        replacement = registry.require(key).replacement
        if replacement:
            warnings.append(f"Use {replacement} in place of {key}.")
    if any(values.get(key, "").strip() or os.environ.get(key, "").strip() for key in (
        "MDS_AUTH_ALLOWED_CIDRS", "MDS_AUTH_TRUSTED_PROXY_CIDRS",
    )):
        warnings.append("Review network access protection in the deployment. Reserved authentication settings do not enforce it.")

    return GCSRuntimeEnvResponse(
        config_path=str(config_path),
        revision=env_file_revision(config_path, target, text, registry.content_hash, resolve_runtime_mode().mode),
        config_present=text is not None,
        registry_version=registry.version,
        registry_hash=registry.content_hash,
        values=[_build_gcs_env_entry_response(entry, values, group_label=registry.group_label(entry.domain))
                for entry in gcs_entries],
        unknown_keys=classified["unknown"],
        deprecated_keys=classified["deprecated"],
        warnings=warnings,
    )


def _validate_gcs_env_updates(updates: dict[str, Any], registry=None) -> tuple[dict[str, str], list[str], list[str], bool]:
    registry = registry or load_env_registry()
    validated: dict[str, str] = {}
    warnings: list[str] = []
    apply_actions: set[str] = set()
    restart_required = False

    for key, value in updates.items():
        entry = registry.get(key)
        if entry is None:
            raise HTTPException(status_code=422, detail=f"{key} is not registered in the MDS environment registry")
        if entry.scope not in {"gcs", "agent"}:
            raise HTTPException(status_code=422, detail=f"{key} is a {entry.scope} key and cannot be written to GCS env")
        if "/etc/mds/gcs.env" not in entry.source_of_truth and entry.source_of_truth != "/etc/mds/gcs.env":
            raise HTTPException(status_code=422, detail=f"{key} is not sourced from the GCS env file")
        if entry.deprecated:
            replacement = f"; use {entry.replacement}" if entry.replacement else ""
            raise HTTPException(status_code=422, detail=f"{key} is deprecated{replacement}")
        if not entry.editable:
            raise HTTPException(status_code=422, detail=f"{key} is not editable through the GCS env API")
        if isinstance(value, str) and any(ch in value for ch in ("\n", "\r", "\0")):
            raise HTTPException(status_code=422, detail=f"{key} must have a single-line value")
        try:
            validated[key] = coerce_value(entry, value)
        except EnvRegistryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        apply_actions.add(entry.apply_action)
        if entry.restart_required == "gcs" or entry.apply_action == "restart_gcs":
            restart_required = True
        if entry.ui_visibility == "advanced":
            warnings.append(f"{key} is an advanced setting; verify fleet docs and recovery path before applying.")

    return validated, warnings, sorted(action for action in apply_actions if action != "none"), restart_required


def _validate_fleet_env_plan_updates(updates: dict[str, Any]) -> tuple[dict[str, str], list[str], list[str], bool]:
    registry = load_env_registry()
    validated: dict[str, str] = {}
    warnings: list[str] = []
    apply_actions: set[str] = set()
    restart_required = False

    for key, value in updates.items():
        entry = registry.get(key)
        if entry is None:
            raise HTTPException(status_code=422, detail=f"{key} is not registered in the MDS environment registry")
        if entry.scope != "node":
            raise HTTPException(status_code=422, detail=f"{key} is a {entry.scope} key and cannot be planned for fleet-node env")
        if entry.deprecated:
            replacement = f"; use {entry.replacement}" if entry.replacement else ""
            raise HTTPException(status_code=422, detail=f"{key} is deprecated{replacement}")
        if not entry.editable:
            raise HTTPException(status_code=422, detail=f"{key} is not editable through fleet env planning")
        try:
            validated[key] = coerce_value(entry, value)
        except EnvRegistryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        apply_actions.add(entry.apply_action)
        if entry.restart_required != "none" or entry.apply_action != "none":
            restart_required = True
        if entry.ui_visibility == "advanced":
            warnings.append(f"{key} is an advanced node setting; plan on one drone before fleet rollout.")

    return validated, warnings, sorted(action for action in apply_actions if action != "none"), restart_required


def _valid_node_effective_value(entry: dict[str, Any]) -> bool:
    name = entry.get("name")
    if not isinstance(name, str):
        return False
    try:
        definition = shipped_setting(name)
    except KeyError:
        return False
    if not definition.params_attribute and name not in ("MDS_LOG_LEVEL", DOCS_ONLINE_KEY, DOCS_CACHE_AGE_KEY, DOCS_CACHE_CAPACITY_KEY):
        return False
    value = entry.get("effective_value")
    if (definition.scope != "node" or definition.secret or definition.deprecated
            or entry.get("scope") != definition.scope or entry.get("secret") is not False
            or entry.get("value_type") != definition.value_type
            or entry.get("effective_source") != "running_companion"
            or not isinstance(value, str) or not value or value != value.strip() or not value.isprintable()):
        return False
    try:
        canonical = coerce_value(definition, value, canonical_choices=True)
        return definition.value_type not in ("boolean", "string") or canonical == value
    except EnvRegistryError:
        return False


def _normalize_hw_id_list(values: list[Any]) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if not text or text in seen:
            continue
        normalized.append(text)
        seen.add(text)
    return normalized


def _resolve_fleet_env_plan_targets(deps: Any, requested_hw_ids: list[Any]) -> list[str]:
    requested = _normalize_hw_id_list(requested_hw_ids)
    if requested:
        return requested

    configured: list[str] = []
    try:
        for drone in deps.load_config() or []:
            hw_id = str((drone or {}).get("hw_id") or "").strip()
            if hw_id:
                configured.append(hw_id)
    except Exception:
        configured = []

    if configured:
        return _normalize_hw_id_list(configured)

    try:
        with deps.data_lock_git_status:
            return _normalize_hw_id_list(list(deps.git_status_data_all_drones.keys()))
    except Exception:
        return []


def _snapshot_git_status_env_reports(deps: Any) -> dict[str, dict[str, Any]]:
    try:
        with deps.data_lock_git_status:
            return {
                str(hw_id): dict(raw_data or {})
                for hw_id, raw_data in getattr(deps, "git_status_data_all_drones", {}).items()
            }
    except Exception:
        return {}


def _normalize_hw_id(value: Any) -> str:
    return str(value or "").strip()


def _drone_api_port(deps: Any) -> int:
    raw_value = getattr(getattr(deps, "Params", object()), "drone_api_port", None)
    if raw_value is None:
        raw_value = os.environ.get("MDS_DRONE_API_PORT", os.environ.get("MDS_DEFAULT_DRONE_API_PORT", "7070"))
    try:
        return int(raw_value)
    except (TypeError, ValueError):
        return 7070


def _extract_node_host(row: dict[str, Any] | None) -> str | None:
    if not isinstance(row, dict):
        return None
    for key in (
        "ip",
        "drone_ip",
        "node_ip",
        "netbird_ip",
        "primary_control_ip",
        "control_ip",
        "reported_ip",
        "observed_ip",
        "local_ip",
        "vpn_ip",
        "host",
    ):
        value = str(row.get(key) or "").strip()
        if value:
            return value.rstrip("/")
    return None


def _merge_node_records(config_row: dict[str, Any] | None, reported_row: dict[str, Any] | None) -> dict[str, Any]:
    """Keep fleet-config reachability data while preserving live node posture."""
    merged: dict[str, Any] = dict(config_row or {})
    for key, value in dict(reported_row or {}).items():
        if value is None:
            continue
        if isinstance(value, str) and not value.strip():
            continue
        merged[key] = value
    # Enrollment owns the configured address even if the latest report suggests another.
    configured_host = _extract_node_host(config_row)
    if configured_host:
        merged["ip"] = configured_host
    return merged


def _single_node_record(rows, target: str) -> dict[str, Any] | None:
    matches = [row for key, row in rows
               if isinstance(row, dict) and _normalize_hw_id(row.get("hw_id") or key) == target]
    if len(matches) > 1:
        raise HTTPException(status_code=409, detail=f"Multiple aircraft records claim hardware ID {target}. Review enrollment.")
    return matches[0] if matches else None


def _resolve_node_record(deps: Any, hw_id: str) -> dict[str, Any] | None:
    target = _normalize_hw_id(hw_id)
    if not target:
        return None

    try:
        configured = deps.load_config() or []
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Fleet configuration is unavailable.") from exc
    config_row = _single_node_record(((None, row) for row in configured), target)
    with deps.data_lock_git_status:
        reported = list(deps.git_status_data_all_drones.items())
    report = _single_node_record(reported, target)
    return _merge_node_records(config_row, report) if config_row or report else None


def _build_node_env_url(deps: Any, host: str) -> str:
    normalized_host = str(host or "").strip().rstrip("/")
    if normalized_host.startswith(("http://", "https://")):
        return f"{normalized_host}{DRONE_ENV_ROUTE}"
    return f"http://{normalized_host}:{_drone_api_port(deps)}{DRONE_ENV_ROUTE}"


def _extract_proxy_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
        if isinstance(payload, dict):
            detail = payload.get("detail")
            if isinstance(detail, str) and detail.strip():
                return detail
    except Exception:
        pass
    return (response.text or "").strip() or f"node env API returned HTTP {response.status_code}"


async def _read_reviewed_settings(deps, policy, params):
    """Read settings within the existing request budget; verify the responding service and current approval."""
    registry = deps.fleet_candidate_registry
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5.0
    issue = "Neither approved address returned a verified Settings response."
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False) as client:
        for index, address in enumerate((policy.primary_ip, policy.backup_ip)):
            if index:
                current = await run_in_threadpool(registry.get_control_policy, policy.hw_id, policy.primary_ip)
                if current != policy:
                    raise HTTPException(409, "Connection approval changed while reading Settings. Reload this aircraft.")
            host = f"[{address}]" if ":" in address else address
            endpoint = _build_node_env_url(deps, host)
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            budget = remaining / (2 - index)
            try:
                response = await asyncio.wait_for(client.get(endpoint, params=params, timeout=budget,
                    headers={"Cache-Control": "no-cache"}), timeout=budget)
                if response.status_code in (401, 403):
                    raise HTTPException(response.status_code, "The companion denied access to Settings.")
                response.raise_for_status()
                body = response.json()
                if not isinstance(body, dict) or not isinstance(body.get("summary"), dict):
                    continue
                summary = body["summary"]
                if (not policy.matches_identity(hw_id=body.get("hw_id"), node_uuid=body.get("node_uuid"),
                                                runtime_mode=summary.get("runtime_mode"))
                        or str(summary.get("hw_id")) != policy.hw_id or not isinstance(body.get("revision"), str)
                        or not body["revision"].strip() or not isinstance(body.get("values"), list)
                        or not isinstance(body.get("process_boot_id"), str) or not body["process_boot_id"].strip()):
                    issue = "The responding Settings service did not verify as this enrolled board."
                    continue
                FleetRuntimeEnvNodeResponse.model_validate({**body, "endpoint": endpoint, "reachable": True})
            except (ValueError, httpx.HTTPError, TimeoutError):
                continue
            current = await run_in_threadpool(registry.get_control_policy, policy.hw_id, policy.primary_ip)
            if current != policy:
                raise HTTPException(409, "Connection approval changed while reading Settings. Reload this aircraft.")
            if loop.time() >= deadline:
                break
            return endpoint, {**body, "connection_path": "preferred" if index == 0 else "backup",
                              "connection_revision": policy.revision}
    raise HTTPException(504, issue)


async def _proxy_node_env_request(
    deps: Any,
    hw_id: str,
    *,
    method: str,
    payload: dict[str, Any] | None = None,
    include_hidden: bool = False,
    staged=None,
) -> tuple[str, dict[str, Any]]:
    record = (await run_in_threadpool(checked_receiver_config, deps, hw_id, staged, payload["updates"])
              if staged is not None else _resolve_node_record(deps, hw_id))
    host = _extract_node_host(record)
    if not host:
        raise HTTPException(status_code=404, detail=f"No reachable node host is configured or reported for HW {hw_id}")

    endpoint = _build_node_env_url(deps, host)
    params = {"include_hidden": "true"} if include_hidden and method.upper() == "GET" else None
    if method == "GET" and record.get("backup_ip"):
        registry = getattr(deps, "fleet_candidate_registry", None)
        if registry is not None:
            policy = await run_in_threadpool(registry.get_control_policy, hw_id, host)
            if policy is not None and policy.proof_mode == 'direct':
                try:
                    return await asyncio.wait_for(_read_reviewed_settings(deps, policy, params), timeout=5.0)
                except TimeoutError:
                    raise HTTPException(504, "The Settings read timed out.") from None
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            node = NodeHttpClient(client).for_target(hw_id, host)
            response = await node.request(method.upper(), endpoint, params=params, json=payload)
    except httpx.RequestError as exc:
        raise HTTPException(status_code=504, detail=f"Node env API for HW {hw_id} is unreachable: {exc}") from exc

    if method == "PATCH" and response.status_code in {404, 405}:
        raise HTTPException(status_code=409, detail="Reviewed settings are unavailable at this aircraft address. Check its software and enrollment.")
    if response.status_code in {409, 422}:
        raise HTTPException(status_code=response.status_code, detail=_extract_proxy_error(response))
    if response.status_code >= 400:
        raise HTTPException(status_code=502, detail=_extract_proxy_error(response))

    try:
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError("Expected a node settings object")
        if method == "GET":
            body.pop("connection_path", None)
            body.pop("connection_revision", None)
        return endpoint, body
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=f"Node env API for HW {hw_id} did not return JSON") from exc


def _build_fleet_env_plan_response(deps: Any, payload: FleetRuntimeEnvPlanRequest) -> FleetRuntimeEnvPlanResponse:
    registry = load_env_registry()
    updates = payload.updates or {}
    validated, warnings, apply_actions, restart_required = _validate_fleet_env_plan_updates(updates)
    targets = _resolve_fleet_env_plan_targets(deps, payload.target_hw_ids or [])
    env_reports = _snapshot_git_status_env_reports(deps)
    node_plans: list[FleetRuntimeEnvNodePlan] = []

    for hw_id in targets:
        raw_report = env_reports.get(str(hw_id)) or {}
        env_runtime = raw_report.get("env_runtime") if isinstance(raw_report.get("env_runtime"), dict) else None
        blocked_reasons: list[str] = []
        node_warnings: list[str] = []
        local_env_present = False
        registry_hash = ""
        registry_hash_match = False

        if not raw_report:
            blocked_reasons.append("No git/env status has been reported by this node yet.")
        elif not env_runtime:
            blocked_reasons.append("Node git status does not include env_runtime posture.")
        else:
            local_env_present = bool(env_runtime.get("local_env_present", False))
            registry_hash = str(env_runtime.get("registry_hash") or "")
            registry_hash_match = bool(registry_hash and registry_hash == registry.content_hash)
            if not local_env_present:
                blocked_reasons.append("Node local.env is not present; bootstrap or repair the node before env rollout.")
            if not registry_hash_match:
                node_warnings.append("Node registry hash differs from GCS; sync code before applying env changes.")
            unknown_keys = env_runtime.get("unknown_keys") if isinstance(env_runtime.get("unknown_keys"), list) else []
            deprecated_keys = env_runtime.get("deprecated_keys") if isinstance(env_runtime.get("deprecated_keys"), list) else []
            if unknown_keys:
                node_warnings.append(f"Node reports {len(unknown_keys)} unregistered local env key(s).")
            if deprecated_keys:
                node_warnings.append(f"Node reports {len(deprecated_keys)} deprecated local env key(s).")

        status = "planned" if not blocked_reasons else ("unavailable" if not raw_report else "blocked")
        node_plans.append(
            FleetRuntimeEnvNodePlan(
                hw_id=str(hw_id),
                status=status,
                env_report_present=bool(env_runtime),
                local_env_present=local_env_present,
                registry_hash=registry_hash,
                registry_hash_match=registry_hash_match,
                validated_keys=list(validated),
                apply_actions=apply_actions,
                restart_required=restart_required,
                blocked_reasons=blocked_reasons,
                warnings=node_warnings,
            )
        )

    if not targets:
        warnings.append("No configured or reporting fleet nodes were found for this dry-run plan.")

    blocked_count = len([plan for plan in node_plans if plan.status != "planned"])
    return FleetRuntimeEnvPlanResponse(
        success=True,
        dry_run=True,
        mutation_enabled=False,
        mutation_policy="Fleet-wide env mutation is dry-run only. Use single-node env inspection/editing for field repair, then promote stable changes into the fleet source of truth.",
        registry_version=registry.version,
        registry_hash=registry.content_hash,
        validated_keys=list(validated),
        apply_actions=apply_actions,
        target_count=len(node_plans),
        blocked_count=blocked_count,
        node_plans=node_plans,
        warnings=warnings,
    )


def _gcs_env_restart_required(values: dict[str, str]) -> bool:
    registry = load_env_registry()
    for entry in registry.list_entries(scope="gcs", include_hidden=False):
        if "/etc/mds/gcs.env" not in entry.source_of_truth:
            continue
        if entry.restart_required != "gcs" and entry.apply_action != "restart_gcs":
            continue
        if entry.name not in values:
            continue
        if os.environ.get(entry.name) != values[entry.name]:
            return True
    return False


def _resolve_requested_runtime_mode(payload: GCSConfigUpdateRequest | None) -> str | None:
    if payload is None:
        return None

    requested_mode = None
    if payload.mode is not None:
        requested_mode = _normalize_runtime_mode_value(payload.mode)
        if requested_mode not in {"real", "sitl"}:
            raise HTTPException(status_code=422, detail="mode must be either 'real' or 'sitl'")

    if payload.sim_mode is None:
        return requested_mode

    requested_from_bool = "sitl" if payload.sim_mode else "real"
    if requested_mode is not None and requested_mode != requested_from_bool:
        raise HTTPException(status_code=422, detail="mode and sim_mode describe different runtime modes")
    return requested_from_bool


def _resolve_configured_runtime_mode(config_values: dict[str, str], fallback_mode: str) -> str:
    configured_mode = _normalize_runtime_mode_value(config_values.get("MDS_MODE"))
    return configured_mode or fallback_mode


def _log_event(deps: Any, message: str, level: str = "INFO", subsystem: str = "runtime_admin") -> None:
    logger = getattr(deps, "log_system_event", None)
    if callable(logger):
        try:
            logger(message, level, subsystem)
        except TypeError:
            logger(message, level)


def _log_error(deps: Any, message: str, subsystem: str = "runtime_admin") -> None:
    logger = getattr(deps, "log_system_error", None)
    if callable(logger):
        logger(message, subsystem)


def _list_sitl_instance_count(deps: Any) -> int | None:
    service = getattr(deps, "sitl_control_service", None)
    if service is None:
        service = SitlControlService(deps.Params)

    try:
        return service.count_instances()
    except Exception:
        return None


def _schedule_gcs_restart(*, target_mode: str, log_path: Path | None = None) -> bool:
    global _LAST_RESTART_SCHEDULE_AT_MONOTONIC

    with _RESTART_SCHEDULE_LOCK:
        now = time.monotonic()
        if now - _LAST_RESTART_SCHEDULE_AT_MONOTONIC < _RESTART_DEBOUNCE_SECONDS:
            return False

        start_script = _REPO_ROOT / "app" / "linux_dashboard_start.sh"
        if not start_script.is_file():
            raise RuntimeError(f"GCS launcher not found at {start_script}")

        restart_log_path = log_path or Path(os.environ.get("MDS_GCS_RESTART_LOG", "/tmp/mds_gcs_restart.log"))
        if os.environ.get("MDS_GCS_SYSTEMD_UNIT") == "mds-gcs.service":
            restart_command = "systemctl --no-block restart mds-gcs.service"
        else:
            restart_command = (
                f"cd {shlex.quote(str(_REPO_ROOT))} && "
                f"{shlex.quote(str(start_script))} --prod --{shlex.quote(str(target_mode))}"
            )
        shell_command = (
            f"sleep {max(1, int(_RESTART_DELAY_MS / 1000))}; "
            f"{{ {restart_command}; }} >>{shlex.quote(str(restart_log_path))} 2>&1"
        )
        with open(os.devnull, "rb") as devnull_in, open(os.devnull, "ab") as devnull_out:
            subprocess.Popen(
                ["bash", "-lc", shell_command],
                cwd=str(_REPO_ROOT),
                stdin=devnull_in,
                stdout=devnull_out,
                stderr=devnull_out,
                start_new_session=True,
                close_fds=True,
            )

        _LAST_RESTART_SCHEDULE_AT_MONOTONIC = now
        return True


def _build_gcs_config_response(deps: Any) -> GCSConfigResponse:
    runtime_mode = resolve_runtime_mode()
    gcs_config_path = _get_gcs_config_path()
    config_values = read_env_assignments(gcs_config_path)
    configured_mode = _resolve_configured_runtime_mode(config_values, runtime_mode.mode)
    sitl_instance_count = _list_sitl_instance_count(deps)

    return GCSConfigResponse(
        sim_mode=bool(runtime_mode.sim_mode),
        mode=runtime_mode.mode,
        mode_source=runtime_mode.source,
        configured_mode=configured_mode,
        configured_sim_mode=(configured_mode == "sitl"),
        gcs_port=int(deps.Params.gcs_api_port),
        git_auto_push=False,
        configured_git_auto_push=False,
        acceptable_deviation=float(deps.Params.acceptable_deviation),
        gcs_config_path=str(gcs_config_path),
        gcs_config_present=gcs_config_path.is_file(),
        sitl_instance_count=sitl_instance_count,
        restart_required=(configured_mode != runtime_mode.mode),
    )


def _normalize_github_docs_base(repo_url: str, branch: str) -> str | None:
    normalized = str(repo_url or "").strip()
    if normalized.startswith("git@github.com:"):
        normalized = normalized.replace("git@github.com:", "https://github.com/", 1)
    if normalized.startswith("https://github.com/") and normalized.endswith(".git"):
        normalized = normalized[:-4]
    if not normalized.startswith("https://github.com/"):
        return None
    branch_name = str(branch or "").strip() or "main"
    return f"{normalized}/blob/{branch_name}"


def _describe_repo_access_mode(repo_url: str, token_file: str, ssh_key_file: str) -> str:
    normalized = str(repo_url or "").strip()
    if normalized.startswith("git@github.com:"):
        return "ssh_key"
    if normalized.startswith("https://github.com/") and token_file:
        return "https_token_file"
    if normalized.startswith("https://github.com/"):
        return "https_public_or_read_only"
    return "custom_or_unknown"


def _build_git_auth_health(
    repo_access_mode: str,
    token_file: str | None,
    token_file_readable: bool,
    ssh_key_file: str | None,
    ssh_key_file_readable: bool,
) -> RuntimeGitAuthHealthResponse:
    issues: list[str] = []

    if repo_access_mode == "https_token_file" and not token_file_readable:
        issues.append("HTTPS token-file mode is selected but the configured token file is missing or unreadable.")
    if repo_access_mode == "ssh_key" and not ssh_key_file_readable:
        issues.append("SSH-key mode is selected but the configured SSH key file is missing or unreadable.")
    if issues:
        status = "error"
    else:
        status = "healthy"

    if status == "healthy":
        if repo_access_mode == "https_token_file":
            summary = "HTTPS token-file access is configured and readable."
        elif repo_access_mode == "ssh_key":
            summary = "SSH-key access is configured and readable."
        elif repo_access_mode == "https_public_or_read_only":
            summary = "HTTPS public read access is configured for software updates."
        else:
            summary = "Runtime git auth posture does not report any immediate issues."
    else:
        summary = "Runtime git auth posture is broken for the currently selected access mode."

    return RuntimeGitAuthHealthResponse(status=status, summary=summary, issues=issues)


def _build_runtime_repo_sync_status_from_report(report: dict[str, Any] | None) -> RuntimeRepoSyncStatusResponse:
    report = report or {}
    branch = str(report.get("branch") or "unknown")
    commit = str(report.get("commit") or "")
    remote_url = report.get("remote_url")
    tracking_branch = report.get("tracking_branch") or None
    status = str(report.get("status") or "unknown")
    commits_ahead = int(report.get("commits_ahead") or 0)
    commits_behind = int(report.get("commits_behind") or 0)

    if status == "dirty":
        update_readiness = "blocked_dirty"
        update_summary = "Local working tree has uncommitted changes; controlled fast-forward update is unsafe."
        fast_forward_update_available = False
    elif commits_ahead > 0 and commits_behind > 0:
        update_readiness = "divergent"
        update_summary = "Local checkout diverged from its tracking branch; manual reconciliation is required."
        fast_forward_update_available = False
    elif commits_ahead > 0:
        update_readiness = "local_ahead"
        update_summary = "Local checkout is ahead of its tracking branch; automatic reset/pull would discard local history."
        fast_forward_update_available = False
    elif commits_behind > 0:
        update_readiness = "ready_to_fast_forward"
        update_summary = f"Tracking branch is ahead by {commits_behind} commit(s); a controlled fast-forward update is available."
        fast_forward_update_available = True
    elif tracking_branch:
        update_readiness = "up_to_date"
        update_summary = "Local checkout matches its tracking branch."
        fast_forward_update_available = False
    else:
        update_readiness = "no_tracking_branch"
        update_summary = "No tracking branch is configured; update readiness must be evaluated manually."
        fast_forward_update_available = False

    return RuntimeRepoSyncStatusResponse(
        branch=branch,
        commit=commit,
        remote_url=remote_url,
        tracking_branch=tracking_branch,
        status=status,
        commits_ahead=commits_ahead,
        commits_behind=commits_behind,
        update_readiness=update_readiness,
        update_summary=update_summary,
        fast_forward_update_available=fast_forward_update_available,
    )


def _build_runtime_repo_sync_status(deps: Any) -> RuntimeRepoSyncStatusResponse:
    try:
        report = deps.get_gcs_git_report() or {}
    except Exception:
        report = {}
    return _build_runtime_repo_sync_status_from_report(report)


def _run_repo_command(args: list[str], *, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _refresh_repo_sync_status(deps: Any) -> RuntimeRepoSyncStatusResponse:
    report = deps.get_gcs_git_report() or {}
    tracking_branch = str(report.get("tracking_branch") or "").strip()
    if tracking_branch:
        remote_name = tracking_branch.split("/", 1)[0] or "origin"
    else:
        remote_name = "origin"

    fetch_result = _run_repo_command(["git", "fetch", "--prune", remote_name], timeout=30)
    if fetch_result.returncode != 0:
        stderr = (fetch_result.stderr or fetch_result.stdout or "").strip()
        raise RuntimeError(stderr or f"git fetch failed for remote {remote_name}")

    refreshed_report = deps.get_gcs_git_report() or {}
    return _build_runtime_repo_sync_status_from_report(refreshed_report)


def _list_pending_update_paths(current_commit: str, target_commit: str) -> list[str]:
    result = _run_repo_command(
        ["git", "diff", "--name-only", "--no-renames", "-z", current_commit, target_commit, "--"],
        timeout=15,
    )
    if result.returncode != 0:
        stderr = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(stderr or "Could not compare the installed and reviewed revisions.")

    return [path for path in result.stdout.split("\0") if path]


def _resolve_target_commit(tracking_branch: str | None) -> str | None:
    normalized_tracking = str(tracking_branch or "").strip()
    if not normalized_tracking:
        return None

    result = _run_repo_command(["git", "rev-parse", "--verify", "--end-of-options", f"{normalized_tracking}^{{commit}}"], timeout=10)
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _blocked_gcs_update_paths(paths: list[str]) -> list[str]:
    recovery_paths = set(bundle_leaves(_REPO_ROOT))
    blocked: list[str] = []
    for raw_path in paths:
        normalized = raw_path.removeprefix("./")
        if not normalized:
            continue
        if normalized in recovery_paths or any(normalized.startswith(prefix) for prefix in _GCS_RUNTIME_UPDATE_BLOCKED_PREFIXES):
            blocked.append(normalized)
            continue
        if Path(normalized).name in _GCS_RUNTIME_UPDATE_BLOCKED_BASENAMES:
            blocked.append(normalized)
    return blocked


def _schedule_gcs_runtime_update(*, target_mode: str, current_commit: str, target_commit: str, branch: str, state_dir, running) -> bool:
    global _LAST_UPDATE_SCHEDULE_AT_MONOTONIC

    with _UPDATE_SCHEDULE_LOCK:
        now = time.monotonic()
        if now - _LAST_UPDATE_SCHEDULE_AT_MONOTONIC < _UPDATE_DEBOUNCE_SECONDS:
            return False

        if not _GCS_RUNTIME_UPDATE_SCRIPT.is_file():
            raise RuntimeError(f"GCS runtime update script not found at {_GCS_RUNTIME_UPDATE_SCRIPT}")

        journal = StationSoftwareUpdates(state_dir, _REPO_ROOT)
        try:
            receipt = journal.begin(running, target_commit)
        except StationUpdatePending:
            return False
        update_log_path = Path(os.environ.get("MDS_GCS_UPDATE_LOG", str(journal.path.with_suffix(".log"))))
        env = os.environ.copy()
        env["MDS_GCS_UPDATE_LOG"] = str(update_log_path)

        try:
            with open(os.devnull, "rb") as devnull_in, open(os.devnull, "ab") as devnull_out:
                worker = subprocess.Popen(
                    [str(_GCS_RUNTIME_UPDATE_SCRIPT), current_commit, target_commit, branch, target_mode, "--apply-only"],
                    cwd=str(_REPO_ROOT), stdin=devnull_in, stdout=devnull_out, stderr=devnull_out,
                    start_new_session=True, close_fds=True, env=env,
                )
        except OSError:
            journal.mark_worker_failed(receipt.operation_id)
            raise

        def watch_worker():
            if worker.wait():
                journal.mark_worker_failed(receipt.operation_id)
                return
            # The restart can terminate its own client with the old service.
            # Only the Git worker's exit decides whether application failed.
            if journal.read() == receipt:
                try:
                    _schedule_gcs_restart(target_mode=target_mode, log_path=update_log_path)
                except (OSError, RuntimeError):
                    journal.mark_worker_failed(receipt.operation_id)

        threading.Thread(target=watch_worker, name="gcs-update-receipt", daemon=True).start()

        _LAST_UPDATE_SCHEDULE_AT_MONOTONIC = now
        return True


def _build_mavlink_runtime_status(deployment_profile: Any) -> RuntimeMavlinkRuntimeResponse:
    return RuntimeMavlinkRuntimeResponse(**build_mavlink_runtime_summary(_REPO_ROOT))


def _build_connectivity_runtime_status(deployment_profile: Any) -> RuntimeConnectivityRuntimeResponse:
    return RuntimeConnectivityRuntimeResponse(**build_connectivity_runtime_summary(_REPO_ROOT))


def _build_runtime_status_response(deps: Any) -> RuntimeStatusResponse:
    runtime_mode = resolve_runtime_mode()
    deployment_profile = load_deployment_profile()
    repo_url = str(getattr(deps.Params, "GIT_REPO_URL", os.environ.get("MDS_REPO_URL", "")) or "")
    repo_branch = str(getattr(deps.Params, "GIT_BRANCH", os.environ.get("MDS_BRANCH", "")) or "")
    install_dir = os.environ.get("MDS_INSTALL_DIR") or None
    gcs_config_path = str(_get_gcs_config_path())
    gcs_config_values = read_env_assignments(Path(gcs_config_path))
    git_auth_token_file = os.environ.get("MDS_GIT_AUTH_TOKEN_FILE") or None
    git_ssh_key_file = os.environ.get("MDS_GIT_SSH_KEY_FILE") or None
    docs_base = _normalize_github_docs_base(repo_url, repo_branch)
    repo_access_mode = _describe_repo_access_mode(repo_url, git_auth_token_file or "", git_ssh_key_file or "")
    configured_mode = _resolve_configured_runtime_mode(gcs_config_values, runtime_mode.mode)
    sitl_instance_count = _list_sitl_instance_count(deps)
    software_update = None
    state_dir = getattr(deps.Params, "GCS_COMMAND_STATE_DIR", None)
    if state_dir:
        try:
            software_update = StationSoftwareUpdates(state_dir, _REPO_ROOT).read()
        except (OSError, sqlite3.Error, ValueError):
            pass

    docs = RuntimeDocsResponse(
        mds_init_setup=f"{docs_base}/docs/guides/mds-init-setup.md" if docs_base else None,
        gcs_auth=f"{docs_base}/docs/guides/gcs-auth.md" if docs_base else None,
        fleet_sync_and_secrets=f"{docs_base}/docs/guides/fleet-sync-and-secrets.md" if docs_base else None,
        mavlink_routing_setup=f"{docs_base}/docs/guides/mavlink-routing-setup.md" if docs_base else None,
        git_sync_feature=f"{docs_base}/docs/features/git-sync.md" if docs_base else None,
    )

    return RuntimeStatusResponse(
        version=str(getattr(deps, "MDS_VERSION", "unknown")),
        running_software=getattr(deps, "running_gcs_software", None),
        running_dashboard=getattr(getattr(deps, "dashboard_verification", None), "observation", None),
        software_update=software_update,
        timestamp=int(time.time() * 1000),
        uptime_seconds=max(0.0, time.monotonic() - _PROCESS_START_MONOTONIC),
        mode=runtime_mode.mode,
        mode_source=runtime_mode.source,
        sim_mode=bool(runtime_mode.sim_mode),
        gcs_port=int(deps.Params.gcs_api_port),
        acceptable_deviation=float(deps.Params.acceptable_deviation),
        repo_url=repo_url,
        repo_branch=repo_branch,
        repo_access_mode=repo_access_mode,
        git_auto_push=False,
        configured_mode=configured_mode,
        configured_sim_mode=(configured_mode == "sitl"),
        configured_git_auto_push=False,
        restart_required=(configured_mode != runtime_mode.mode),
        sitl_instance_count=sitl_instance_count,
        install_dir=install_dir,
        gcs_config_path=gcs_config_path,
        gcs_config_present=os.path.isfile(gcs_config_path),
        git_auth_token_file=git_auth_token_file,
        git_auth_token_file_readable=bool(git_auth_token_file and os.path.isfile(git_auth_token_file)),
        git_ssh_key_file=git_ssh_key_file,
        git_ssh_key_file_readable=bool(git_ssh_key_file and os.path.isfile(git_ssh_key_file)),
        git_auth_health=_build_git_auth_health(
            repo_access_mode=repo_access_mode,
            token_file=git_auth_token_file,
            token_file_readable=bool(git_auth_token_file and os.path.isfile(git_auth_token_file)),
            ssh_key_file=git_ssh_key_file,
            ssh_key_file_readable=bool(git_ssh_key_file and os.path.isfile(git_ssh_key_file)),
        ),
        repo_sync_status=_build_runtime_repo_sync_status(deps),
        takeoff_timing=getattr(deps.Params, "TAKEOFF_TIMING", "coordinated"),
        landing_timing=getattr(deps.Params, "LANDING_TIMING", "independent"),
        fleet_defaults=RuntimeFleetDefaultsResponse(
            profile_id=deployment_profile.profile_id,
            profile_source=deployment_profile.source,
            connectivity_backend=deployment_profile.connectivity_backend,
            smart_wifi_manager_repo_url_https=deployment_profile.smart_wifi_manager_repo_url_https,
            smart_wifi_manager_ref=deployment_profile.smart_wifi_manager_ref,
            smart_wifi_manager_mode=deployment_profile.smart_wifi_manager_mode,
            smart_wifi_manager_import_mode=deployment_profile.smart_wifi_manager_import_mode,
            smart_wifi_manager_install_dir=deployment_profile.smart_wifi_manager_install_dir,
            smart_wifi_manager_dashboard_listen=deployment_profile.smart_wifi_manager_dashboard_listen,
            smart_wifi_manager_profile_path=deployment_profile.smart_wifi_manager_profile_path,
            mavlink_management_mode=deployment_profile.mavlink_management_mode,
            mavlink_anywhere_repo_url_https=deployment_profile.mavlink_anywhere_repo_url_https,
            mavlink_anywhere_ref=deployment_profile.mavlink_anywhere_ref,
            mavlink_anywhere_install_dir=deployment_profile.mavlink_anywhere_install_dir,
            mavlink_anywhere_dashboard_listen=deployment_profile.mavlink_anywhere_dashboard_listen,
            mavlink_anywhere_skip_dashboard=deployment_profile.mavlink_anywhere_skip_dashboard,
        ),
        mavlink_runtime=_build_mavlink_runtime_status(deployment_profile),
        connectivity_runtime=_build_connectivity_runtime_status(deployment_profile),
        docs=docs,
    )


def create_management_router(deps: Any) -> APIRouter:
    router = APIRouter()

    @router.get(GCS_SOFTWARE_APPROVAL_ROUTE, response_model=GCSApprovedSoftware | None, tags=["GCS Management"])
    def get_software_approval(response: Response):
        response.headers["Cache-Control"] = "no-store"
        try:
            return read_station_software_approval(deps.Params, _REPO_ROOT)
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise HTTPException(503, "The confirmed station software is unavailable.") from exc

    @router.get("/api/v1/system/gcs-config", response_model=GCSConfigResponse, tags=["GCS Management"])
    def get_gcs_config():
        """Get the current GCS runtime configuration surface exposed to the UI."""
        try:
            return _build_gcs_config_response(deps)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get("/api/v1/system/runtime-status", response_model=RuntimeStatusResponse, tags=["GCS Management"])
    def get_runtime_status():
        """Get the canonical runtime/admin status surface exposed to operators and agents."""
        try:
            return _build_runtime_status_response(deps)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/api/v1/system/dashboard-verification", tags=["GCS Management"])
    async def verify_dashboard(request: Request, response: Response):
        require_admin_request(request, detail="Admin role required for dashboard verification.")
        response.headers["Cache-Control"] = "no-store"
        owner = getattr(deps, "dashboard_verification", None)
        if owner is None:
            raise HTTPException(503, "Dashboard verification is unavailable.")
        return {"scheduled": owner.request()}

    @router.get("/api/v1/system/env/registry", response_model=EnvRegistryResponse, tags=["GCS Management"])
    async def get_env_registry():
        """Get the canonical MDS environment-variable registry."""
        try:
            return EnvRegistryResponse(**load_env_registry().public_payload())
        except EnvRegistryError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get("/api/v1/system/env/gcs", response_model=GCSRuntimeEnvResponse, tags=["GCS Management"])
    def get_gcs_env():
        """Get GCS host-local env posture with registry metadata."""
        try:
            return _build_gcs_env_response()
        except (EnvRegistryError, OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.put("/api/v1/system/env/gcs", response_model=GCSRuntimeEnvUpdateResponse, tags=["GCS Management"])
    def update_gcs_env(payload: GCSRuntimeEnvUpdateRequest):
        """Persist registry-approved host-local GCS env keys."""
        try:
            config_path = _get_gcs_config_path()
            registry = load_env_registry()
            validated, warnings, _, _ = _validate_gcs_env_updates(payload.updates, registry)
            write = not payload.dry_run and bool(validated)
            if write and payload.expected_revision is not None and not config_path.parent.exists():
                # Reject a stale missing station before creating its configuration directory.
                _checked_revision(config_path, resolve_env_target(config_path), None, registry.content_hash,
                                  resolve_runtime_mode().mode, payload.expected_revision)
            # Reads observe one atomic file version. Saves hold the same lock as other env-file writers.
            with locked_env_target(config_path) if write else nullcontext(resolve_env_target(config_path)) as target:
                mode = resolve_runtime_mode().mode
                original = read_env_text(target)
                revision = _checked_revision(config_path, target, original, registry.content_hash, mode,
                                             payload.expected_revision)
                updated, keys = render_env_updates(original, validated)
                values = env_assignments(original)
                changes = [dict(name=key, before=values.get(key), before_present=key in values, after=validated[key])
                           for key in keys]
                apply_actions = sorted({registry.require(key).apply_action for key in keys} - {"none"})
                if write and keys:
                    publish_env_text(config_path, target, original, updated)
                    revision = env_file_revision(config_path, target, updated, registry.content_hash, mode)
            return GCSRuntimeEnvUpdateResponse(
                success=True,
                dry_run=payload.dry_run,
                config_path=str(config_path),
                revision=revision,
                changes=changes,
                updated_keys=list(validated),
                changed_keys=list(keys) if write else [],
                restart_required=any(registry.require(key).restart_required == "gcs" for key in keys)
                                 or "restart_gcs" in apply_actions,
                apply_actions=apply_actions,
                warnings=warnings,
            )
        except HTTPException:
            raise
        except EnvFileBindingError as exc:
            if payload.expected_revision is not None:
                raise HTTPException(status_code=409, detail="Station settings binding changed. Reload and review again.") from exc
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except (EnvRegistryError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/api/v1/system/env/fleet/plan", response_model=FleetRuntimeEnvPlanResponse, tags=["GCS Management"])
    async def plan_fleet_env(payload: FleetRuntimeEnvPlanRequest):
        """Dry-run registry-approved node env changes without mutating drones."""
        try:
            return _build_fleet_env_plan_response(deps, payload)
        except HTTPException:
            raise
        except EnvRegistryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get("/api/v1/system/env/fleet/nodes/{hw_id}", response_model=FleetRuntimeEnvNodeResponse, tags=["GCS Management"])
    async def get_fleet_node_env(hw_id: str, response: Response, include_hidden: bool = False):
        """Proxy one reachable node's registry-backed env values through the GCS."""
        response.headers["Cache-Control"] = "no-store"
        try:
            endpoint, payload = await _proxy_node_env_request(
                deps,
                hw_id,
                method="GET",
                include_hidden=include_hidden,
            )
            native_id = _normalize_hw_id(payload.get("hw_id"))
            summary_id = _normalize_hw_id((payload.get("summary") or {}).get("hw_id"))
            if any(value and value != hw_id for value in (native_id, summary_id)):
                raise HTTPException(status_code=409, detail=f"The address for HW {hw_id} belongs to another aircraft. Review enrollment.")
            revision = payload.get("revision")
            verified_revision = revision if native_id and isinstance(revision, str) and revision.strip() else None
            for entry in payload.get("values", []):
                if not verified_revision or not _valid_node_effective_value(entry):
                    entry.pop("effective_value", None)
                    entry.pop("effective_source", None)
            return FleetRuntimeEnvNodeResponse(
                **{**payload, "hw_id": hw_id, "revision": verified_revision},
                endpoint=endpoint,
                reachable=True,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.put("/api/v1/system/env/fleet/nodes/{hw_id}", response_model=FleetRuntimeEnvNodeUpdateResponse, tags=["GCS Management"])
    async def update_fleet_node_env(hw_id: str, payload: DroneEnvUpdateRequest):
        """Proxy registry-approved single-node env edits through the GCS."""
        try:
            endpoint, node_payload = await _proxy_node_env_request(
                deps,
                hw_id,
                method="PUT",
                payload=payload.model_dump(),
            )
            return FleetRuntimeEnvNodeUpdateResponse(
                hw_id=str(hw_id),
                endpoint=endpoint,
                **node_payload,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.patch("/api/v1/system/env/fleet/nodes/{hw_id}", response_model=FleetRuntimeEnvNodeReviewResponse, tags=["GCS Management"])
    async def review_fleet_node_env(hw_id: str, payload: FleetNodeReviewRequest, request: Request):
        """Preview or save selected settings against the receiving aircraft's reviewed baseline."""
        if hw_id != payload.expected_hw_id:
            raise HTTPException(status_code=409, detail="The selected aircraft changed. Review its settings again.")
        native = payload.model_dump(exclude={"staged_preset"})
        staged = payload.staged_preset
        options = {}
        if staged is not None:
            project_actor(request)
            native["expected_identity"] = staged.receiver.model_dump(include={"node_uuid", "runtime_mode"})
            options["staged"] = staged
        endpoint, receipt = await _proxy_node_env_request(deps, hw_id, method="PATCH", payload=native, **options)
        invalid_receipt = "Aircraft settings receipt could not be verified. Reload the aircraft settings."
        try:
            result = FleetRuntimeEnvNodeReviewResponse(**{**receipt, "endpoint": endpoint})
        except ValidationError as exc:
            raise HTTPException(status_code=502, detail=invalid_receipt) from exc
        if (not result.success or result.hw_id != hw_id or not result.revision.strip()
                or (staged is not None and (result.node_uuid, result.runtime_mode) !=
                    (staged.receiver.node_uuid, staged.receiver.runtime_mode))
                or result.dry_run != payload.dry_run
                or (payload.dry_run and result.revision != payload.expected_revision)):
            raise HTTPException(status_code=502, detail=invalid_receipt)
        return result

    @router.post("/api/v1/system/env/gcs/apply", response_model=GCSRuntimeEnvApplyResponse, tags=["GCS Management"])
    def apply_gcs_env():
        """Schedule the existing GCS restart for pending installation or project settings."""
        try:
            runtime_mode = resolve_runtime_mode()
            config_values = read_env_assignments(_get_gcs_config_path())
            restart_required = _gcs_env_restart_required(config_values)
            if not restart_required:
                overrides = current_gcs_overrides(deps.get_project_service(create=False))
                restart_required = deps.background_services.settings_restart_required(overrides)
            if not restart_required:
                return GCSRuntimeEnvApplyResponse(
                    success=True,
                    status="no_restart_required",
                    message="The GCS is already using the saved settings.",
                    restart_required=False,
                    scheduled=False,
                    restart_delay_ms=0,
                    warnings=[],
                )

            configured_mode = _resolve_configured_runtime_mode(config_values, runtime_mode.mode)
            scheduled = _schedule_gcs_restart(target_mode=configured_mode)
            if not scheduled:
                return GCSRuntimeEnvApplyResponse(
                    success=True,
                    status="already_scheduled",
                    message="A GCS restart was already scheduled.",
                    restart_required=True,
                    scheduled=False,
                    restart_delay_ms=_RESTART_DELAY_MS,
                    warnings=[],
                )

            _log_event(deps, f"GCS env apply restart scheduled (mode={configured_mode})")
            return GCSRuntimeEnvApplyResponse(
                success=True,
                status="scheduled",
                message="GCS restart scheduled to apply saved settings.",
                restart_required=True,
                scheduled=True,
                restart_delay_ms=_RESTART_DELAY_MS,
                warnings=[],
            )
        except Exception as exc:
            _log_error(deps, f"GCS env apply failed: {exc}")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.put("/api/v1/system/gcs-config", response_model=GCSConfigSaveResponse, tags=["GCS Management"])
    async def save_gcs_config(payload: GCSConfigUpdateRequest | None = None):
        """Persist the safe host-local GCS config subset."""
        try:
            requested_mode = _resolve_requested_runtime_mode(payload)
            warnings: list[str] = []
            updates: dict[str, Any] = {}

            if requested_mode is not None:
                updates["MDS_MODE"] = requested_mode

            if payload is not None and payload.git_auto_push is not None:
                warnings.append("Git auto-push is retired. Project saves use station storage.")

            unsupported_fields: list[str] = []
            if payload is not None and payload.gcs_port is not None:
                unsupported_fields.append("gcs_port")
            if payload is not None and payload.acceptable_deviation is not None:
                unsupported_fields.append("acceptable_deviation")
            if unsupported_fields:
                warnings.append(
                    "The following fields are not host-local runtime settings and were not persisted here: "
                    + ", ".join(sorted(unsupported_fields))
                    + ". Manage them through the canonical fleet/runtime config flow instead."
                )

            gcs_config_path = _get_gcs_config_path()
            changed_keys = _persist_env_updates(gcs_config_path, updates) if updates else []
            config_values = read_env_assignments(gcs_config_path)
            runtime_mode = resolve_runtime_mode()
            configured_mode = _resolve_configured_runtime_mode(
                config_values,
                updates.get("MDS_MODE", runtime_mode.mode),
            )
            restart_required = configured_mode != runtime_mode.mode

            if not updates:
                status = "no_changes"
                message = "No supported host-local GCS settings were provided."
            elif changed_keys:
                status = "success"
                message = "Host-local GCS settings were persisted. Restart the GCS runtime to apply them."
            else:
                status = "success"
                message = "Requested host-local GCS settings already matched the persisted config."

            return GCSConfigSaveResponse(
                success=True,
                status=status,
                message=message,
                persisted=bool(changed_keys),
                config_path=str(gcs_config_path),
                updated_keys=changed_keys,
                configured_mode=configured_mode,
                configured_git_auto_push=False,
                restart_required=restart_required,
                warnings=warnings,
            )
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/api/v1/system/gcs-config/apply", response_model=GCSConfigApplyResponse, tags=["GCS Management"])
    async def apply_gcs_config():
        """Apply the persisted host-local runtime config by scheduling a clean GCS restart."""
        try:
            runtime_mode = resolve_runtime_mode()
            gcs_config_path = _get_gcs_config_path()
            config_values = read_env_assignments(gcs_config_path)
            configured_mode = _resolve_configured_runtime_mode(config_values, runtime_mode.mode)
            restart_required = configured_mode != runtime_mode.mode
            warnings: list[str] = []

            if not restart_required:
                return GCSConfigApplyResponse(
                    success=True,
                    status="no_restart_required",
                    message="Running GCS runtime already matches the persisted host-local config.",
                    configured_mode=configured_mode,
                    configured_git_auto_push=False,
                    restart_required=False,
                    scheduled=False,
                    restart_delay_ms=0,
                    warnings=warnings,
                )

            if runtime_mode.mode == "sitl" and configured_mode == "real":
                sitl_instance_count = await asyncio.to_thread(_list_sitl_instance_count, deps)
                if sitl_instance_count:
                    warnings.append(
                        f"{sitl_instance_count} SITL instance(s) are still running. Their mode-tagged heartbeats will be ignored after restart, but the containers themselves are not stopped automatically."
                    )

            scheduled = _schedule_gcs_restart(target_mode=configured_mode)
            if not scheduled:
                return GCSConfigApplyResponse(
                    success=True,
                    status="already_scheduled",
                    message="A GCS runtime restart was already scheduled. Wait for the launcher to recycle the session.",
                    configured_mode=configured_mode,
                    configured_git_auto_push=False,
                    restart_required=True,
                    scheduled=False,
                    restart_delay_ms=_RESTART_DELAY_MS,
                    warnings=warnings,
                )

            _log_event(
                deps,
                f"GCS runtime restart scheduled to apply host-local config (mode={configured_mode})",
            )
            return GCSConfigApplyResponse(
                success=True,
                status="scheduled",
                message="GCS restart scheduled. The launcher will relaunch the runtime with the persisted host-local config.",
                configured_mode=configured_mode,
                configured_git_auto_push=False,
                restart_required=True,
                scheduled=True,
                restart_delay_ms=_RESTART_DELAY_MS,
                warnings=warnings,
            )
        except Exception as exc:
            _log_error(deps, f"GCS runtime apply failed: {exc}")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/api/v1/system/runtime-update", response_model=GCSRuntimeUpdateResponse, tags=["GCS Management"])
    async def apply_runtime_update():
        """Schedule a constrained GCS fast-forward update when the checkout is safe to mutate in place."""
        try:
            runtime_status = await asyncio.to_thread(_build_runtime_status_response, deps)
            current_commit = runtime_status.repo_sync_status.commit
            tracking_branch = runtime_status.repo_sync_status.tracking_branch
            warnings: list[str] = []

            if runtime_status.restart_required:
                return GCSRuntimeUpdateResponse(
                    success=True,
                    status="restart_required_first",
                    message="Persisted host-local runtime changes are waiting for apply. Restart the GCS cleanly before attempting an in-place update.",
                    update_readiness=runtime_status.repo_sync_status.update_readiness,
                    current_commit=current_commit,
                    target_commit=None,
                    tracking_branch=tracking_branch,
                    pending_paths_count=0,
                    blocked_paths=[],
                    scheduled=False,
                    restart_delay_ms=0,
                    warnings=warnings,
                )

            refreshed_sync_status = _refresh_repo_sync_status(deps)
            tracking_branch = refreshed_sync_status.tracking_branch
            target_commit = _resolve_target_commit(tracking_branch)

            if refreshed_sync_status.update_readiness != "ready_to_fast_forward":
                return GCSRuntimeUpdateResponse(
                    success=True,
                    status=refreshed_sync_status.update_readiness,
                    message=refreshed_sync_status.update_summary,
                    update_readiness=refreshed_sync_status.update_readiness,
                    current_commit=refreshed_sync_status.commit,
                    target_commit=target_commit,
                    tracking_branch=tracking_branch,
                    pending_paths_count=0,
                    blocked_paths=[],
                    scheduled=False,
                    restart_delay_ms=0,
                    warnings=warnings,
                )

            if not target_commit:
                raise HTTPException(409, "The tracking revision is unavailable. Refresh and retry.")
            if not all(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit or "")
                       for commit in (refreshed_sync_status.commit, target_commit)):
                raise HTTPException(409, "The update needs full Git revisions. Refresh and retry.")
            pending_paths = _list_pending_update_paths(refreshed_sync_status.commit, target_commit)
            blocked_paths = _blocked_gcs_update_paths(pending_paths)
            if blocked_paths:
                warnings.append(
                    "The full GCS installer applies dashboard, launcher, recovery worker, tooling, and dependency changes."
                )
                return GCSRuntimeUpdateResponse(
                    success=True,
                    status="manual_update_required",
                    message="Incoming changes require the full GCS installer.",
                    update_readiness=refreshed_sync_status.update_readiness,
                    current_commit=refreshed_sync_status.commit,
                    target_commit=target_commit,
                    tracking_branch=tracking_branch,
                    pending_paths_count=len(pending_paths),
                    blocked_paths=blocked_paths,
                    scheduled=False,
                    restart_delay_ms=0,
                    warnings=warnings,
                )

            running = getattr(deps, "running_gcs_software", None)
            if (not running or running.commit != refreshed_sync_status.commit
                    or running.branch != refreshed_sync_status.branch or running.tracked_changes is not False):
                raise HTTPException(409, "Restart the GCS on the clean checkout before updating.")
            scheduled = _schedule_gcs_runtime_update(
                target_mode=runtime_status.mode,
                current_commit=refreshed_sync_status.commit,
                target_commit=target_commit,
                branch=refreshed_sync_status.branch,
                state_dir=deps.Params.GCS_COMMAND_STATE_DIR,
                running=running,
            )
            if not scheduled:
                return GCSRuntimeUpdateResponse(
                    success=True,
                    status="already_scheduled",
                    message="A controlled GCS update was already scheduled. Wait for the launcher to recycle the runtime.",
                    update_readiness=refreshed_sync_status.update_readiness,
                    current_commit=refreshed_sync_status.commit,
                    target_commit=target_commit,
                    tracking_branch=tracking_branch,
                    pending_paths_count=len(pending_paths),
                    blocked_paths=[],
                    scheduled=False,
                    restart_delay_ms=_RESTART_DELAY_MS,
                    warnings=warnings,
                )

            _log_event(
                deps,
                f"Controlled GCS fast-forward update scheduled (tracking_branch={tracking_branch}, target_commit={target_commit or 'unknown'})",
            )
            return GCSRuntimeUpdateResponse(
                success=True,
                status="scheduled",
                message="Updating the station to the reviewed revision.",
                update_readiness=refreshed_sync_status.update_readiness,
                current_commit=refreshed_sync_status.commit,
                target_commit=target_commit,
                previous_launch_id=running.launch_id,
                tracking_branch=tracking_branch,
                pending_paths_count=len(pending_paths),
                blocked_paths=[],
                scheduled=True,
                restart_delay_ms=_RESTART_DELAY_MS,
                warnings=warnings,
            )
        except HTTPException:
            raise
        except Exception as exc:
            _log_error(deps, f"GCS runtime update failed: {exc}")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.get("/api/v1/fleet/network-details", tags=["Network"])
    async def get_network_info():
        """Get per-drone network metadata gathered from heartbeats."""
        try:
            return JSONResponse(content=deps.get_network_info_from_heartbeats())
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    return router
