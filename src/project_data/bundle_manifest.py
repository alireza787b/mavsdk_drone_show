"""Strict portable revision-graph manifests, separate from ZIP/filesystem I/O."""
from __future__ import annotations

import hmac

from .contracts import (canonical_bytes, content_digest, digest, identifier, label,
                        normalize_references, revision_reference)
from .revision_graph import graph_order


class BundleError(ValueError):
    """Malformed, unsupported or inconsistent portable project data."""


class BundleSizeLimit(BundleError):
    """The bundle does not fit a caller's transfer limit."""


def _exact(value, keys):
    if not isinstance(value, dict) or set(value) != keys:
        raise BundleError("Unsupported bundle manifest fields")


def _identity(value):
    pointer = revision_reference(value)
    return pointer["domain"], pointer["resource_id"], pointer["revision"]


def _pointer(identity):
    return dict(zip(("domain", "resource_id", "revision"), identity))


def _v1_graph(resources):
    """Only the historical per-domain singleton format has a v1 adapter."""
    converted, heads, domains = [], [], set()
    for resource in resources:
        _exact(resource, {"domain", "payload", "assets", "source_revision", "source_digest"})
        domain = identifier(resource["domain"], domain=True)
        if domain in domains:
            raise BundleError("Duplicate v1 singleton resource domain")
        domains.add(domain)
        pointer = {"domain": domain, "resource_id": "default", "revision": resource["source_revision"]}
        _identity(pointer)
        converted.append({**pointer, "payload": resource["payload"], "assets": resource["assets"],
                          "digest": resource["source_digest"], "references": []})
        heads.append(pointer)
    return converted, heads


def validate_manifest(service, manifest, *, max_resources, max_objects, max_asset_bytes,
                      max_total_asset_bytes):
    if not isinstance(manifest, dict):
        raise BundleError("Unsupported bundle manifest fields")
    version = manifest.get("format_version")
    if manifest.get("format") != "mds-project" or type(version) is not int or version not in (1, 2):
        raise BundleError("Unsupported bundle format or version")
    keys = {"format", "format_version", "project", "resources", "assets"}
    _exact(manifest, keys | ({"heads"} if version == 2 else set()))
    project = manifest["project"]
    _exact(project, {"project_id", "name"})
    identifier(project["project_id"])
    if label(project["name"]) != project["name"]:
        raise BundleError("Bundle project name is not canonical")
    resources, objects = manifest["resources"], manifest["assets"]
    if not isinstance(resources, list) or not resources or len(resources) > max_resources:
        raise BundleError("Bundle resource count exceeds its limit")
    if not isinstance(objects, list) or len(objects) > max_objects:
        raise BundleError("Bundle object count exceeds its limit")
    if version == 1:
        resources, heads = _v1_graph(resources)
    else:
        heads = manifest["heads"]
        if not isinstance(heads, list) or not heads or len(heads) > max_resources:
            raise BundleError("Invalid bundle head pointers")
    referenced_assets, prepared = set(), []
    for resource in resources:
        _exact(resource, {"domain", "resource_id", "revision", "digest", "payload", "assets", "references"})
        identity = _identity({key: resource[key] for key in ("domain", "resource_id", "revision")})
        payload = resource["payload"]
        _exact(payload, {"schema_version", "data"})
        assets = resource["assets"]
        references = resource["references"]
        if not isinstance(assets, list) or len(assets) > max_objects:
            raise BundleError("Invalid bundle asset references")
        if not isinstance(references, list) or len(references) > max_resources:
            raise BundleError("Invalid bundle resource references")
        assets = sorted(digest(value) for value in assets)
        references = normalize_references(references)
        if len(set(assets)) != len(assets):
            raise BundleError("Duplicate bundle reference")
        expected = content_digest(payload, tuple(assets), references)
        if not hmac.compare_digest(expected, digest(resource["digest"])):
            raise BundleError("Resource digest does not match bundle content")
        try:
            service.validate_resource_references(identity[0], references)
            normalized = service.validate_resource_payload(identity[0], payload["data"], payload["schema_version"])
        except (ValueError, TypeError, RecursionError, OverflowError):
            raise BundleError("Unsupported or invalid typed bundle resource") from None
        if canonical_bytes(normalized) != canonical_bytes(payload["data"]):
            raise BundleError("Bundle resource is not in canonical typed form")
        referenced_assets.update(assets)
        prepared.append({**_pointer(identity), "payload": payload, "assets": assets, "references": references})
    heads, _ = graph_order(prepared, heads)
    sizes, total = {}, 0
    for item in objects:
        _exact(item, {"sha256", "size_bytes"})
        checksum, size = digest(item["sha256"]), item["size_bytes"]
        if checksum in sizes:
            raise BundleError("Duplicate bundle object identity")
        if type(size) is not int or not 0 <= size <= max_asset_bytes:
            raise BundleError("Bundle object exceeds its size limit")
        total += size
        if total > max_total_asset_bytes:
            raise BundleSizeLimit("Bundle aggregate object size exceeds its limit")
        sizes[checksum] = size
    if set(sizes) != referenced_assets:
        raise BundleError("Bundle objects must exactly match reachable revision references")
    for resource in prepared:
        try:
            service.validate_resource_assets(resource["domain"], resource["payload"]["data"], resource["assets"],
                                             resource_id=resource["resource_id"], sizes=sizes)
        except ValueError as exc:
            raise BundleError("Invalid typed bundle asset inventory") from exc
    return prepared, heads, sizes
