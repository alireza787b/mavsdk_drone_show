"""Compose installed station configuration with its saved project provenance."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
import json

from src.project_data.contracts import RevisionConflict
from src.project_data.deployments import DeploymentStore
from src.project_data.receiver_configuration import (
    ReceiverConfigurationStore, ReceiverTarget, effective_configuration_digest,
)
from src.project_data.resources import (
    FleetEntry,
    configuration_schema_version,
    native_origin_fields,
    validate_configuration,
)
from src.project_data.station_mission_assets import installed_show_selection_digest
from src.project_data.station_sources import normalize_legacy_fleet_transport
from src.project_data.workspace import selection
from src.project_data.settings_preset import read_profile_record, active_profile_entries, empty_settings_preset

_PORTABLE_FIELDS = ("callsign", "color", "notes", "extensions")


def effective_station_configuration(station, saved):
    """Use one station snapshot for active transport, formation and origin."""
    portable = {row["hw_id"]: row for row in saved["data"]["fleet"]}
    fleet, swarm = station.read_pair()
    effective = []
    for source in fleet:
        row = {key: source[key] for key in FleetEntry.model_fields if key in source}
        normalize_legacy_fleet_transport(row)
        # Parse identity using the same model as portable rows, including legacy decimal strings.
        native = FleetEntry.model_validate(row).model_dump(exclude_none=True)
        if "extensions" in source:
            native["extensions"] = source["extensions"]
        if design := portable.get(native["hw_id"]):
            native = {key: value for key, value in native.items() if key not in _PORTABLE_FIELDS}
            native.update({key: design[key] for key in _PORTABLE_FIELDS if key in design})
        effective.append(native)
    source_origin = station.read_origin()
    origin = native_origin_fields(source_origin) if source_origin is not None else None
    if origin is not None and "extensions" in source_origin:
        origin["extensions"] = source_origin["extensions"]
    version = configuration_schema_version(effective, origin, current=saved["schema_version"])
    return {"schema_version": version, "data": validate_configuration(effective, swarm, origin, schema_version=version)}


def _service(deps):
    if getattr(deps, "active_station_store", lambda: None)() is None:
        raise RuntimeError("Configuration delivery requires the managed station snapshot")
    service = deps.get_project_service(create=False)
    if service is None:
        raise LookupError("No station project")
    return service


def _target(candidate, configured, workspace_generation):
    return ReceiverTarget(candidate_id=candidate.candidate_id, node_uuid=candidate.node_uuid,
        hw_id=int(candidate.hw_id), runtime_mode=candidate.runtime_mode,
        token_id=candidate.machine_token_id, endpoint=configured["ip"],
        workspace_generation=workspace_generation)


@dataclass(frozen=True)
class ReceiverPublication:
    target: ReceiverTarget
    project_id: str
    resource_revision: int
    resource_digest: str
    mission_source_digest: str | None
    effective: dict
    effective_digest: str
    effective_equals_project: bool
    assignment: dict | None

    @property
    def expected_generation(self):
        return self.assignment["generation"] if self.assignment else None

    def _pin(self):
        return (self.target, self.project_id, self.resource_revision, self.resource_digest,
                self.mission_source_digest, self.effective_digest)

    def same_basis(self, other):
        return self._pin() == other._pin()

    def current(self, store):
        head = self.assignment
        if head is None or (
            head["project_id"], head["resource_revision"], head["resource_digest"],
            head.get("mission_source_digest")
        ) != (self.project_id, self.resource_revision, self.resource_digest, self.mission_source_digest):
            return None
        pin = head.get("effective_configuration_digest")
        if pin != self.effective_digest and (pin is not None or not self.effective_equals_project):
            return None
        return store._current_in_transaction(head, self.target, obsolete_target_is_missing=True)


@contextmanager
def enrolled_receiver(deps, hw_id, *, authenticated, authorize=None):
    service = _service(deps)
    with deps.fleet_candidate_registry.enrolled_receiver(
        str(hw_id), runtime_mode=deps.project_mode, load_config=deps.load_config,
        require_unique_machine_principal=authenticated,
    ) as (candidate, configured):
        if authorize is not None:
            authorize(candidate)
        yield service, deps.active_station_store(), candidate, configured, deps.fleet_candidate_registry


def read_publication(service, station, candidate, configured, registry=None):
    generation, project_id = selection(service.catalog)
    if not project_id:
        raise LookupError("No station project")
    record = service.get_resource(project_id, "fleet-plan")
    if record is None:
        raise LookupError("No saved fleet")
    target = _target(candidate, configured, generation)
    saved = record["payload"]
    if not any(row["hw_id"] == target.hw_id for row in saved["data"]["fleet"]):
        raise LookupError("Save the enrolled aircraft definition in Mission Config.")
    effective = effective_station_configuration(station, saved)
    if registry is not None:
        policies = registry.control_policy_snapshot()
        if policies:
            effective['endpoint_policies'] = [policies[key].model_dump() for key in sorted(policies, key=int)]
    preset_revision, profile = read_profile_record(service.catalog, project_id, 'node')
    if preset_revision:
        effective['node_settings'] = {**empty_settings_preset(), 'entries': active_profile_entries(profile)}
    effective_pin = effective_configuration_digest(effective)
    return ReceiverPublication(target, project_id, record["revision"], record["digest"],
                        installed_show_selection_digest(service), effective, effective_pin,
                        effective_pin == effective_configuration_digest(saved),
                        DeploymentStore(service).current_configuration_in_transaction())


def _require_normal_scope(service, station, basis, *, authenticated):
    target = basis.target
    db = service.catalog._db
    # A prior explicit review can authorize this same receiver within this workspace.
    targets = db.execute("""SELECT target FROM configuration_delivery_intents
        WHERE project_id=? AND hw_id=? ORDER BY generation DESC LIMIT 1""",
        (basis.project_id, str(target.hw_id))).fetchone()
    if targets is not None:
        previous = json.loads(targets[0])
        if all(previous.get(field) == getattr(target, field) for field in (
            "candidate_id", "node_uuid", "hw_id", "runtime_mode", "token_id", "workspace_generation",
        )):
            return
    decision = station.enrollment_scope_review(target.candidate_id, basis.project_id, target.workspace_generation)
    if decision is None:
        if target.workspace_generation != 1:
            raise RevisionConflict("Review receiver delivery for the selected project workspace.")
        decision = station.latest_enrollment_decision(target.candidate_id)
    enrollment = decision["payload"] if decision is not None else {}
    if (enrollment.get("node_uuid") != target.node_uuid or str(enrollment.get("hw_id")) != str(target.hw_id)
            or enrollment.get("runtime_mode") != target.runtime_mode
            or (authenticated and enrollment.get("machine_token_id") != target.token_id)):
        raise RevisionConflict("Review this receiver's committed enrollment before publishing configuration.")
    imported = db.execute("""SELECT h.created_at FROM project_workspace_history h
        JOIN project_provenance p USING (project_id) WHERE h.generation=?
        AND p.source_snapshot_digest IS NOT NULL""", (target.workspace_generation,)).fetchone()
    if imported is not None and decision["timestamp"] < int(datetime.fromisoformat(imported[0]).timestamp() * 1000):
        raise RevisionConflict("Review receiver delivery for the restored project workspace.")


def prepare_publication(receiver, service, basis, *, actor, expected_generation, normal=False, authenticated=False):
    @contextmanager
    def recheck():
        with receiver() as inputs:
            if inputs[0] is not service:
                raise RevisionConflict("Station configuration storage changed. Reload and review.")
            with service.catalog._transaction(write=False):
                latest = read_publication(*inputs)
                if not basis.same_basis(latest):
                    raise RevisionConflict("Aircraft enrollment or station configuration changed. Reload and review.")
                if normal:
                    _require_normal_scope(service, inputs[1], latest, authenticated=authenticated)
            yield latest.effective

    return ReceiverConfigurationStore(service).prepare(
        target=basis.target, project_id=basis.project_id, resource_revision=basis.resource_revision,
        expected_generation=expected_generation, actor=actor, mission_source_digest=basis.mission_source_digest,
        effective_configuration=basis.effective, recheck_effective_configuration=recheck)


def current_publication(deps, hw_id, *, authenticated, authorize=None, publish_missing=True, expected_scope=None):
    """Read or publish the current authoritative basis for one allowed receiver."""
    def receiver():
        return enrolled_receiver(deps, hw_id, authenticated=authenticated, authorize=authorize)

    def read_current(inputs):
        basis = read_publication(*inputs)
        if expected_scope is not None and (basis.project_id, basis.target.workspace_generation) != expected_scope:
            raise RevisionConflict("The selected project changed. Review configuration recovery again.")
        return basis

    with receiver() as inputs:
        service, station = inputs[:2]
        store = ReceiverConfigurationStore(service)
        with service.catalog._transaction(write=False):
            basis = read_current(inputs)
            result = basis.current(store)
            if result is not None:
                return result
            if not publish_missing:
                raise RevisionConflict("Receiver assignment changed. Fetch its current configuration.")
            _require_normal_scope(service, station, basis, authenticated=authenticated)

    prepare_publication(receiver, service, basis, actor="station-receiver-publication",
                        expected_generation=basis.expected_generation, normal=True, authenticated=authenticated)
    with receiver() as inputs:
        if inputs[0] is not service:
            raise RevisionConflict("Station configuration storage changed. Reload and review.")
        with service.catalog._transaction(write=False):
            latest = read_current(inputs)
            if not basis.same_basis(latest) or (result := latest.current(store)) is None:
                raise RevisionConflict("Receiver assignment changed. Fetch its current configuration.")
            return result


