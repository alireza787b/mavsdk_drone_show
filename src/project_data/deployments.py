"""Station-local assignment of a saved fleet plan and optional effective inputs."""
from __future__ import annotations

from uuid import uuid4

from .catalog import _now
from .contracts import RevisionConflict, digest, label, revision_number
from .service import ProjectService


class DeploymentStore:
    """Use the project catalog's transaction and the service's checked revision reader."""

    def __init__(self, service: ProjectService):
        self._service = service
        self._catalog = service.catalog

    def _head(self):
        row = self._catalog._db.execute("""SELECT a.* FROM deployment_context d
            LEFT JOIN configuration_assignment_head h USING(deployment_id)
            LEFT JOIN configuration_assignments a USING(deployment_id, generation)
            WHERE d.singleton=1""").fetchone()
        if row is not None and row["generation"] is None:
            raise ValueError("Deployment assignment head is missing")
        return row

    def _assignment(self, deployment_id, generation, project_id, revision,
                    mission_source_digest, effective_configuration_digest):
        record = self._service.get_revision(project_id, "fleet-plan", revision)
        if record is None:
            raise LookupError("Configuration revision not found")
        assignment = {"deployment_id": deployment_id, "generation": generation, "project_id": project_id,
                      "resource_revision": revision, "resource_digest": record["digest"],
                      "configuration": record, "scope": "desired_assignment_only"}
        if mission_source_digest is not None:
            assignment["mission_source_digest"] = digest(mission_source_digest)
        if effective_configuration_digest is not None:
            assignment["effective_configuration_digest"] = digest(effective_configuration_digest)
        return assignment

    def current_configuration(self) -> dict | None:
        with self._catalog._transaction(write=False):
            return self.current_configuration_in_transaction()

    def current_configuration_in_transaction(self) -> dict | None:
        """Read the pin in the same station snapshot as its receiver authorization."""
        with self._catalog._access():
            if not self._catalog._db.in_transaction:
                raise RuntimeError("Configuration assignment requires the catalog transaction")
            row = self._head()
            if row is None:
                return None
            return self._assignment(row["deployment_id"], row["generation"], row["project_id"],
                                    row["resource_revision"], row["mission_source_digest"],
                                    row["effective_configuration_digest"])

    def history(self, limit: int = 100) -> list[dict]:
        """Read the newest audited assignments first."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("History limit must be between 1 and 1000")
        with self._catalog._transaction(write=False):
            rows = self._catalog._db.execute(
                "SELECT * FROM configuration_assignments ORDER BY generation DESC LIMIT ?", (limit,))
            result = []
            for row in rows:
                assignment = self._assignment(row["deployment_id"], row["generation"],
                                              row["project_id"], row["resource_revision"], row["mission_source_digest"],
                                              row["effective_configuration_digest"])
                result.append({**assignment, "actor": row["actor"], "created_at": row["created_at"]})
            return result

    def select_configuration(self, project_id: str, resource_revision: int, *,
                             expected_generation: int | None, actor: str, advance_generation: bool = False,
                             mission_source_digest: str | None = None,
                             effective_configuration_digest: str | None = None) -> dict:
        with self._catalog._transaction():
            return self.select_configuration_in_transaction(
                project_id, resource_revision, expected_generation=expected_generation, actor=actor,
                advance_generation=advance_generation, mission_source_digest=mission_source_digest,
                effective_configuration_digest=effective_configuration_digest)

    def select_configuration_in_transaction(self, project_id: str, resource_revision: int, *,
                                            expected_generation: int | None, actor: str,
                                            advance_generation: bool = False,
                                            mission_source_digest: str | None = None,
                                            effective_configuration_digest: str | None = None) -> dict:
        """A changed receiver binding may need a fresh generation for the same plan."""
        if type(advance_generation) is not bool:
            raise ValueError("Generation renewal must be a Boolean")
        actor = label(actor, maximum=128)
        if mission_source_digest is not None:
            mission_source_digest = digest(mission_source_digest)
        if effective_configuration_digest is not None:
            effective_configuration_digest = digest(effective_configuration_digest)
        revision_number(resource_revision)
        if expected_generation is not None:
            revision_number(expected_generation)
        db = self._catalog._db
        with self._catalog._access():
            if not db.in_transaction:
                raise RuntimeError("Configuration assignment requires the catalog transaction")
            head = self._head()
            previous = head["generation"] if head is not None else None
            same_pin = (head is not None and head["project_id"] == project_id
                        and head["resource_revision"] == resource_revision
                        and head["mission_source_digest"] == mission_source_digest
                        and head["effective_configuration_digest"] == effective_configuration_digest)
            current_basis = expected_generation == previous
            if not current_basis:
                # A lost response can repeat the immediately preceding CAS.
                # An intervening generation invalidates even a byte-identical plan.
                if not (same_pin and head["actor"] == actor and (expected_generation or 0) + 1 == previous):
                    raise RevisionConflict("Reviewed configuration assignment changed; review again")
            if same_pin and (not advance_generation or not current_basis):
                return self._assignment(head["deployment_id"], previous, project_id, resource_revision,
                                        mission_source_digest, effective_configuration_digest)
            deployment_id = head["deployment_id"] if head is not None else str(uuid4())
            generation = revision_number((previous or 0) + 1)
            assignment = self._assignment(deployment_id, generation, project_id, resource_revision,
                                          mission_source_digest, effective_configuration_digest)
            created = _now()
            if head is None:
                db.execute("INSERT INTO deployment_context VALUES (1, ?, ?)", (deployment_id, created))
            db.execute("""INSERT INTO configuration_assignments
                (deployment_id,generation,project_id,domain,resource_id,resource_revision,actor,created_at,
                 mission_source_digest,effective_configuration_digest)
                VALUES (?, ?, ?, 'fleet-plan', 'default', ?, ?, ?, ?, ?)""",
                       (deployment_id, generation, project_id, resource_revision, actor, created,
                        mission_source_digest, effective_configuration_digest))
            db.execute("""INSERT INTO configuration_assignment_head VALUES (1, ?, ?)
                ON CONFLICT(singleton) DO UPDATE SET generation=excluded.generation""", (deployment_id, generation))
            db.execute("""INSERT INTO audit_events VALUES
                (NULL, ?, 'fleet-plan', 'default', ?, 'assign_configuration', ?, ?)""",
                       (project_id, resource_revision, actor, created))
            db.execute("""INSERT INTO notification_outbox VALUES (NULL, ?, 'fleet-plan', 'default', ?, ?, ?, NULL)""",
                       (project_id, resource_revision, assignment["resource_digest"], created))
            return assignment
