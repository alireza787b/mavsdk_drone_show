"""Allowlisted desired-data schemas; no runtime loading, deployment or flight I/O.

Fleet and swarm use canonical arrays, not legacy file wrappers. Importers must
explicitly unwrap legacy files and report unsupported fields before adoption.
These validators approve data shape/semantics, never aircraft readiness.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import PurePosixPath
import re
from types import MappingProxyType
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.smart_swarm_contract import SwarmMember, normalize_topology
from src.network_address import host_address as _address

from .contracts import canonical_bytes


_SERIAL_COMPONENT = re.compile(r"[A-Za-z0-9_.+-]+\Z")
_ISO_DATETIME = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}"
    r"(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?\Z"
)


def _positive_id(value: object, *, allow_zero: bool = False) -> int:
    # Legacy identities commonly use decimal strings; never truncate floats,
    # accept booleans as IDs, or let int() interpret signs/whitespace.
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        value = int(value)
    if type(value) is not int or value < (0 if allow_zero else 1):
        raise ValueError("Identity must be a positive decimal integer" if not allow_zero
                         else "Leader identity must be a nonnegative decimal integer")
    return value


def _text(value: str) -> str:
    if any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value):
        raise ValueError("Text must not contain control characters")
    return value


class _ResourceModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class FleetEntry(_ResourceModel):
    """Schema v1 fleet identity/transport data, not an arbitrary metadata bag."""
    hw_id: int = Field(gt=0)
    pos_id: int = Field(gt=0)
    ip: str = Field(min_length=1, max_length=254)
    mavlink_port: int = Field(ge=1, le=65535)
    serial_port: str = Field(default="", max_length=256)
    baudrate: int = Field(default=0, ge=0)
    callsign: str | None = Field(default=None, max_length=64)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    notes: str | None = Field(default=None, max_length=1024)
    gcs_ip: str | None = Field(default=None, min_length=1, max_length=254)

    @field_validator("hw_id", "pos_id", mode="before")
    @classmethod
    def identity(cls, value):
        return _positive_id(value)

    @field_validator("ip", "gcs_ip")
    @classmethod
    def address(cls, value):
        return _address(value) if value is not None else None

    @field_validator("callsign", mode="before")
    @classmethod
    def callsign_text(cls, value):
        return _text(value).strip() if isinstance(value, str) else value

    @field_validator("notes")
    @classmethod
    def notes_text(cls, value):
        return _text(value) if value is not None else None

    @field_validator("serial_port")
    @classmethod
    def serial_path(cls, value):
        if value == "":
            return value
        _text(value)
        components = value.split("/")
        if value.startswith("/"):
            components = components[1:]
        if (not components or any(part in {"", ".", ".."}
                                  or not _SERIAL_COMPONENT.fullmatch(part)
                                  for part in components)):
            raise ValueError("Serial port must be a normal device name or path")
        return str(PurePosixPath(value))


class FormationOrigin(_ResourceModel):
    """Formation reference in WGS84 degrees and absolute metres MSL."""
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    alt: float
    alt_source: Literal["manual", "drone", "drone_global_position_msl", "elevation_api", "sitl_default"]
    version: Literal[2] = 2
    timestamp: str | None = None
    reference_hw_id: int | None = Field(default=None, gt=0)
    reference_pos_id: int | None = Field(default=None, gt=0)
    reference_position_timestamp_ms: int | None = Field(default=None, ge=0)

    @field_validator("version", mode="before")
    @classmethod
    def format_version(cls, value):
        if type(value) is not int or value != 2:
            raise ValueError("Only origin format version 2 is supported")
        return value

    @field_validator("reference_hw_id", "reference_pos_id", mode="before")
    @classmethod
    def reference_identity(cls, value):
        return _positive_id(value) if value is not None else None

    @field_validator("timestamp")
    @classmethod
    def iso_timestamp(cls, value):
        if value is None:
            return None
        if not _ISO_DATETIME.fullmatch(value):
            raise ValueError("Origin timestamp must be an ISO datetime string")
        return datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()


def _fleet(payload: dict | list) -> list[dict]:
    if not isinstance(payload, list):
        raise ValueError("Fleet resource must be a canonical array, not a legacy wrapper")
    entries = [FleetEntry.model_validate(row).model_dump(exclude_none=True) for row in payload]
    for key in ("hw_id", "pos_id"):
        if len({entry[key] for entry in entries}) != len(entries):
            raise ValueError(f"Fleet {key} values must be unique")
    return sorted(entries, key=lambda entry: entry["hw_id"])


def _swarm(payload: dict | list) -> list[dict]:
    if not isinstance(payload, list):
        raise ValueError("Swarm resource must be a canonical array, not a legacy wrapper")
    validated = []
    for row in payload:
        if not isinstance(row, dict):
            raise ValueError("Swarm assignments must be objects")
        candidate = dict(row)
        if "hw_id" in candidate:
            candidate["hw_id"] = str(_positive_id(candidate["hw_id"]))
        candidate["follow"] = str(_positive_id(candidate.get("follow", 0), allow_zero=True))
        # Validate the COMPLETE object before normalization: normalize_topology
        # intentionally selects known keys and would otherwise drop unknowns.
        validated.append(SwarmMember.model_validate(candidate, strict=True).model_dump())
    return normalize_topology(validated)


def _origin(payload: dict | list) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Origin resource must be an object")
    return FormationOrigin.model_validate(payload).model_dump(exclude_none=True)


_VALIDATORS = MappingProxyType({("fleet", 1): _fleet, ("swarm", 1): _swarm, ("origin", 1): _origin})
RESOURCE_DOMAINS = frozenset(domain for domain, _version in _VALIDATORS)


def validate_resource(domain: str, payload: dict | list, *, schema_version: int = 1) -> dict | list:
    """Validate a supported domain/version and return detached canonical data."""
    if not isinstance(domain, str) or type(schema_version) is not int:
        raise ValueError("Unsupported project resource domain or schema version")
    validator = _VALIDATORS.get((domain, schema_version))
    if validator is None:
        raise ValueError("Unsupported project resource domain or schema version")
    canonical_bytes(payload)
    return validator(payload)


def validate_configuration(fleet: dict | list, swarm: dict | list,
                           origin: dict | None = None) -> dict:
    """Validate a desired configuration bundle without applying it anywhere."""
    normalized_fleet = validate_resource("fleet", fleet)
    normalized_swarm = validate_resource("swarm", swarm)
    fleet_ids = {str(entry["hw_id"]) for entry in normalized_fleet}
    for member in normalized_swarm:
        if member["hw_id"] not in fleet_ids or (member["follow"] != "0"
                                                and member["follow"] not in fleet_ids):
            raise ValueError("Swarm hardware identities and leaders must belong to the fleet")
    return {"fleet": normalized_fleet, "swarm": normalized_swarm,
            "origin": validate_resource("origin", origin) if origin is not None else None}
