"""Typed project persistence, deliberately separate from operational adoption.

This service verifies complete assets before committing references and validates
domain schemas before reads/writes. It never invokes Git, networking or native
flight operations. A saved revision is not an applied revision.
"""
from __future__ import annotations

import hmac

from .assets import AssetStore
from .catalog import ProjectCatalog
from .contracts import canonical_bytes, content_digest
from .resources import (RESOURCE_DOMAINS, configuration_envelope, validate_configuration,
                        validate_resource)


class ProjectService:
    def __init__(self, catalog: ProjectCatalog, assets: AssetStore):
        self.catalog = catalog
        self.assets = assets

    @staticmethod
    def validate_resource_payload(domain: str, data: dict | list, version: int) -> dict | list:
        if domain == "fleet-plan":
            if not isinstance(data, dict) or set(data) != {"fleet", "swarm", "origin"}:
                raise ValueError("A fleet plan requires fleet, swarm and explicit origin")
            return validate_configuration(data["fleet"], data["swarm"], data["origin"], schema_version=version)
        return validate_resource(domain, data, schema_version=version)

    @staticmethod
    def validate_resource_references(domain: str, references: tuple | list) -> None:
        """Current typed domains define no pinned resource-reference semantics."""
        if not isinstance(references, (tuple, list)) or references:
            raise ValueError("This typed resource domain does not support resource references")

    def save_resource(self, project_id: str, domain: str, payload: dict | list, *,
                      schema_version: int = 1, expected_revision: int | None,
                      actor: str, asset_digests: tuple[str, ...] = (),
                      resource_id: str = "default", references: tuple | list = (),
                      expected_workspace_generation: int | None = None) -> dict:
        normalized = self.validate_resource_payload(domain, payload, schema_version)
        self.validate_resource_references(domain, references)
        # Existing immutable objects are verified before the database can name
        # them. No GC is enabled; later GC must share the pin/reservation owner.
        for asset in asset_digests:
            self.assets.verify(asset)
        return self.catalog.save_revision(
            project_id, domain, {"schema_version": schema_version, "data": normalized},
            expected_revision=expected_revision, actor=actor, asset_digests=asset_digests,
            resource_id=resource_id, references=references, expected_workspace_generation=expected_workspace_generation,
        )

    def save_configuration(self, project_id: str, fleet: list, swarm: list,
                           origin: dict | None, *, expected_revision: int | None,
                           actor: str, resource_id: str = "default", schema_version: int | None = None,
                           expected_workspace_generation: int | None = None) -> dict:
        """One coherent fleet/follow/origin snapshot, not three partial commits."""
        reviewed = None
        if expected_revision is not None:
            reviewed = self.get_revision(project_id, "fleet-plan", expected_revision, resource_id=resource_id)
        envelope = configuration_envelope(
            {"fleet": fleet, "swarm": swarm, "origin": origin}, requested_version=schema_version,
            reviewed=reviewed["payload"] if reviewed else None,
        )
        return self.save_resource(
            project_id, "fleet-plan", envelope["data"], schema_version=envelope["schema_version"],
            expected_revision=expected_revision, actor=actor, resource_id=resource_id,
            asset_digests=tuple(reviewed["assets"]) if reviewed else (),
            references=reviewed["references"] if reviewed else (),
            expected_workspace_generation=expected_workspace_generation,
        )

    def get_resource(self, project_id: str, domain: str, *, resource_id: str = "default") -> dict | None:
        if not isinstance(domain, str) or domain not in RESOURCE_DOMAINS | {"fleet-plan"}:
            raise ValueError("Unsupported project resource domain")
        record = self.catalog.get_current(project_id, domain, resource_id=resource_id)
        if record is None:
            return None
        return self.validate_record(record)

    def get_revision(self, project_id: str, domain: str, revision: int, *,
                     resource_id: str = "default") -> dict | None:
        """Read one immutable named revision without following its current head."""
        if not isinstance(domain, str) or domain not in RESOURCE_DOMAINS | {"fleet-plan"}:
            raise ValueError("Unsupported project resource domain")
        record = self.catalog.get_revision(project_id, domain, revision, resource_id=resource_id)
        return self.validate_record(record) if record is not None else None

    def validate_record(self, record: dict) -> dict:
        """Verify a pinned immutable row without resolving a newer current head."""
        domain = record["domain"]
        references = record["references"]
        self.validate_resource_references(domain, references)
        envelope = record["payload"]
        if not isinstance(envelope, dict) or set(envelope) != {"schema_version", "data"}:
            raise ValueError("Invalid project resource envelope")
        expected = content_digest(envelope, tuple(record["assets"]), references)
        if not hmac.compare_digest(expected, record["digest"]):
            raise ValueError("Stored project revision digest does not match its content")
        normalized = self.validate_resource_payload(domain, envelope["data"], envelope["schema_version"])
        if canonical_bytes(normalized) != canonical_bytes(envelope["data"]):
            raise ValueError("Stored resource is not in canonical typed form")
        for asset in record["assets"]:
            self.assets.verify(asset)
        return record

    def snapshot(self, project_id: str) -> dict:
        """Consistent project-scoped heads, not installation authority or jobs."""
        snapshot = self.catalog.graph_snapshot(project_id)
        for record in snapshot["resources"]:
            self.validate_record(record)
        return snapshot

    def import_snapshot(self, name: str, resources: list[dict], *, actor: str,
                        source_project_id: str | None = None,
                        source_snapshot_digest: str | None = None,
                        new_project_id: str | None = None) -> dict:
        """Create a complete NEW project only; never select or apply it."""
        prepared = []
        for resource in resources:
            if not isinstance(resource, dict) or set(resource) != {"domain", "payload", "assets"}:
                raise ValueError("Invalid imported resource record")
            envelope = resource["payload"]
            if not isinstance(envelope, dict) or set(envelope) != {"schema_version", "data"}:
                raise ValueError("Invalid imported resource envelope")
            normalized = self.validate_resource_payload(resource["domain"], envelope["data"], envelope["schema_version"])
            for asset in resource["assets"]:
                self.assets.verify(asset)
            prepared.append({
                "domain": resource["domain"],
                "payload": {"schema_version": envelope["schema_version"], "data": normalized},
                "assets": resource["assets"],
            })
        return self.catalog.import_project(
            name, prepared, actor=actor, source_project_id=source_project_id,
            source_snapshot_digest=source_snapshot_digest, project_id=new_project_id,
        )

    def import_graph_snapshot(self, name: str, resources: list[dict], heads: list[dict], *, actor: str,
                              source_project_id: str | None = None,
                              source_snapshot_digest: str | None = None,
                              new_project_id: str | None = None) -> dict:
        """Import a complete typed revision graph into a new, unassigned project."""
        if not isinstance(resources, list):
            raise ValueError("Imported graph resources must be a list")
        prepared = []
        for resource in resources:
            if not isinstance(resource, dict) or set(resource) != {
                "domain", "resource_id", "revision", "payload", "assets", "references",
            }:
                raise ValueError("Invalid imported graph resource record")
            envelope = resource["payload"]
            if not isinstance(envelope, dict) or set(envelope) != {"schema_version", "data"}:
                raise ValueError("Invalid imported resource envelope")
            self.validate_resource_references(resource["domain"], resource["references"])
            normalized = self.validate_resource_payload(resource["domain"], envelope["data"], envelope["schema_version"])
            for asset in resource["assets"]:
                self.assets.verify(asset)
            prepared.append({
                **resource, "payload": {"schema_version": envelope["schema_version"], "data": normalized},
            })
        return self.catalog.import_graph(
            name, prepared, heads, actor=actor, project_id=new_project_id,
            source_project_id=source_project_id, source_snapshot_digest=source_snapshot_digest,
        )
