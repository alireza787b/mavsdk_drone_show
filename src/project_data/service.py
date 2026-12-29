"""Typed project persistence, deliberately separate from operational adoption.

This service verifies complete assets before committing references and validates
domain schemas before reads/writes. It never invokes Git, networking or native
flight operations. A saved revision is not an applied revision.
"""
from __future__ import annotations

import hmac
from functools import partial

from .assets import AssetStore
from .bundle_capacity import check_bundle_capacity
from .parameter_profile import PARAMETER_PROFILE_DOMAIN, profile_resource_id
from .settings_preset import SETTINGS_PRESET_DOMAIN, preset_resource_id
from .catalog import ProjectCatalog
from .contracts import RevisionConflict, canonical_bytes, content_digest, resource_identifier
from .custom_show_csv import CustomShowError
from .custom_show_schema import CUSTOM_SHOW_DOMAIN, custom_show_asset_sizes, verify_custom_show_artifacts
from .resources import (PIXEAGLE_PREFERENCES_DOMAIN, RESOURCE_DOMAINS, configuration_envelope, validate_configuration,
                        validate_resource)
from .show_artifacts import open_verified_asset, verify_show_artifacts
from .show_package_schema import SHOW_DOMAIN, ShowPackageError, show_asset_sizes
from .swarm_trajectory_resources import check_trajectory_save
from .swarm_trajectory_schema import (
    SWARM_TRAJECTORY_DOMAIN,
    SwarmTrajectoryError,
    trajectory_asset_sizes,
    verify_swarm_trajectory_artifacts,
)


_RESOURCE_ARTIFACTS = {
    SHOW_DOMAIN: (show_asset_sizes, verify_show_artifacts, ShowPackageError),
    CUSTOM_SHOW_DOMAIN: (custom_show_asset_sizes, verify_custom_show_artifacts, CustomShowError),
    SWARM_TRAJECTORY_DOMAIN: (trajectory_asset_sizes, verify_swarm_trajectory_artifacts, SwarmTrajectoryError),
}
_BUNDLE_CAPACITY_DOMAINS = {SETTINGS_PRESET_DOMAIN, PARAMETER_PROFILE_DOMAIN, PIXEAGLE_PREFERENCES_DOMAIN}
_SAVE_CHECKS = dict.fromkeys(_BUNDLE_CAPACITY_DOMAINS, check_bundle_capacity)
_SAVE_CHECKS[SWARM_TRAJECTORY_DOMAIN] = check_trajectory_save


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

    @staticmethod
    def validate_resource_assets(domain: str, data: dict | list, assets: tuple | list, *,
                                 resource_id: str = "default", sizes: dict | None = None) -> None:
        if domain == PARAMETER_PROFILE_DOMAIN and (resource_id != profile_resource_id(data["profile_id"]) or assets):
            raise ValueError("A parameter profile requires its named identity and no assets")
        if domain == SETTINGS_PRESET_DOMAIN and (resource_id != preset_resource_id(data["scope"]) or assets):
            raise ValueError("The project settings preset requires its scoped identity and no assets")
        if domain == PIXEAGLE_PREFERENCES_DOMAIN and (resource_id != "default" or assets):
            raise ValueError("PixEagle preferences require the default identity and no assets")
        schema = _RESOURCE_ARTIFACTS.get(domain)
        if schema is None:
            return
        asset_sizes, _, error = schema
        expected = asset_sizes(data)
        if domain == SWARM_TRAJECTORY_DOMAIN:
            resource_identifier(resource_id)
        elif resource_id != "default":
            raise error("This project resource requires the default identity")
        if len(assets) != len(expected) or set(assets) != set(expected):
            raise error("A project resource must pin exactly its saved artifacts")
        if sizes is not None and any(sizes.get(checksum) != size for checksum, size in expected.items()):
            raise error("Saved asset sizes differ from the object inventory")

    def _verify_resource_assets(self, domain, data, asset_digests):
        # No GC is enabled; future GC must share the pin/reservation owner.
        schema = _RESOURCE_ARTIFACTS.get(domain)
        if schema is not None:
            _, verify_artifacts, _ = schema
            verify_artifacts(data, lambda asset: open_verified_asset(self.assets, asset))
        else:
            for asset in asset_digests:
                self.assets.verify(asset)

    def save_resource(self, project_id: str, domain: str, payload: dict | list, *,
                      schema_version: int = 1, expected_revision: int | None,
                      actor: str, asset_digests: tuple[str, ...] = (),
                      resource_id: str = "default", references: tuple | list = (),
                      expected_workspace_generation: int | None = None) -> dict:
        normalized = self.validate_resource_payload(domain, payload, schema_version)
        self.validate_resource_references(domain, references)
        self.validate_resource_assets(domain, normalized, asset_digests, resource_id=resource_id)
        requires_selection = domain in _RESOURCE_ARTIFACTS or domain in _BUNDLE_CAPACITY_DOMAINS
        if requires_selection and (type(expected_workspace_generation) is not int or expected_workspace_generation <= 0):
            raise RevisionConflict("Review the current station project before saving")
        self._verify_resource_assets(domain, normalized, asset_digests)
        check_saved = _SAVE_CHECKS.get(domain)
        return self.catalog.save_revision(
            project_id, domain, {"schema_version": schema_version, "data": normalized},
            expected_revision=expected_revision, actor=actor, asset_digests=asset_digests,
            resource_id=resource_id, references=references, expected_workspace_generation=expected_workspace_generation,
            check_saved_revision=partial(check_saved, self, expected_revision) if check_saved else None,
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

    def validate_record(self, record: dict, *, verify_assets: bool = True) -> dict:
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
        sizes = {asset: self.assets.verify(asset).size_bytes for asset in record["assets"]} if verify_assets else None
        self.validate_resource_assets(domain, normalized, record["assets"], resource_id=record["resource_id"], sizes=sizes)
        return record

    def snapshot(self, project_id: str, *, verify_assets: bool = True) -> dict:
        """Consistent project-scoped heads, not installation authority or jobs."""
        snapshot = self.catalog.graph_snapshot(project_id)
        for record in snapshot["resources"]:
            self.validate_record(record, verify_assets=verify_assets)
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
            self.validate_resource_assets(resource["domain"], normalized, resource["assets"])
            self._verify_resource_assets(resource["domain"], normalized, resource["assets"])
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
            self.validate_resource_assets(resource["domain"], normalized, resource["assets"], resource_id=resource["resource_id"])
            self._verify_resource_assets(resource["domain"], normalized, resource["assets"])
            prepared.append({
                **resource, "payload": {"schema_version": envelope["schema_version"], "data": normalized},
            })
        return self.catalog.import_graph(
            name, prepared, heads, actor=actor, project_id=new_project_id,
            source_project_id=source_project_id, source_snapshot_digest=source_snapshot_digest,
        )
