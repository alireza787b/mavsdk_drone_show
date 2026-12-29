"""Shared Smart Swarm topology/session contract, independent of UI and flight I/O."""
from __future__ import annotations

import math
import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, WrapValidator, model_validator, model_serializer


LINK_SUMMARY_INTERVAL_SEC = 5


class SwarmLinkObservation(BaseModel):
    """Advisory producer snapshot. Counts apply to this session and leader only."""
    model_config = ConfigDict(extra="ignore", strict=True, allow_inf_nan=False)
    schema_version: Literal[1]
    session_id: str = Field(min_length=1, max_length=256)
    hw_id: str
    leader_hw_id: str
    observed_at_ms: int = Field(gt=0)
    valid_until_ms: int = Field(gt=0)
    state: Literal["fresh", "delayed", "missing"]
    mode: str | None = None
    mode_age_ms: int | None = Field(default=None, ge=0)
    transport: Literal["ws", "http-fallback", "http-relay"] | None = None
    connection_path: Literal["preferred", "backup", "gcs", "peer"] | None = None
    relay_hw_id: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,19}$")
    path_changed_at_ms: int | None = Field(default=None, gt=0)
    last_accepted_at_ms: int | None = None
    position_age_ms: int | None = Field(default=None, ge=0)
    heading_age_ms: int | None = Field(default=None, ge=0)
    own_position_age_ms: int | None = Field(default=None, ge=0)
    own_heading_age_ms: int | None = Field(default=None, ge=0)
    accepted: int = Field(ge=0)
    rejected: int = Field(ge=0)
    duplicate: int = Field(ge=0)
    fallback_attempts: int = Field(ge=0)
    max_gap_ms: int | None = Field(default=None, ge=0)
    last_rejection: str | None = Field(default=None, max_length=100)
    last_transport_error: str | None = Field(default=None, max_length=100)
    max_setpoint_gap_ms: int | None = Field(default=None, ge=0)
    setpoint_count: int | None = Field(default=None, ge=0)
    max_setpoint_send_ms: int | None = Field(default=None, ge=0)
    hard_stale_ms: int = Field(gt=0)

    @classmethod
    def current(cls, value, *, hw_id, follow, now_ms, session_id=None):
        if not value:
            return None
        try:
            item = cls.model_validate(value)
        except ValueError:
            return None
        if (item.hw_id != str(hw_id) or item.leader_hw_id != str(follow)
                or (session_id is not None and item.session_id != session_id)
                or not item.observed_at_ms <= now_ms < item.valid_until_ms
                or item.valid_until_ms - item.observed_at_ms > 2000 * LINK_SUMMARY_INTERVAL_SEC):
            return None
        return item.model_dump(exclude_unset=True)


def _optional_observation(value, validate):
    try:
        return validate(value)
    except ValidationError:
        return None


# Mixed-version producers may send unsupported diagnostic fields. Their other telemetry survives.
OptionalSwarmLinkObservation = Annotated[SwarmLinkObservation | None, WrapValidator(_optional_observation)]


