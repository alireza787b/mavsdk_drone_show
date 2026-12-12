"""Receiver-specific immutable projection in the existing assignment journal.

This owner performs local storage work only. Its caller holds enrollment stable
and authorizes the reviewer/fetcher. An intent is not a native application receipt.
"""
from __future__ import annotations

import json
from uuid import NAMESPACE_URL, uuid4, uuid5

from pydantic import BaseModel, ConfigDict, Field

from src.network_address import host_address
from .catalog import _now
from .contracts import MAX_PAYLOAD_BYTES, MAX_REVISION, RevisionConflict, canonical_bytes
from .deployments import DeploymentStore
from .node_cache import FleetPlanProjection, build_projection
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
        expected = self._projection(assignment, target)
        if value != expected or row["projection_digest"] != value.digest:
            raise ValueError("Receiver projection differs from its reviewed assignment")
        return {"intent_id": row["intent_id"], "projection": value.model_dump()}

    @staticmethod
    def _projection(assignment, target):
        record = assignment["configuration"]
        return build_projection(
            deployment_id=assignment["deployment_id"], project_id=assignment["project_id"],
            device_uuid=target.node_uuid, hw_id=target.hw_id, runtime_mode=target.runtime_mode,
            # Stable per enrollment; subsequent data revisions use the same local pairing.
            incarnation=str(uuid5(NAMESPACE_URL, "mds-enrollment:" + target.candidate_id)),
            revision=assignment["generation"], payload=record["payload"]["data"],
            schema_version=record["payload"]["schema_version"], source_catalog_digest=record["digest"])

    def prepare(self, *, target: ReceiverTarget, project_id: str, resource_revision: int,
                expected_generation: int | None, actor: str):
        # Revalidate nested caller models at the administrative boundary.
        target = ReceiverTarget.model_validate(target.model_dump())
        with self.catalog._transaction():
            self._workspace(target, project_id)
            record = self.service.get_resource(project_id, "fleet-plan")
            if record is None or record["revision"] != resource_revision:
                raise RevisionConflict("Saved fleet changed. Reload and review its current revision.")
            own = next((row for row in record["payload"]["data"]["fleet"] if row["hw_id"] == target.hw_id), None)
            if own is None or host_address(own["ip"]) != host_address(target.endpoint):
                raise RevisionConflict("Save the current aircraft definition before delivering its configuration.")
            head = self.deployments.current_configuration_in_transaction()
            stale_basis = expected_generation != (head["generation"] if head else None)
            previous = (self.catalog._db.execute("""SELECT target FROM configuration_delivery_intents
                WHERE deployment_id=? AND generation=? AND hw_id=?""",
                (head["deployment_id"], head["generation"], str(target.hw_id))).fetchone() if head else None)
            renew = bool(head and head["generation"] == expected_generation and previous is not None
                         and previous["target"] != canonical_bytes(target.model_dump()).decode())
            assignment = self.deployments.select_configuration_in_transaction(
                project_id, resource_revision, expected_generation=expected_generation, actor=actor,
                advance_generation=renew)
            retained = self._read(assignment, target)
            if retained is not None:
                return retained
            if stale_basis:
                # Only a retained exact-target receipt proves an uncertain prior save.
                raise RevisionConflict("Assignment changed. Reload before preparing another receiver.")
            projection = self._projection(assignment, target)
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
            if assignment is None:
                return None
            self._workspace(target, assignment["project_id"])
            # Renewing one receiver does not revoke another receiver's reviewed
            # grant for the identical plan. A different plan never inherits it.
            row = self.catalog._db.execute("""SELECT generation,project_id,resource_revision,resource_digest
                FROM configuration_delivery_intents WHERE deployment_id=? AND hw_id=?
                ORDER BY generation DESC LIMIT 1""",
                (assignment["deployment_id"], str(target.hw_id))).fetchone()
            if row is None or any(row[key] != assignment[key]
                                  for key in ("project_id", "resource_revision", "resource_digest")):
                return None
            changed_pin = self.catalog._db.execute("""SELECT 1 FROM configuration_assignments
                WHERE deployment_id=? AND generation>? AND
                    (project_id<>? OR resource_revision<>?) LIMIT 1""",
                (assignment["deployment_id"], row["generation"],
                 assignment["project_id"], assignment["resource_revision"])).fetchone()
            if changed_pin:
                # Returning to older plan bytes still needs a new receiver grant.
                return None
            return self._read({**assignment, "generation": row["generation"]}, target)
