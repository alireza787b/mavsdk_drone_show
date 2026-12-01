"""Storage-level invariants shared by typed project resource services.

Domain-specific validation belongs above this layer. This module does not make
arbitrary stored JSON an approved configuration or executable mission.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any
from uuid import UUID

MAX_PAYLOAD_BYTES = 1024 * 1024
MAX_REVISION_REFERENCES = 10_000
MAX_REVISION = 2**63 - 1
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
_DOMAIN = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class PayloadTooLarge(ValueError):
    """The canonical JSON representation exceeds project storage capacity."""


class RevisionConflict(ValueError):
    """The reviewed base no longer matches the current resource revision."""


class SchemaVersionError(RuntimeError):
    """The store is not a supported project catalog schema."""


def identifier(value: str, *, domain: bool = False) -> str:
    pattern = _DOMAIN if domain else _IDENTIFIER
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError("Invalid domain" if domain else "Invalid project identifier")
    return value


def digest(value: str) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError("Expected a lowercase SHA-256 digest")
    return value


def resource_identifier(value: str) -> str:
    """Singleton compatibility identity or a stable, canonical named UUID."""
    if value == "default":
        return value
    if not isinstance(value, str):
        raise ValueError("Resource identity must be default or a canonical UUID")
    try:
        parsed = UUID(value)
    except ValueError as exc:
        raise ValueError("Resource identity must be default or a canonical UUID") from exc
    if str(parsed) != value:
        raise ValueError("Resource UUID must use canonical lowercase spelling")
    return value


def revision_reference(value: dict) -> dict:
    """References are project-local; callers cannot smuggle another project."""
    if not isinstance(value, dict) or set(value) != {"domain", "resource_id", "revision"}:
        raise ValueError("Revision reference requires domain, resource_id and revision")
    return {"domain": identifier(value["domain"], domain=True),
            "resource_id": resource_identifier(value["resource_id"]), "revision": revision_number(value["revision"])}


def revision_number(value: int) -> int:
    if type(value) is not int or not 1 <= value <= MAX_REVISION:
        raise ValueError("Revision must be a positive signed-64-bit integer")
    return value


def normalize_references(values) -> list[dict]:
    if not isinstance(values, (list, tuple)) or len(values) > MAX_REVISION_REFERENCES:
        raise ValueError("Revision references must be a bounded sequence")
    references = [revision_reference(value) for value in values]
    references.sort(key=lambda value: (value["domain"], value["resource_id"], value["revision"]))
    keys = {(value["domain"], value["resource_id"], value["revision"]) for value in references}
    if len(keys) != len(references):
        raise ValueError("Duplicate revision references are not permitted")
    return references


def label(value: str, *, maximum: int = 160) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > maximum
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ValueError("Expected nonempty display text without control characters")
    return value.strip()


def canonical_bytes(value: Any) -> bytes:
    """Strict JSON: no coerced object keys, NaN, cycles or excessive nesting."""
    def check(item: Any, depth: int) -> None:
        if depth > 64:
            raise ValueError("JSON nesting exceeds the supported depth")
        if isinstance(item, dict):
            for key, nested in item.items():
                if not isinstance(key, str):
                    raise ValueError("JSON object keys must be strings")
                check(nested, depth + 1)
        elif isinstance(item, list):
            for nested in item:
                check(nested, depth + 1)
        elif item is None or isinstance(item, (str, bool, int)):
            return
        elif isinstance(item, float) and math.isfinite(item):
            return
        else:
            raise ValueError("Unsupported JSON value")

    check(value, 0)
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ValueError("Invalid JSON payload") from exc
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise PayloadTooLarge("Project payload exceeds the storage limit")
    return encoded


def content_digest(payload: dict | list, assets: tuple[str, ...], references=()) -> str:
    document = {"payload": payload, "assets": list(assets)}
    normalized = normalize_references(references)
    if normalized:
        document["references"] = normalized
    return hashlib.sha256(canonical_bytes(document)).hexdigest()
