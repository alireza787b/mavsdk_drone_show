"""User-authored planning metadata carried as JSON in a portable project."""
from __future__ import annotations

import re
import unicodedata

from .contracts import canonical_bytes


# Match the existing Additional Mission Fields editor's field-name grammar.
_FIELD_NAME = re.compile(r"[a-z][a-z0-9_]*\Z")
_BROWSER_MAX_INTEGER = 2**53 - 1
_JS_RESERVED = frozenset({"__proto__", "constructor", "prototype"})
_CREDENTIAL_PARTS = frozenset({"password", "passwd", "passphrase", "psk", "secret", "secrets",
                               "token", "tokens", "credential", "credentials", "authorization", "apikey", "privatekey"})
_RESERVED_FIELDS = frozenset({
    "extensions", "schema_version", "domain", "revision", "digest", "assets", "references",
    "project_id", "resource_id", "actor", "created_at",
})


def _check_object_key(key: str) -> None:
    if key.casefold() in _JS_RESERVED or any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in key):
        raise ValueError("Reserved or invalid metadata key")
    # Check common credential labels recursively, including environment-style
    # and camelCase spellings. Portability still requires deliberate selection.
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", key)
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", words).casefold()
    parts = re.findall(r"[a-z0-9]+", words)
    if _CREDENTIAL_PARTS.intersection(parts) or any(
        left in {"private", "api"} and right == "key" for left, right in zip(parts, parts[1:])
    ):
        raise ValueError("Credential fields belong to installation storage")


def _copy_value(value):
    # canonical_bytes has already checked JSON types, finiteness, nesting and size.
    if isinstance(value, dict):
        result = {}
        for key, nested in value.items():
            _check_object_key(key)
            result[key] = _copy_value(nested)
        return result
    if isinstance(value, list):
        return [_copy_value(item) for item in value]
    if type(value) is int or (isinstance(value, float) and value.is_integer()):
        if abs(value) > _BROWSER_MAX_INTEGER:
            raise ValueError("Use text to keep an exact large integer in project metadata")
        # JSON.stringify uses a single representation for integral JSON numbers.
        return int(value)
    return value


def validate_fields(fields: dict, reserved_names: set[str]) -> dict:
    if not isinstance(fields, dict):
        raise ValueError("Additional mission fields must form a JSON object")
    canonical_bytes(fields)
    if any(not _FIELD_NAME.fullmatch(key) or key in reserved_names or key in _RESERVED_FIELDS
           for key in fields):
        raise ValueError("Invalid or reserved additional mission field name")
    return _copy_value(fields)
