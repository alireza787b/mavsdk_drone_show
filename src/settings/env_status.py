"""Compact environment posture summaries for GCS and node diagnostics."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mds_logging.drone import running_console_log_level
from src.px4_params.catalog import (
    DOCS_CACHE_AGE_KEY, DOCS_CACHE_CAPACITY_KEY, DOCS_ONLINE_KEY, docs_cache_policy, online_docs_enabled,
)
from src.settings.env_files import env_assignments, env_file_revision, read_env_assignments, read_env_text, resolve_env_target
from src.settings.env_registry import EnvRegistryEntry, EnvRegistryError, coerce_value, load_env_registry, redact_value
from src.settings.identity import load_node_identity, resolve_hw_id_info
from src.settings.runtime import get_local_env_path, get_node_identity_path, resolve_runtime_mode


def build_node_env_summary() -> dict[str, Any]:
    """Return a safe, read-only node env posture without exposing values."""
    registry = load_env_registry()
    local_env_path = get_local_env_path()
    return _node_env_summary(
        registry, local_env_path, read_env_assignments(local_env_path), local_env_path.is_file(),
    )


def _node_env_summary(registry, local_env_path, values, present):
    node_identity_path = get_node_identity_path()
    classified = registry.classify_keys(values)
    runtime_mode = resolve_runtime_mode()
    identity = resolve_hw_id_info()
    node_keys = {entry.name for entry in registry.list_entries(scope="node", include_hidden=True)}
    configured_node_keys = sorted(key for key in classified["known"] if key in node_keys)

    warnings: list[str] = []
    if classified["unknown"]:
        warnings.append("Node local.env contains unregistered keys.")
    if classified["deprecated"]:
        warnings.append("Node local.env contains deprecated keys.")
    if identity.hw_id is None:
        warnings.append("Node hardware identity is unresolved.")

    return {
        "status_source": "registry",
        "registry_version": registry.version,
        "registry_hash": registry.content_hash,
        "local_env_path": str(local_env_path),
        "local_env_present": present,
        "node_identity_path": str(node_identity_path),
        "node_identity_present": node_identity_path.is_file(),
        "runtime_mode": runtime_mode.mode,
        "runtime_mode_source": runtime_mode.source,
        "hw_id": identity.hw_id,
        "hw_id_source": identity.source,
        "configured_key_count": len(classified["known"]),
        "configured_node_key_count": len(configured_node_keys),
        "registered_node_key_count": len(node_keys),
        "unknown_keys": classified["unknown"],
        "deprecated_keys": classified["deprecated"],
        "warnings": warnings,
    }


def build_env_value_payload(entry: EnvRegistryEntry, values: dict[str, str], *, group_label: str | None = None) -> dict[str, Any]:
    """Return one registry entry paired with a safe current value."""
    value_present = entry.name in values
    raw_value = values.get(entry.name)
    return {
        "name": entry.name,
        "title": entry.title,
        "scope": entry.scope,
        "domain": entry.domain,
        "group_label": group_label,
        "source_of_truth": entry.source_of_truth,
        "value_type": entry.value_type,
        "value": redact_value(entry, raw_value) if value_present else None,
        "value_present": value_present,
        "secret": entry.secret,
        "secret_configured": bool(entry.secret and raw_value),
        "default": redact_value(entry, entry.default),
        "editable": entry.editable,
        "ui_visibility": entry.ui_visibility,
        "restart_required": entry.restart_required,
        "apply_action": entry.apply_action,
        "params_attribute": entry.params_attribute,
        "minimum": entry.minimum,
        "exclusive_minimum": entry.exclusive_minimum,
        "maximum": entry.maximum,
        "allowed_values": list(entry.allowed_values),
        "docs": entry.docs,
        "deprecated": entry.deprecated,
        "replacement": entry.replacement,
        "notes": entry.notes,
    }


@dataclass(frozen=True)
class NodeEnvBinding:
    hw_id: str
    mode: str
    manifest_path: Path
    manifest_target: Path
    manifest_present: bool
    node_uuid: str | None

    def revision(self, path, target, text, registry):
        return env_file_revision(
            path, target, text, registry.content_hash, self.mode, self.hw_id,
            str(self.manifest_path), str(self.manifest_target), self.manifest_present, self.node_uuid,
        )


def node_env_binding(running_hw_id, values) -> NodeEnvBinding | None:
    """Compare this serving process with its independently configured hardware identity."""
    mode = resolve_runtime_mode().mode
    identity_path = get_node_identity_path()
    manifest = load_node_identity(identity_path)
    ids = [running_hw_id]
    configured = [mapping["MDS_HW_ID"] for mapping in (os.environ, values) if "MDS_HW_ID" in mapping]
    if manifest is not None:
        configured.append(manifest.get("hw_id"))
    elif identity_path.exists() or identity_path.is_symlink():
        return None
    if not configured:
        return None
    ids.extend(configured)
    if any(not re.fullmatch(r"[0-9]+", str(value)) for value in ids):
        return None
    canonical = {str(value).lstrip("0") for value in ids}
    if len(canonical) != 1 or "" in canonical:
        return None
    node_uuid = manifest.get("node_uuid") if manifest is not None else None
    if node_uuid is not None and not isinstance(node_uuid, str):
        return None
    return NodeEnvBinding(canonical.pop(), mode, identity_path.absolute(), identity_path.resolve(),
                          manifest is not None, node_uuid)


def build_node_env_response(*, running_hw_id=None, running_params=None, include_hidden: bool = False) -> dict[str, Any]:
    """Return node-local env values with registry metadata and safe redaction."""
    registry = load_env_registry()
    local_env_path = get_local_env_path()
    target = resolve_env_target(local_env_path)
    text = read_env_text(target)
    values = env_assignments(text)
    classified = registry.classify_keys(values)
    summary = _node_env_summary(registry, local_env_path, values, text is not None)
    warnings = list(summary.get("warnings") or [])
    binding = node_env_binding(running_hw_id, values)
    if binding is None:
        warnings.append("Companion identity is missing or inconsistent. Reviewed settings edits are unavailable.")

    entries = [
        build_env_value_payload(entry, values, group_label=registry.group_label(entry.domain))
        for entry in registry.list_entries(scope="node", include_hidden=include_hidden)
    ]
    if binding:
        effective = {"MDS_LOG_LEVEL": running_console_log_level()}
        if running_params is not None:
            log_jobs = getattr(running_params, "ULOG_DOWNLOAD_MAX_JOBS", None)
            if type(log_jobs) is int:
                effective["MDS_ULOG_DOWNLOAD_MAX_JOBS"] = str(max(1, log_jobs))
            log_retention = getattr(running_params, "ULOG_DOWNLOAD_JOB_TTL_SEC", None)
            if type(log_retention) is float:
                effective["MDS_ULOG_DOWNLOAD_JOB_TTL_SEC"] = str(log_retention)
            age, capacity = docs_cache_policy(running_params)
            effective.update({
                DOCS_ONLINE_KEY: "true" if online_docs_enabled(running_params) else "false",
                DOCS_CACHE_AGE_KEY: str(age),
                DOCS_CACHE_CAPACITY_KEY: str(capacity),
            })
        for entry in entries:
            value = effective.get(entry["name"])
            if value is None and running_params is not None and entry["params_attribute"] and not entry["secret"]:
                raw = getattr(running_params, entry["params_attribute"], None)
                if type(raw) in (str, bool, int, float):
                    try:
                        value = coerce_value(registry.require(entry["name"]), raw)
                    except ValueError:
                        pass
            if value is not None and not entry["secret"]:
                entry.update(effective_value=value, effective_source="running_companion")

    return {
        "config_path": str(local_env_path),
        "config_present": text is not None,
        "hw_id": binding.hw_id if binding else None,
        "node_uuid": binding.node_uuid if binding else None,
        "revision": binding.revision(local_env_path, target, text, registry) if binding else None,
        "registry_version": registry.version,
        "registry_hash": registry.content_hash,
        "values": entries,
        "unknown_keys": classified["unknown"],
        "deprecated_keys": classified["deprecated"],
        "summary": summary,
        "warnings": warnings,
    }


def validate_node_env_updates(updates: dict[str, Any], registry=None) -> tuple[dict[str, str], list[str], list[str], bool]:
    """Validate node-local env updates against the canonical registry."""
    registry = registry or load_env_registry()
    validated: dict[str, str] = {}
    warnings: list[str] = []
    apply_actions: set[str] = set()
    restart_required = False

    for key, value in updates.items():
        entry = registry.get(key)
        if entry is None:
            raise EnvRegistryError(f"{key} is not registered in the MDS environment registry")
        if entry.scope != "node":
            raise EnvRegistryError(f"{key} is a {entry.scope} key and cannot be written to node local.env")
        if entry.deprecated:
            replacement = f"; use {entry.replacement}" if entry.replacement else ""
            raise EnvRegistryError(f"{key} is deprecated{replacement}")
        if not entry.editable:
            raise EnvRegistryError(f"{key} is not editable through the node env API")

        if isinstance(value, str) and any(ch in value for ch in ("\r", "\n", "\0")):
            raise EnvRegistryError(f"{key} must have a single-line value")
        validated[key] = coerce_value(entry, value)
        apply_actions.add(entry.apply_action)
        if entry.restart_required != "none" or entry.apply_action != "none":
            restart_required = True
        if entry.ui_visibility == "advanced":
            warnings.append(f"{key} is an advanced node setting; verify recovery access before applying.")

    return validated, warnings, sorted(action for action in apply_actions if action != "none"), restart_required


def validate_node_env_candidate(current, updates, registry=None):
    """Check related settings against the final saved baseline, under its write lock."""
    from src.settings.swarm_policy import resolve_swarm_settings

    registry = registry or load_env_registry()
    if any(registry.require(key).domain == 'smart_swarm' for key in updates):
        resolve_swarm_settings({**current, **updates}, registry)
    precision_keys = {
        entry.name for entry in registry.list_entries(scope='node', domain='precision_move')
    }
    if precision_keys.intersection(updates):
        final = {}
        for key in precision_keys:
            entry = registry.require(key)
            raw = updates.get(key, current.get(key, entry.default))
            final[key] = float(coerce_value(entry, raw))

        def relation(left, right, message, *, at_least=False):
            if left not in final or right not in final:
                return
            valid = final[left] >= final[right] if at_least else final[left] <= final[right]
            if not valid:
                raise EnvRegistryError(message)

        relation('MDS_PRECISION_MOVE_DEFAULT_SPEED_MPS', 'MDS_PRECISION_MOVE_MAX_SPEED_MPS',
                 'Precision Move default speed must not exceed its maximum speed')
        relation('MDS_PRECISION_MOVE_MAX_VERTICAL_SPEED_MPS', 'MDS_PRECISION_MOVE_MAX_SPEED_MPS',
                 'Precision Move vertical speed must not exceed its maximum speed')
        relation('MDS_PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M', 'MDS_PRECISION_MOVE_MIN_POSITION_TOLERANCE_M',
                 'Precision Move default position tolerance must be at least its minimum', at_least=True)
        relation('MDS_PRECISION_MOVE_DEFAULT_TIMEOUT_SEC', 'MDS_PRECISION_MOVE_MAX_TIMEOUT_SEC',
                 'Precision Move default timeout must not exceed its maximum timeout')


def build_node_env_summary_safe() -> dict[str, Any]:
    """Best-effort wrapper used by node APIs so env diagnostics never break git status."""
    try:
        return build_node_env_summary()
    except (EnvRegistryError, OSError, ValueError) as exc:
        return {
            "status_source": "error",
            "registry_version": 0,
            "registry_hash": "",
            "local_env_path": str(get_local_env_path()),
            "local_env_present": False,
            "node_identity_path": str(get_node_identity_path()),
            "node_identity_present": False,
            "runtime_mode": "unknown",
            "runtime_mode_source": "error",
            "hw_id": None,
            "hw_id_source": "error",
            "configured_key_count": 0,
            "configured_node_key_count": 0,
            "registered_node_key_count": 0,
            "unknown_keys": [],
            "deprecated_keys": [],
            "warnings": [f"Node env summary unavailable: {exc}"],
        }