class GroundCapture(BaseModel):
    """Frozen horizontal edge in the parent frame at ground capture."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    capture_id: str = Field(min_length=1, max_length=64)
    proof: str = Field(default="", max_length=64, pattern=r"^[a-zA-Z0-9_-]*$")
    follow: str = Field(pattern=r"^[1-9][0-9]*$")
    frame: Literal["ned", "body"]
    north_m: float
    east_m: float
    heading_deg: float = Field(ge=-360, le=360)

    def matches(self, follow, frame, x, y):
        yaw = math.radians(self.heading_deg) if frame == "body" else 0
        return (self.follow == str(follow) and self.frame == frame
                and math.hypot(self.north_m - (x * math.cos(yaw) - y * math.sin(yaw)),
                               self.east_m - (x * math.sin(yaw) + y * math.cos(yaw))) < 1e-6)


class SwarmMember(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    hw_id: str
    follow: str
    offset_x: float = 0
    offset_y: float = 0
    offset_z: float = 0
    frame: Literal["ned", "body"] = "ned"
    ground_capture: GroundCapture | None = None

    @model_validator(mode="after")
    def check_capture(self):
        if self.ground_capture and not self.ground_capture.matches(
                self.follow, self.frame, self.offset_x, self.offset_y):
            raise ValueError("Ground capture no longer matches this assignment")
        return self

    @model_serializer(mode="wrap")
    def serialize_compatible(self, handler):
        row = handler(self)
        if self.ground_capture is None:
            row.pop("ground_capture", None)
        return row


def normalize_topology(assignments: list[dict]) -> list[dict]:
    members = [SwarmMember(**{
        "hw_id": str(int(a["hw_id"])), "follow": str(int(a.get("follow", 0))),
        **{k: a.get(k, default) for k, default in (
            ("offset_x", 0), ("offset_y", 0), ("offset_z", 0), ("frame", "ned"), ("ground_capture", None))},
    }).model_dump() for a in assignments]
    by_id = {a["hw_id"]: a for a in members}
    if len(by_id) != len(members) or any(int(k) <= 0 for k in by_id):
        raise ValueError("Swarm hardware IDs must be unique and positive")
    for member in members:
        visited = set()
        current = member["hw_id"]
        while current != "0":
            if current in visited or current not in by_id:
                raise ValueError("Swarm follow chain contains a loop or missing leader")
            visited.add(current)
            current = by_id[current]["follow"]
    return sorted(members, key=lambda a: int(a["hw_id"]))


def captured_layout(assignments, leader, ids):
    """Return one coherent ground footprint. Never mix captures or fill gaps with live yaw."""
    rows = {row["hw_id"]: row for row in normalize_topology(assignments)}
    leader = str(leader)
    targets = set(map(str, ids))
    if leader not in targets or len(targets) < 2 or rows.get(leader, {}).get("follow") != "0":
        return None
    positions = {leader: (0.0, 0.0)}
    capture_id = None
    for hw in targets:
        chain = []
        while hw not in positions:
            edge = rows.get(hw, {}).get("ground_capture")
            if not edge or (capture_id and edge["capture_id"] != capture_id):
                return None
            capture_id = edge["capture_id"]
            chain.append((hw, edge))
            hw = edge["follow"]
        north, east = positions[hw]
        for child, edge in reversed(chain):
            north += edge["north_m"]
            east += edge["east_m"]
            positions[child] = (north, east)
    return {hw: positions[hw] for hw in targets}


def topology_revision(assignments: list[dict]) -> str:
    data = json.dumps(normalize_topology(assignments), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def resolve_clusters(assignments: list[dict]) -> list[dict]:
    members = normalize_topology(assignments)
    by_id = {a["hw_id"]: a for a in members}
    groups = {}
    for member in members:
        root = member["hw_id"]
        while by_id[root]["follow"] != "0":
            root = by_id[root]["follow"]
        groups.setdefault(root, []).append(member)
    return [{"cluster_id": root, "members": group} for root, group in groups.items()]


def dependency_closed_targets(members: list[dict], excluded: list[str]) -> list[str]:
    """Never start a descendant without its saved upstream dependencies."""
    omitted = set(excluded)
    changed = True
    while changed:
        before = set(omitted)
        omitted.update(m["hw_id"] for m in members if m["follow"] in omitted)
        changed = omitted != before
    return [m["hw_id"] for m in members if m["hw_id"] not in omitted]


def required_reference_ids(members: list[dict], targets: list[str]) -> list[str]:
    """Saved upstream identities needed as data sources, never extra recipients."""
    by_id = {m['hw_id']: m for m in normalize_topology(members)}
    included = set(targets)
    if not included or len(included) != len(targets) or not included <= by_id.keys():
        raise ValueError('Choose known, unique aircraft to command')
    references = set()
    for target in targets:
        parent = by_id[target]['follow']
        while parent != '0':
            if parent not in included:
                references.add(parent)
            parent = by_id[parent]['follow']
    return sorted(references, key=int)


class SmartSwarmSession(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    assignments: list[SwarmMember]
    expected_hw_ids: list[str] = Field(min_length=1)
    excluded_hw_ids: list[str] = Field(default_factory=list)
    reference_hw_ids: list[str] = Field(default_factory=list)

    @model_serializer(mode='wrap')
    def serialize_compatible(self, handler):
        payload = handler(self)
        if not self.reference_hw_ids:
            payload.pop('reference_hw_ids', None)
        return payload

    @model_validator(mode="after")
    def validate_snapshot(self):
        assignments = [m.model_dump() for m in self.assignments]
        if topology_revision(assignments) != self.revision:
            raise ValueError("Smart Swarm configuration revision does not match snapshot")
        ids = {m.hw_id for m in self.assignments}
        expected = set(self.expected_hw_ids)
        if len(expected) != len(self.expected_hw_ids) or not expected <= ids:
            raise ValueError("Invalid Smart Swarm session targets")
        if expected & set(self.excluded_hw_ids):
            raise ValueError("Included and excluded Smart Swarm targets overlap")
        if len(set(self.excluded_hw_ids)) != len(self.excluded_hw_ids) or not set(self.excluded_hw_ids) <= ids:
            raise ValueError('Excluded aircraft must be known and unique')
        references = required_reference_ids(assignments, self.expected_hw_ids)
        if len(set(self.reference_hw_ids)) != len(self.reference_hw_ids) or set(self.reference_hw_ids) != set(references):
            raise ValueError('Reference aircraft must exactly match the saved upstream chain')
        if (expected | set(references)) & set(self.excluded_hw_ids):
            raise ValueError('Excluded aircraft cannot be command targets or leader references')
        return self


class SwarmStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cluster_id: str | None = None
    accept_swarm_readiness_advisories: bool | None = Field(default=None, strict=True)
    revision: str
    excluded_hw_ids: list[str] = Field(default_factory=list)
    target_hw_ids: list[str] | None = Field(default=None, min_length=1)
    idempotency_key: str = Field(min_length=1, max_length=200)


class SwarmRuntimeReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: str
    hw_id: str
    sequence: int = Field(ge=0)
    role: Literal["leader", "follower"]
    follow: str
    revision: str
    applied_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    runtime_id: str | None = Field(default=None, min_length=1, max_length=80)
    phase: Literal["ready", "active", "acquiring", "settling", "tracking", "tracking_degraded", "holding", "recovering", "review_required", "takeover", "stopped", "failed"]
    detail: str = Field(default="", max_length=500)


class SwarmRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command_id: str
    hw_id: str = Field(pattern=r"^[1-9][0-9]*$")
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    follow: int = Field(ge=0)
