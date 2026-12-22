"""Receiver-specific immutable projection in the existing assignment journal.

This owner performs local storage work only. Its caller holds enrollment stable
and authorizes the reviewer/fetcher. An intent is not a native application receipt.
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, contextmanager
import hashlib
import json
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field

from src.network_address import host_address
from .catalog import _now
from .contracts import MAX_PAYLOAD_BYTES, MAX_REVISION, RevisionConflict, canonical_bytes
from .deployments import DeploymentStore
from .node_cache import FleetPlanProjection, build_projection
from .endpoint_policies import canonical_endpoint_policies
from .station_mission_assets import installed_show_selection_digest, snapshot_installed_shows
from .workspace import selection


class ReceiverTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    candidate_id: str = Field(min_length=1, max_length=512)
    node_uuid: str = Field(pattern=r"^[A-Za-z0-9._-]{1,80}$")
    hw_id: int = Field(gt=0, le=MAX_REVISION)
    runtime_mode: str = Field(pattern=r"^(real|sitl)$")
    token_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,128}$")
    endpoint: str = Field(min_length=1, max_length=254)
    workspace_generation: int = Field(gt=0, le=MAX_REVISION)


def effective_configuration_digest(envelope):
    return hashlib.sha256(canonical_bytes(envelope)).hexdigest()


class ReceiverConfigurationStore:
    def __init__(self, service):
        self.service = service
        self.catalog = service.catalog
        self.deployments = DeploymentStore(service)

    def _workspace(self, target, project_id):
        if selection(self.catalog) != (target.workspace_generation, project_id):
            raise RevisionConflict("Station project changed. Reload the aircraft configuration.")

    def _read(self, assignment, target):
        row = self.catalog._db.execute("""SELECT * FROM configuration_delivery_intents
            WHERE deployment_id=? AND generation=? AND hw_id=?""",
            (assignment["deployment_id"], assignment["generation"], str(target.hw_id))).fetchone()
        if row is None:
            return None
        # The target has no credential material; its token ID is a reviewed principal reference.
        encoded_target = canonical_bytes(target.model_dump()).decode()
        if row["target"] != encoded_target:
            raise RevisionConflict("Reviewed receiver identity or installation changed.")
        if ((row["project_id"], row["resource_revision"], row["resource_digest"])
                != (assignment["project_id"], assignment["resource_revision"], assignment["resource_digest"])):
            raise ValueError("Receiver intent differs from the immutable assignment")
        with self.service.assets.open(row["projection_asset_digest"]) as stream:
            encoded = stream.read(MAX_PAYLOAD_BYTES + 1)
        value = FleetPlanProjection.model_validate(json.loads(encoded))
        if canonical_bytes(value.model_dump()) != encoded:
            raise ValueError("Receiver projection is not canonical")
        if (value.mission_assets is None) != (assignment.get('mission_source_digest') is None):
            raise ValueError('Receiver mission manifest differs from its immutable assignment')
        effective = None
        if (pin := assignment.get("effective_configuration_digest")) is not None:
            effective = {"schema_version": value.schema_version, "data": value.payload}
            if value.endpoint_policies:
                effective['endpoint_policies'] = [policy.model_dump() for policy in value.endpoint_policies]
            if value.node_settings is not None:
                effective['node_settings'] = value.node_settings.model_dump()
            if effective_configuration_digest(effective) != pin:
                raise ValueError("Receiver projection differs from its pinned effective configuration")
            self._receiver_row(target, effective)
        # The immutable intent's object hash binds its receiver-specific manifest.
        # Never reconstruct it from today's installed station selection.
        expected = self._projection(assignment, target, effective_configuration=effective,
                                    mission_assets=value.mission_assets)
        if value != expected or row["projection_digest"] != value.digest:
            raise ValueError("Receiver projection differs from its reviewed assignment")
        return {"intent_id": row["intent_id"], "projection": value.model_dump()}

    @staticmethod
    def _projection(assignment, target, *, effective_configuration=None, mission_assets=None):
        record = assignment["configuration"]
        configuration = effective_configuration if effective_configuration is not None else record["payload"]
        return build_projection(
            deployment_id=assignment["deployment_id"], project_id=assignment["project_id"],
            device_uuid=target.node_uuid, hw_id=target.hw_id, runtime_mode=target.runtime_mode,
            # Stable per enrollment; subsequent data revisions use the same local pairing.
            incarnation=str(uuid5(NAMESPACE_URL, "mds-enrollment:" + target.candidate_id)),
            revision=assignment["generation"], payload=configuration["data"],
            schema_version=configuration["schema_version"], source_catalog_digest=record["digest"],
            mission_assets=mission_assets, endpoint_policies=configuration.get('endpoint_policies'),
            node_settings=configuration.get('node_settings'))

    @staticmethod
    def _receiver_row(target, configuration):
        own = next((row for row in configuration["data"]["fleet"] if row["hw_id"] == target.hw_id), None)
        if own is None or host_address(own["ip"]) != host_address(target.endpoint):
            raise RevisionConflict("Save the current aircraft definition before delivering its configuration.")
        return own

    def _saved_receiver_row(self, target, project_id, resource_revision, effective_configuration):
        self._workspace(target, project_id)
        record = self.service.get_resource(project_id, 'fleet-plan')
        if record is None or record['revision'] != resource_revision:
            raise RevisionConflict('Saved fleet changed. Reload and review its current revision.')
        configuration = effective_configuration if effective_configuration is not None else record["payload"]
        return self._receiver_row(target, configuration)

    def _validate_effective_configuration(self, configuration):
        if (not isinstance(configuration, dict) or not {"schema_version", "data"} <= configuration.keys()
                or configuration.keys() - {"schema_version", "data", "endpoint_policies", "node_settings"}):
            raise ValueError("Effective configuration requires schema_version and data")
        version = configuration["schema_version"]
        data = self.service.validate_resource_payload("fleet-plan", configuration["data"], version)
        result = {"schema_version": version, "data": data}
        policies = canonical_endpoint_policies(configuration.get('endpoint_policies'), data['fleet'])
        if policies:
            result['endpoint_policies'] = policies
        if 'node_settings' in configuration:
            from .settings_preset import PortableSettingsProfile
            profile = PortableSettingsProfile.model_validate(configuration['node_settings'])
            if profile.scope != 'node':
                raise ValueError('Receiver settings require node scope')
            result['node_settings'] = profile.model_dump()
        return result

    @contextmanager
    def _current_effective_configuration(self, expected, recheck):
        if recheck is None:
            yield
            return
        # Acquire the station snapshot before the catalog transaction and hold it through commit.
        with recheck() as current:
            if current is None or effective_configuration_digest(self._validate_effective_configuration(current)) != expected:
                raise RevisionConflict("Station effective configuration changed. Review again.")
            yield

    def prepare(self, *, target: ReceiverTarget, project_id: str, resource_revision: int,
                expected_generation: int | None, actor: str, mission_source_digest: str | None = None,
                effective_configuration: dict | None = None,
                recheck_effective_configuration: Callable[[], AbstractContextManager[dict | None]] | None = None):
        """Publish the saved plan or a trusted effective snapshot.

        For mutable station inputs, recheck yields the current envelope from a
        station snapshot that stays open through the catalog commit.
        """
        # Revalidate nested caller models at the administrative boundary.
        target = ReceiverTarget.model_validate(target.model_dump())
        effective_digest = None
        if effective_configuration is not None:
            effective_configuration = self._validate_effective_configuration(effective_configuration)
            effective_digest = effective_configuration_digest(effective_configuration)
        elif recheck_effective_configuration is not None:
            raise ValueError("An effective configuration is required for a station recheck")
        with self.catalog._transaction(write=False):
            own = self._saved_receiver_row(target, project_id, resource_revision, effective_configuration)
            if installed_show_selection_digest(self.service) != mission_source_digest:
                raise RevisionConflict('Installed mission sources changed. Review the current selection.')
            position = own['pos_id']
        snapshot = (snapshot_installed_shows(self.service, hw_id=target.hw_id, pos_id=position)
                    if mission_source_digest is not None else None)
        if snapshot is not None and snapshot.selection_digest != mission_source_digest:
            raise RevisionConflict('Installed mission sources changed. Review the current selection.')
        with (
            self._current_effective_configuration(effective_digest, recheck_effective_configuration),
            self.catalog._transaction(),
        ):
            own = self._saved_receiver_row(target, project_id, resource_revision, effective_configuration)
            if own['pos_id'] != position or installed_show_selection_digest(self.service) != mission_source_digest:
                raise RevisionConflict('Aircraft position or installed mission sources changed. Review again.')
            if snapshot is not None:
                snapshot.require_current(self.service)
            head = self.deployments.current_configuration_in_transaction()
            stale_basis = expected_generation != (head["generation"] if head else None)
            previous = (self.catalog._db.execute("""SELECT target FROM configuration_delivery_intents
                WHERE deployment_id=? AND generation=? AND hw_id=?""",
                (head["deployment_id"], head["generation"], str(target.hw_id))).fetchone() if head else None)
            renew = bool(head and head["generation"] == expected_generation and previous is not None
                         and previous["target"] != canonical_bytes(target.model_dump()).decode())
            assignment = self.deployments.select_configuration_in_transaction(
                project_id, resource_revision, expected_generation=expected_generation, actor=actor,
                advance_generation=renew, mission_source_digest=mission_source_digest,
                effective_configuration_digest=effective_digest)
            retained = self._read(assignment, target)
            if retained is not None:
                return retained
            if stale_basis:
                # Only a retained exact-target receipt proves an uncertain prior save.
                raise RevisionConflict("Assignment changed. Reload before preparing another receiver.")
            projection = self._projection(assignment, target, effective_configuration=effective_configuration,
                                          mission_assets=snapshot.manifest if snapshot else None)
            stored = self.service.assets.put(canonical_bytes(projection.model_dump()), max_bytes=MAX_PAYLOAD_BYTES)
            intent_id = str(uuid4())
            self.catalog._db.execute("""INSERT INTO configuration_delivery_intents
                (intent_id,deployment_id,generation,project_id,resource_revision,resource_digest,hw_id,
                 target,projection_asset_digest,projection_digest,created_at,delivery_epoch)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL)""",
                (intent_id, assignment["deployment_id"], assignment["generation"], project_id,
                 resource_revision, assignment["resource_digest"], str(target.hw_id),
                 canonical_bytes(target.model_dump()).decode(), stored.sha256, projection.digest, _now()))
            return self._read(assignment, target)

    def current(self, target: ReceiverTarget):
        target = ReceiverTarget.model_validate(target.model_dump())
        with self.catalog._transaction(write=False):
            assignment = self.deployments.current_configuration_in_transaction()
            return self._current_in_transaction(assignment, target)

    def _current_in_transaction(self, assignment, target, *, obsolete_target_is_missing=False):
        if not self.catalog._db.in_transaction:
            raise RuntimeError("Receiver intent requires the catalog transaction")
        if assignment is None:
            return None
        self._workspace(target, assignment["project_id"])
        # Renewing one receiver does not revoke another receiver's reviewed
        # grant for the identical plan. A different plan never inherits it.
        row = self.catalog._db.execute("""SELECT i.target,i.generation,i.project_id,i.resource_revision,i.resource_digest,
            a.mission_source_digest,a.effective_configuration_digest FROM configuration_delivery_intents i
            JOIN configuration_assignments a USING(deployment_id,generation)
            WHERE i.deployment_id=? AND i.hw_id=? ORDER BY i.generation DESC LIMIT 1""",
            (assignment["deployment_id"], str(target.hw_id))).fetchone()
        if row is None or any(row[key] != assignment.get(key)
                              for key in ("project_id", "resource_revision", "resource_digest",
                                          "mission_source_digest", "effective_configuration_digest")):
            return None
        changed_pin = self.catalog._db.execute("""SELECT 1 FROM configuration_assignments
            WHERE deployment_id=? AND generation>? AND
                (project_id<>? OR resource_revision<>? OR mission_source_digest IS NOT ?
                 OR effective_configuration_digest IS NOT ?) LIMIT 1""",
            (assignment["deployment_id"], row["generation"],
             assignment["project_id"], assignment["resource_revision"], assignment.get("mission_source_digest"),
             assignment.get("effective_configuration_digest"))).fetchone()
        if changed_pin:
            # Returning to older plan bytes still needs a new receiver grant.
            return None
        if obsolete_target_is_missing and row["target"] != canonical_bytes(target.model_dump()).decode():
            return None
        return self._read({**assignment, "generation": row["generation"]}, target)
