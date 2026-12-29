"""Read-only comparison of station-owned assignments and accepted node evidence."""
from __future__ import annotations

from schemas import DataSettingsSummary
from src.smart_swarm_contract import topology_revision

_LABELS = {"current": "Synced", "pending": "Pending", "review": "Review", "last_seen": "Last seen", "unknown": "Unknown"}


def data_settings_summary(hw_id, heartbeat, presence, publication):
    assignments = publication.get("assignments", {})
    assignment = assignments.get(str(hw_id))
    receiver_state = publication.get("receivers", {}).get(str(hw_id))
    native = (heartbeat.get("network_info") or {}).get("native_lifecycle") or {}
    can_resync = receiver_state in {"available", "unavailable", "review_required"}

    def result(state, stage, reason, detail, **extra):
        return DataSettingsSummary(state=state, label=_LABELS[state], stage=stage,
                                   reason=reason, detail=detail, can_resync=can_resync, **extra)

    # FC telemetry alone cannot refresh the configuration report's clock.
    if presence.get("heartbeat_recent") is not True:
        return result("last_seen" if native else "unknown", "waiting", "offline",
                      "Waiting for a fresh aircraft configuration report.")
    if not publication.get("current"):
        return result("pending", "checking", "assignment_check", "Checking the current station assignment.")
    if receiver_state == "review_required":
        return result("review", "review", "receiver_review", "Receiver identity or station assignment needs review.")
    if not assignment or not native:
        return result("unknown", "unknown", "no_evidence", "Current receiver configuration is not confirmed.")
    if any(native.get(key) != assignment.get(key) for key in (
            "node_uuid", "hw_id", "runtime_mode", "machine_token_id")):
        return result("review", "review", "receiver_identity", "Receiver identity changed; review enrollment.")
    projection = assignment["projection"]
    scope = {key: projection[key] for key in ("deployment_id", "project_id", "incarnation")}
    expected = {"revision": projection["revision"], "digest": projection["digest"], "scope": scope}

    def matches(evidence):
        return bool(evidence and evidence.get("scope") == scope
                    and evidence.get("digest") == expected["digest"]
                    and isinstance(evidence.get("revision"), int)
                    and 0 < evidence["revision"] <= expected["revision"])

    selected, running = native.get("selected"), native.get("running")
    received = matches(selected)
    boot = native.get("generation")
    active = bool(native.get("state") == "active" and matches(running) and boot
                  and running.get("boot_id") == boot)
    consumers = sorted(set(native.get("verified_consumers") or []) & {"fleet", "swarm", "api-origin"})
    common = {"expected": expected, "received": received, "running": active, "verified_consumers": consumers}
    if native.get("state") in {"recovery_required", "stopped"} or native.get("delivery_state") in {
            "review_required", "access_denied", "storage_error"}:
        return result("review", "review", "receiver_state", "Receiver data and settings need review.", **common)
    if not received:
        return result("pending", "receiving", "receiving", "Waiting for the assigned data to be received.", **common)
    required_consumers = {"fleet", "swarm"}
    if projection["payload"].get("origin") is not None:
        required_consumers.add("api-origin")
    if not active or not required_consumers.issubset(consumers):
        return result("pending", "activating", "activation", "Waiting for active receiver readback.", **common)
    entries = (projection.get("node_settings") or {}).get("entries") or {}
    override_keys = sorted(set(native.get("settings_override_keys") or []) & entries.keys())
    if override_keys:
        return result("review", "review", "local_overrides", "Board-local settings override the station preset.",
                      settings_override_keys=override_keys, **common)
    if entries and native.get("settings_verified") is not True:
        return result("pending", "checking", "settings_readback", "Waiting for settings readback.", **common)
    if native.get("formation_observed") is not True:
        return result("pending", "checking", "formation_readback", "Waiting for formation readback.", **common)
    formation = native.get("active_formation")
    if formation and not formation.get("applied_revision"):
        return result("unknown", "waiting", "controller_readback",
                      "Settings received. The flight controller session has not confirmed the layout.", **common)
    assignments = projection["payload"]["swarm"]
    own = next((row for row in assignments if str(row["hw_id"]) == str(hw_id)), None)
    revision = topology_revision(assignments) if own else None
    if formation and (not own or formation.get("applied_revision") != revision
                      or str(formation.get("follow")) != str(own["follow"])):
        return result("pending", "activating", "formation_activation",
                      "Waiting for the active formation to adopt this layout.", **common)
    return result("current", "synced", "verified", "Assigned data and settings are active.",
                  formation_revision=revision, **common)


def publication_snapshot(deps):
    worker = getattr(deps, "configuration_publication", None)
    return worker.snapshot() if worker is not None and callable(getattr(worker, "snapshot", None)) else {}
