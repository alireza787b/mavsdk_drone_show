"""Allowlisted desired-data schemas; no runtime loading, deployment or flight I/O.

Fleet and swarm use canonical arrays, not legacy file wrappers. Importers must
explicitly unwrap legacy files and report unsupported fields before adoption.
These validators approve data shape/semantics, never aircraft readiness.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
import re
from types import MappingProxyType
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

from src.smart_swarm_contract import SwarmMember, normalize_topology
from src.network_address import host_address as _address
from src.enrollment_endpoints import backup_address

from .contracts import canonical_bytes
from .custom_show_schema import CUSTOM_SHOW_DOMAIN, validate_custom_show_payload
from .extension_fields import validate_fields
from .parameter_profile import PARAMETER_PROFILE_DOMAIN, validate_parameter_profile
from .show_package_schema import SHOW_DOMAIN, validate_show_payload
from .settings_preset import SETTINGS_PRESET_DOMAIN, validate_settings_preset
from .swarm_trajectory_schema import SWARM_TRAJECTORY_DOMAIN, validate_swarm_trajectory_payload


_SERIAL_COMPONENT = re.compile(r"[A-Za-z0-9_.+-]+\Z")
_ISO_DATETIME = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}"
    r"(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?\Z"
)
PIXEAGLE_PREFERENCES_DOMAIN = "pixeagle"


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


class PixEaglePreference(_ResourceModel):
    """Portable intent for one aircraft. It carries no endpoint or authority."""

    hw_id: int = Field(gt=0)
    enabled: bool
    https_port: int | None = Field(default=None, ge=1, le=65535)


_PIXEAGLE_PREFERENCES = TypeAdapter(list[PixEaglePreference])


def _pixeagle_preferences(payload: dict | list) -> list[dict]:
    if not isinstance(payload, list) or len(payload) > 1024:
        raise ValueError("PixEagle preferences require an array of up to 1024 aircraft")
    entries = _PIXEAGLE_PREFERENCES.validate_python(payload, strict=True)
    if len({entry.hw_id for entry in entries}) != len(entries):
        raise ValueError("PixEagle preferences require unique hardware IDs")
    return [entry.model_dump(exclude_none=True) for entry in sorted(entries, key=lambda row: row.hw_id)]


class FleetEntry(_ResourceModel):
    """Schema v1 fleet identity/transport data, not an arbitrary metadata bag."""
    hw_id: int = Field(gt=0)
    pos_id: int = Field(gt=0)
    ip: str = Field(min_length=1, max_length=254)
    backup_ip: str | None = None
    mavlink_port: int | None = Field(default=None, ge=1, le=65535, description="Legacy fleet port retained for export")
    mav_sys_id: int | None = Field(default=None, ge=1, le=255)
    serial_port: str = Field(default="", max_length=256)
    baudrate: int = Field(default=0, ge=0)
    callsign: str | None = Field(default=None, max_length=64)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    notes: str | None = Field(default=None, max_length=1024)
    gcs_ip: str | None = Field(default=None, min_length=1, max_length=254)

    @field_validator("hw_id", "pos_id", "mav_sys_id", mode="before")
    @classmethod
    def identity(cls, value):
        return _positive_id(value) if value is not None else None

    @field_validator("backup_ip")
    @classmethod
    def backup(cls, value):
        return backup_address(value) if value is not None else None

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


def native_origin_fields(origin: dict) -> dict:
    """Interpret a native v2 override for project validation, without changing its stored representation."""
    if not isinstance(origin, dict):
        raise ValueError("Expected a station origin object")
    if type(origin.get("version")) is not int or origin["version"] != 2:
        raise ValueError("Review the station origin altitude and source, then save a version 2 origin before migration")
    known = {k: origin[k] for k in FormationOrigin.model_fields if k in origin}
    known.setdefault("alt", 0)
    known.setdefault("alt_source", "manual")
    for field in ("lat", "lon", "alt"):
        if isinstance(known.get(field), str):
            known[field] = float(known[field])
    if type(known.get("timestamp")) is int:
        milliseconds = known["timestamp"]
        if milliseconds < 0:
            raise ValueError("Invalid origin timestamp")
        try:
            utc = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(milliseconds=milliseconds)
        except OverflowError as exc:
            raise ValueError("Invalid origin timestamp") from exc
        known["timestamp"] = utc.isoformat()
    return FormationOrigin.model_validate(known).model_dump(exclude_unset=True)


def validate_extension_fields(domain: str, fields: dict) -> dict:
    """Validate explicitly selected additional fields without interpreting them as settings."""
    if domain == "fleet":
        reserved = set(FleetEntry.model_fields) | {"marker_color", "custom_fields", "is_new", "isnew", "x", "y"}
    elif domain == "origin":
        reserved = set(FormationOrigin.model_fields)
    else:
        raise ValueError("Unsupported extension domain")
    return validate_fields(fields, reserved)


class FleetEntryV2(FleetEntry):
    extensions: dict[str, Any] | None = None

    @field_validator("extensions", mode="before")
    @classmethod
    def operator_fields(cls, value):
        return validate_extension_fields("fleet", value)


class FormationOriginV2(FormationOrigin):
    extensions: dict[str, Any] | None = None

    @field_validator("extensions", mode="before")
    @classmethod
    def operator_fields(cls, value):
        return validate_extension_fields("origin", value)


def configuration_schema_version(fleet: list, origin: dict | None, *, current: int = 1) -> int:
    """Keep the reviewed format or select v2 when the operator supplies extensions."""
    if type(current) is not int or current not in (1, 2):
        raise ValueError("Unsupported fleet-plan schema version")
    if not isinstance(fleet, list):
        raise ValueError("A fleet must be an array")
    if current == 2 or (isinstance(origin, dict) and "extensions" in origin):
        return 2
    return 2 if any(isinstance(row, dict) and "extensions" in row for row in fleet) else 1


class ExtensionReviewRequired(ValueError):
    """A partial or older editor would remove operator-defined data."""


def _extension_snapshot(data: dict) -> bytes:
    fleet = {str(row.get("hw_id")): row["extensions"] for row in data["fleet"]
             if isinstance(row, dict) and "extensions" in row}
    origin = data["origin"]
    return canonical_bytes([fleet, origin.get("extensions") if isinstance(origin, dict) else None])


def configuration_envelope(data: dict, *, requested_version: int | None = None,
                           reviewed: dict | None = None) -> dict:
    """Select a writable schema and detect loss from an older, partial editor."""
    current = reviewed["schema_version"] if reviewed is not None else 1
    inferred = configuration_schema_version(data["fleet"], data["origin"], current=current)
    if requested_version is not None and (type(requested_version) is not int or requested_version not in (1, 2)):
        raise ValueError("Unsupported fleet-plan schema version")
    version = inferred if requested_version is None else requested_version
    if version < current or (
        current == 2 and requested_version is None
        and _extension_snapshot(data) != _extension_snapshot(reviewed["data"])
    ):
        raise ExtensionReviewRequired("Review additional fields in an editor that supports this project version.")
    return {"schema_version": version, "data": data}


def _fleet(payload: dict | list, model=FleetEntry) -> list[dict]:
    if not isinstance(payload, list):
        raise ValueError("Fleet resource must be a canonical array, not a legacy wrapper")
    entries = [model.model_validate(row).model_dump(exclude_none=True) for row in payload]
    for key in ("hw_id", "pos_id"):
        if len({entry[key] for entry in entries}) != len(entries):
            raise ValueError(f"Fleet {key} values must be unique")
    backups = [row["backup_ip"] for row in entries if row.get("backup_ip")]
    if len(set(backups)) != len(backups) or set(backups).intersection(row["ip"] for row in entries):
        raise ValueError("Each backup address must be unique across fleet preferred and backup addresses")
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


def _origin(payload: dict | list, model=FormationOrigin) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Origin resource must be an object")
    return model.model_validate(payload).model_dump(exclude_none=True)


_VALIDATORS = MappingProxyType({
    ("fleet", 1): _fleet, ("swarm", 1): _swarm, ("origin", 1): _origin,
    ("fleet", 2): lambda data: _fleet(data, FleetEntryV2),
    ("origin", 2): lambda data: _origin(data, FormationOriginV2),
    (SHOW_DOMAIN, 1): validate_show_payload,
    (CUSTOM_SHOW_DOMAIN, 1): validate_custom_show_payload,
    (SETTINGS_PRESET_DOMAIN, 1): validate_settings_preset,
    (PARAMETER_PROFILE_DOMAIN, 1): validate_parameter_profile,
    (PIXEAGLE_PREFERENCES_DOMAIN, 1): _pixeagle_preferences,
    (SWARM_TRAJECTORY_DOMAIN, 1): validate_swarm_trajectory_payload,
})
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
                           origin: dict | None = None, *, schema_version: int = 1) -> dict:
    """Validate a desired configuration bundle without applying it anywhere."""
    normalized_fleet = validate_resource("fleet", fleet, schema_version=schema_version)
    normalized_swarm = validate_resource("swarm", swarm)
    fleet_ids = {str(entry["hw_id"]) for entry in normalized_fleet}
    for member in normalized_swarm:
        if member["hw_id"] not in fleet_ids or (member["follow"] != "0"
                                                and member["follow"] not in fleet_ids):
            raise ValueError("Swarm hardware identities and leaders must belong to the fleet")
    return {"fleet": normalized_fleet, "swarm": normalized_swarm,
            "origin": validate_resource("origin", origin, schema_version=schema_version) if origin is not None else None}
