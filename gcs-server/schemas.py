# gcs-server/schemas.py
"""
GCS Server Pydantic Schemas
===========================
Comprehensive request/response models for all GCS API endpoints.
Ensures type safety and automatic validation for FastAPI migration.

Author: MAVSDK Drone Show Team
Last Updated: 2025-11-22
"""

import os
import sys
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_serializer, model_validator
from src.enrollment_endpoints import ConnectionObservation, EndpointReport, EndpointReview
from src.settings.node_env_api import DroneEnvReviewResponse
from src.smart_swarm_contract import GroundCapture, OptionalSwarmLinkObservation
from typing import Optional, List, Dict, Any, Union, Literal
from enum import Enum

# Import shared enums from src
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))
from src.command_execution_contract import DroneExecutionOutcome
from src.execution_evidence import ActionResultEvidence, normalize_execution_evidence
from src.control_release_protocol import ControlReleaseResult
from src.px4_preflight_telemetry import FleetPx4PreflightReport
from src.enums import CommandOutcome, CommandPhase, CommandStatus
from src.swarm_trajectory_contract import SwarmTrajectoryPackage
from src.software_approval import SoftwareApproval as GCSApprovedSoftware
from command_contract import SubmitCommandRequest as SharedSubmitCommandRequest
from swarm_height_advisory import HEIGHT_REVIEW_THRESHOLD_M
from src.telemetry_display import ALTITUDE_STALE_AFTER_MS


# ============================================================================
# Enums for Type Safety
# ============================================================================

class DroneState(str, Enum):
    """Drone operational states"""
    IDLE = "idle"
    ARMED = "armed"
    TAKING_OFF = "taking_off"
    FLYING = "flying"
    LANDING = "landing"
    LANDED = "landed"
    ERROR = "error"
    UNKNOWN = "unknown"


class FlightMode(str, Enum):
    """MAVLink flight modes"""
    MANUAL = "MANUAL"
    STABILIZED = "STABILIZED"
    ACRO = "ACRO"
    ALTCTL = "ALTCTL"
    POSCTL = "POSCTL"
    OFFBOARD = "OFFBOARD"
    AUTO_MISSION = "AUTO.MISSION"
    AUTO_LOITER = "AUTO.LOITER"
    AUTO_RTL = "AUTO.RTL"
    AUTO_LAND = "AUTO.LAND"
    AUTO_TAKEOFF = "AUTO.TAKEOFF"


class GitStatus(str, Enum):
    """Git repository status"""
    SYNCED = "synced"
    AHEAD = "ahead"
    BEHIND = "behind"
    DIVERGED = "diverged"
    DIRTY = "dirty"
    UNKNOWN = "unknown"


# ============================================================================
# Configuration Schemas
# ============================================================================

class DroneConfig(BaseModel):
    """Individual drone configuration for config.json"""
    model_config = ConfigDict(extra='allow')  # Preserve user custom fields

    hw_id: int = Field(..., ge=1, description="Hardware ID (unique physical drone identifier)")
    pos_id: int = Field(..., ge=1, description="Position ID (1-based, maps to trajectory 'Drone {pos_id}.csv')")
    ip: str = Field(..., pattern=r'^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$', description="IP address")
    mavlink_port: Optional[int] = Field(None, ge=1, description="Legacy fleet port retained for export")
    serial_port: str = Field('', description="Serial port device path (empty for SITL)")
    baudrate: int = Field(0, ge=0, description="Serial baudrate (0 for SITL)")
    color: Optional[str] = Field(None, pattern=r'^#[0-9a-fA-F]{6}$', description="UI color (hex)")
    notes: Optional[str] = Field(None, description="Operator notes")


class FleetConfig(BaseModel):
    """Top-level config.json schema"""
    version: int = Field(1, ge=1, description="Schema version for future migration")
    drones: List[DroneConfig]


class FleetConfigEntryPayload(BaseModel):
    """Permissive fleet-config entry payload for the live dashboard contract."""
    model_config = ConfigDict(extra='allow')

    hw_id: Optional[Union[int, str]] = Field(None, description="Hardware ID")
    pos_id: Optional[int] = Field(None, ge=1, description="Position ID")
    ip: Optional[str] = Field(None, description="IP address")
    mavlink_port: Optional[int] = Field(None, ge=1, description="Legacy fleet port retained for export")


class SwarmAssignment(BaseModel):
    """Individual swarm assignment for swarm.json"""
    model_config = ConfigDict(extra='allow', allow_inf_nan=False)

    hw_id: int = Field(..., ge=1, description="Hardware ID")
    follow: int = Field(0, ge=0, description="Leader hw_id to follow (0 = independent)")
    offset_x: float = Field(0.0, description="Offset axis 1: North (ned) or Forward (body), meters")
    offset_y: float = Field(0.0, description="Offset axis 2: East (ned) or Right (body), meters")
    offset_z: float = Field(0.0, description="Offset axis 3: Up (positive = higher), meters")
    frame: str = Field("ned", pattern=r'^(ned|body)$', description="Coordinate frame: 'ned' (North-East-Up) or 'body' (Forward-Right-Up)")
    ground_capture: Optional[GroundCapture] = None

    @model_validator(mode="after")
    def validate_ground_capture(self):
        if self.ground_capture and not self.ground_capture.matches(
                self.follow, self.frame, self.offset_x, self.offset_y):
            raise ValueError("Edited offsets require a new ground capture or removal of the old one")
        return self

    @model_serializer(mode="wrap")
    def serialize_compatible(self, handler):
        row = handler(self)
        if self.ground_capture is None:
            row.pop("ground_capture", None)
        return row


class SwarmConfig(BaseModel):
    """Top-level swarm.json schema"""
    version: int = Field(1, ge=1, description="Schema version")
    assignments: List[SwarmAssignment]
    revision: str = Field("", description="Deterministic topology revision for conflict detection")


class TrajectoryFormationRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    assignments: List[SwarmAssignment] = Field(min_length=1)
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')


class TrajectoryFormationResponse(TrajectoryFormationRequest):
    assignments: List[SwarmAssignment] = Field(default_factory=list)
    success: bool
    saved: bool


class SwarmConfigApplyRequest(SwarmConfig):
    acknowledged_unavailable_hw_ids: List[str] = Field(default_factory=list)
    require_inactive_hw_ids: List[str] = Field(default_factory=list,
        description="Optional capture-derived draft guard; unknown/active nodes reject without writing")

    @field_validator('require_inactive_hw_ids')
    @classmethod
    def validate_inactive_ids(cls, values):
        if any(not hw.isdecimal() or int(hw) <= 0 or str(int(hw)) != hw for hw in values):
            raise ValueError('Inactive scope requires canonical positive hardware IDs')
        return sorted(set(values), key=int)

    @model_validator(mode='after')
    def require_guarded_revision(self):
        if self.require_inactive_hw_ids and (len(self.revision) != 64 or any(c not in '0123456789abcdef' for c in self.revision)):
            raise ValueError('An inactive-only Apply requires the reviewed formation revision')
        return self


class SwarmCapturePreviewRequest(BaseModel):
    """Frozen position capture into an unsaved full-formation draft."""
    model_config = ConfigDict(extra='forbid')
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')
    assignments: List[SwarmAssignment] = Field(min_length=1)
    cluster_id: str = Field(pattern=r'^[1-9][0-9]*$')
    frame: Literal['ned', 'body'] = 'ned'
    height_mode: Literal['keep', 'level', 'current'] = 'keep'
    leader_hw_id: Optional[str] = Field(None, pattern=r'^[1-9][0-9]*$')
    target_hw_ids: Optional[List[str]] = Field(None, min_length=1,
        description="Editable capture members; omitted preserves full-cluster capture")

    @field_validator('target_hw_ids')
    @classmethod
    def validate_capture_ids(cls, values):
        if values is None:
            return None
        if any(not hw.isdecimal() or int(hw) <= 0 or str(int(hw)) != hw for hw in values):
            raise ValueError('Capture targets require canonical positive hardware IDs')
        return sorted(set(values), key=int)


class SwarmCapturePreviewResponse(BaseModel):
    ground_proofs: Dict[str, str] = Field(default_factory=dict)
    capture_id: str
    captured_at_ms: int
    revision: str
    cluster_id: str
    assignments: List[SwarmAssignment]
    captured_hw_ids: List[str]
    reference_hw_ids: List[str]
    unchanged_hw_ids: List[str]
    headings: Dict[str, float]
    observations: Dict[str, Dict[str, Any]]
    reference: Dict[str, float]
    height_mode: Literal['keep', 'level', 'current']
    current_heights_available: bool = False
    current_heights_reason: Optional[str] = None
    flight_state: Literal['grounded', 'airborne', 'mixed'] = 'mixed'
    recommended_height_mode: Optional[Literal['current', 'level']] = None
    saved: Literal[False] = False
    commands_sent: Literal[False] = False


class SwarmPublishRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')


class SwarmConfigSaveResponse(BaseModel):
    """Response for PUT /api/v1/config/swarm"""
    status: str = Field(..., description="Save status")
    message: str = Field(..., description="Operator-facing result summary")
    config: SwarmConfig = Field(..., description="Persisted swarm configuration resource")
    git_result: Optional[Dict[str, Any]] = Field(None, description="Legacy field. Station saves return null.")
    application: Optional[Dict[str, Any]] = Field(None, description="Observed per-aircraft configuration installation, not arrival")


class SwarmAssignmentPatchRequest(BaseModel):
    """Patch payload for one saved swarm assignment."""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    revision: Optional[str] = Field(None, pattern=r'^[a-f0-9]{64}$')
    acknowledged_unavailable_hw_ids: List[str] = Field(default_factory=list)

    follow: Optional[int] = Field(None, ge=0, description="Leader hw_id to follow (0 = independent)")
    offset_x: Optional[float] = Field(None, description="Offset axis 1: North (ned) or Forward (body), meters")
    offset_y: Optional[float] = Field(None, description="Offset axis 2: East (ned) or Right (body), meters")
    offset_z: Optional[float] = Field(None, description="Offset axis 3: Up (positive = higher), meters")
    frame: Optional[str] = Field(None, pattern=r'^(ned|body)$', description="Coordinate frame override")


class SwarmAssignmentUpdateResponse(BaseModel):
    """Response for PATCH /api/v1/config/swarm/assignments/{hw_id}"""
    status: str = Field(..., description="Update status")
    message: str = Field(..., description="Operator-facing result summary")
    assignment: SwarmAssignment = Field(..., description="Updated saved assignment")


class ConfigListResponse(BaseModel):
    """Response for GET /config"""
    drones: List[DroneConfig] = Field(..., description="List of drone configurations")
    total_drones: int = Field(..., ge=0, description="Total number of drones")
    timestamp: int = Field(..., description="Unix timestamp (ms)")


class ConfigUpdateRequest(BaseModel):
    """Request for POST /config"""
    drones: List[DroneConfig] = Field(..., min_length=1, description="Updated drone configurations")


class ConfigUpdateResponse(BaseModel):
    """Response for POST /config"""
    success: bool = Field(..., description="Update success status")
    message: str = Field(..., description="Status message")
    updated_count: int = Field(..., ge=0, description="Number of drones updated")
    git_result: Optional[Dict[str, Any]] = Field(None, description="Legacy field. Station saves return null.")


class ConnectivityProfileUpdateRequest(BaseModel):
    """Dashboard request to replace the repo-owned Smart Wi-Fi fleet profile."""
    model_config = ConfigDict(extra='forbid')

    profile: Dict[str, Any] = Field(..., description="Smart Wi-Fi Manager profile JSON object")
    commit: Optional[bool] = Field(None, description="Override GCS auto-commit/auto-push policy for this save")


class ConnectivityProfileStatusResponse(BaseModel):
    """Secret-safe summary of the repo-owned Smart Wi-Fi fleet profile."""
    profile_present: bool = Field(..., description="Whether the repo-owned profile file exists")
    dashboard_managed: bool = Field(..., description="Whether GCS can safely manage this repo-owned profile path")
    profile_path: str = Field(..., description="Repository-relative Smart Wi-Fi profile path")
    profile_hash: Optional[str] = Field(None, description="SHA-256 hash of canonical profile JSON when readable")
    profile_valid: Optional[bool] = Field(None, description="Whether the current profile is valid JSON object when present")
    mode: Optional[str] = Field(None, description="Profile mode such as observe, local, fleet-merge, or fleet-strict when provided")
    network_count: Optional[int] = Field(None, ge=0, description="Number of configured network profiles when present")
    updated_count: int = Field(0, ge=0, description="Number of profile resources changed by the request")
    message: str = Field(..., description="Operator-facing status summary")
    git_result: Optional[Dict[str, Any]] = Field(None, description="Git commit/push result if requested/enabled")


# ============================================================================
# Fleet Candidate / Enrollment Schemas
# ============================================================================

class FleetCandidateState(str, Enum):
    """Registration lifecycle state for a discovered or announced node."""
    PENDING_OPERATOR_REVIEW = "pending_operator_review"
    CONFLICT = "conflict"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    IGNORED = "ignored"
    SUPERSEDED = "superseded"


class FleetCandidateRecord(BaseModel):
    """Durable GCS-side candidate record for onboarding, replacement, and recovery."""
    model_config = ConfigDict(extra='ignore')

    candidate_id: str = Field(..., description="Stable candidate identifier")
    runtime_mode: Optional[str] = Field(None, description="Runtime domain this candidate belongs to: real or sitl")
    node_uuid: Optional[str] = Field(None, description="Node-local bootstrap UUID if reported")
    machine_token_id: Optional[str] = Field(
        None, description="Server-observed drone token record ID", json_schema_extra={"readOnly": True}
    )
    hw_id: Optional[str] = Field(None, description="Candidate hardware ID")
    hostname: Optional[str] = Field(None, description="Candidate hostname")
    reported_pos_id: Optional[str] = Field(None, description="Explicit pos_id reported by the node heartbeat")
    detected_pos_id: Optional[str] = Field(None, description="Auto-detected position hint from the node heartbeat")
    first_seen: int = Field(..., ge=0, description="First time the candidate was observed (Unix ms)")
    last_seen: int = Field(..., ge=0, description="Last time the candidate was observed by GCS (Unix ms)")
    last_heartbeat: Optional[int] = Field(None, ge=0, description="Last heartbeat timestamp seen for this candidate (Unix ms)")
    last_announce: Optional[int] = Field(None, ge=0, description="Last explicit announce timestamp for this candidate (Unix ms)")
    heartbeat_age_sec: Optional[int] = Field(None, ge=0, description="Derived heartbeat age in seconds")
    heartbeat_status: Optional[str] = Field(None, description="Derived heartbeat presence status")
    endpoint_report: Optional[EndpointReport] = Field(None, description="Current interface addresses from an identified heartbeat")
    endpoint_observation_supported: bool = Field(False, description="Candidate has reported identified interface addresses")
    endpoint_conflicts: Dict[str, str] = Field(default_factory=dict, description="Other candidates currently reporting an interface address")
    ip_addresses: List[str] = Field(default_factory=list, description="Historical primary addresses observed for this candidate")
    primary_control_ip: Optional[str] = Field(None, description="Preferred control-plane IP for the candidate")
    network_mode: Optional[str] = Field(None, description="Provisioned network mode")
    netbird_ip: Optional[str] = Field(None, description="NetBird-assigned overlay IP if present")
    repo_url: Optional[str] = Field(None, description="Provisioned repository URL")
    branch: Optional[str] = Field(None, description="Provisioned git branch")
    commit: Optional[str] = Field(None, description="Provisioned git revision if reported")
    bootstrap_version: Optional[str] = Field(None, description="Bootstrap script version if reported")
    bootstrap_status: Optional[str] = Field(None, description="Bootstrap status string")
    role_hint: Optional[str] = Field(None, description="Optional node role hint")
    mavlink_routing_mode: Optional[str] = Field(None, description="MAVLink routing mode")
    mavlink_input_type: Optional[str] = Field(None, description="MAVLink input type")
    mavlink_input_device: Optional[str] = Field(None, description="MAVLink input device path or URI")
    autopilot_link_state: Optional[str] = Field(None, description="Best-effort autopilot link health summary")
    registration_state: FleetCandidateState = Field(..., description="Current registration lifecycle state")
    conflict_reasons: List[str] = Field(default_factory=list, description="Active conflict reasons, if any")
    resolution: Optional[str] = Field(None, description="Latest accepted resolution path such as accepted_as_new or replaced_existing")
    replacement_target_hw_id: Optional[str] = Field(None, description="Existing fleet hw_id targeted by a replacement action")
    replacement_target_pos_id: Optional[str] = Field(None, description="Existing fleet pos_id preserved by a replacement action")
    notes: Optional[str] = Field(None, description="Operator or automation notes")

    @field_validator("runtime_mode", mode="before")
    @classmethod
    def normalize_candidate_runtime_mode(cls, value):
        if value is None:
            return None
        value = str(value).strip().lower()
        if not value:
            return None
        if value in {"real", "sitl"}:
            return value
        raise ValueError("runtime_mode must be either 'real' or 'sitl'")


class FleetCandidateListResponse(BaseModel):
    """Response for listing fleet enrollment candidates."""
    candidates: List[FleetCandidateRecord] = Field(..., description="Candidate records")
    total_candidates: int = Field(..., ge=0, description="Number of returned candidate records")
    state_counts: Dict[str, int] = Field(default_factory=dict, description="Counts grouped by registration_state")
    runtime_mode_filter: str = Field("current", description="Runtime domain filter used for the response")
    runtime_mode_counts: Dict[str, int] = Field(default_factory=dict, description="Returned candidate counts grouped by runtime_mode")
    timestamp: int = Field(..., ge=0, description="Response timestamp (Unix ms)")
    decision_replay_supported: bool = Field(
        False, description="Whether a request_id can safely retry Accept or Recover after a lost reply"
    )


class FleetCandidateAnnounceRequest(BaseModel):
    """Machine-friendly node bootstrap / identity announce payload."""
    model_config = ConfigDict(extra='forbid')

    node_uuid: Optional[str] = Field(None, description="Node-local bootstrap UUID")
    runtime_mode: Optional[str] = Field(None, description="Runtime domain this candidate belongs to: real or sitl")
    hw_id: Optional[Union[int, str]] = Field(None, description="Candidate hardware ID")
    hostname: Optional[str] = Field(None, description="Companion hostname")
    role_hint: Optional[str] = Field(None, description="Optional node role hint")
    repo_url: Optional[str] = Field(None, description="Provisioned repository URL")
    branch: Optional[str] = Field(None, description="Provisioned git branch")
    commit: Optional[str] = Field(None, description="Provisioned git revision if reported")
    bootstrap_version: Optional[str] = Field(None, description="Bootstrap script version")
    bootstrap_status: Optional[str] = Field(None, description="Bootstrap status")
    network_mode: Optional[str] = Field(None, description="Provisioned network mode")
    primary_control_ip: Optional[str] = Field(None, description="Preferred control-plane IP")
    mavlink_routing_mode: Optional[str] = Field(None, description="MAVLink routing mode")
    mavlink_input_type: Optional[str] = Field(None, description="MAVLink input type")
    mavlink_input_device: Optional[str] = Field(None, description="MAVLink input device path or URI")
    timestamp: Optional[int] = Field(None, ge=0, description="Announce timestamp (Unix ms)")

    @field_validator("hw_id", mode="before")
    @classmethod
    def normalize_candidate_hw_id(cls, value):
        if value is None:
            return None
        if isinstance(value, str):
            value = value.strip()
        return str(value) if value not in {"", None} else None

    @field_validator("runtime_mode", mode="before")
    @classmethod
    def normalize_candidate_announce_runtime_mode(cls, value):
        if value is None:
            return None
        value = str(value).strip().lower()
        if not value:
            return None
        if value in {"real", "sitl"}:
            return value
        raise ValueError("runtime_mode must be either 'real' or 'sitl'")


class FleetCandidateActionRequest(BaseModel):
    """Base request for simple candidate state mutations."""
    model_config = ConfigDict(extra='forbid')

    reason: Optional[str] = Field(None, description="Optional operator or automation note")


class FleetCandidateAcceptRequest(BaseModel):
    """Accept a pending candidate as a new fleet member."""
    model_config = ConfigDict(extra='forbid')

    pos_id: int = Field(..., ge=1, description="Assigned fleet position ID for the accepted candidate")
    endpoint_review: Optional[EndpointReview] = Field(None, description="Recheck the selected interface address and identity before enrollment")
    ip: Optional[str] = Field(None, description="Override control-plane IP to save into config")
    mavlink_port: Optional[int] = Field(None, ge=1, description="Legacy fleet port retained for export")
    serial_port: str = Field('', description="Serial device path, empty for non-serial routing")
    baudrate: int = Field(0, ge=0, description="Serial baudrate")
    color: Optional[str] = Field(None, pattern=r'^#[0-9a-fA-F]{6}$', description="Optional UI color")
    callsign: Optional[str] = Field(None, max_length=64, description="Optional aircraft display name")
    notes: Optional[str] = Field(None, description="Operator notes to save into config")
    request_id: UUID | None = Field(None, description="Stable UUID used to recover this exact decision after a lost reply")

    @field_validator('callsign', mode='before')
    @classmethod
    def normalize_callsign(cls, value):
        from src.project_data.resources import FleetEntry
        return FleetEntry.callsign_text(value)


class FleetCandidateReplaceRequest(BaseModel):
    """Replace an existing configured fleet member with a pending candidate."""
    model_config = ConfigDict(extra='forbid')

    target_hw_id: int = Field(..., ge=1, description="Existing fleet hardware ID to replace")
    endpoint_review: Optional[EndpointReview] = Field(None, description="Recheck the selected interface address and identity before enrollment")
    ip: Optional[str] = Field(None, description="Override control-plane IP to save into config")
    mavlink_port: Optional[int] = Field(None, ge=1, description="Override the legacy fleet port retained for export")
    serial_port: Optional[str] = Field(None, description="Override serial device path")
    baudrate: Optional[int] = Field(None, ge=0, description="Override serial baudrate")
    notes: Optional[str] = Field(None, description="Operator note describing the replacement")


class FleetCandidateRecoverRequest(BaseModel):
    """Recover an existing configured fleet member using the same hardware ID."""
    model_config = ConfigDict(extra='forbid')

    endpoint_review: Optional[EndpointReview] = Field(None, description="Recheck the selected interface address and identity before enrollment")
    ip: Optional[str] = Field(None, description="Override control-plane IP to save into config")
    mavlink_port: Optional[int] = Field(None, ge=1, description="Override the legacy fleet port retained for export")
    serial_port: Optional[str] = Field(None, description="Override serial device path")
    baudrate: Optional[int] = Field(None, ge=0, description="Override serial baudrate")
    notes: Optional[str] = Field(None, description="Operator note describing the recovery")
    request_id: UUID | None = Field(None, description="Stable UUID used to recover this exact decision after a lost reply")


class FleetConfigurationRecoveryRequest(BaseModel):
    """Review one receiver's selected project and optional replacement token record."""
    model_config = ConfigDict(extra="forbid")

    request_id: UUID
    machine_token_id: str | None = Field(default=None, pattern=r"^tok_[a-f0-9]{16}$")


class FleetCandidatePostSyncPlan(BaseModel):
    """Operator/MCP-facing follow-up required after enrollment updates GCS-side state."""
    required: bool = Field(..., description="Whether the node still needs a follow-up sync/apply step")
    mode: str = Field(..., description="Follow-up to verify the enrolled aircraft")
    target_hw_id: Optional[str] = Field(None, description="Hardware ID the operator should sync or verify")
    target_pos_id: Optional[str] = Field(None, description="Slot identity affected by the enrollment action")
    summary: str = Field(..., description="Short operator-facing summary of the required next step")
    action_hint: str = Field(..., description="Concrete next action to take")


class FleetCandidateDecisionReceipt(BaseModel):
    request_id: UUID
    candidate_id: str
    action: Literal["accept", "recover"]
    warnings: list[str] = Field(default_factory=list)


class FleetCandidateMutationResponse(BaseModel):
    """Response for candidate enrollment/replacement state changes."""
    status: str = Field(..., description="Mutation status")
    message: str = Field(..., description="Operator-facing summary")
    candidate: FleetCandidateRecord = Field(..., description="Updated candidate record")
    warnings: List[str] = Field(default_factory=list, description="Non-blocking warnings")
    git_result: Optional[Dict[str, Any]] = Field(None, description="Legacy field. Enrollment saves return null.")
    post_sync: Optional[FleetCandidatePostSyncPlan] = Field(
        None,
        description="Required node follow-up after GCS-side enrollment changes",
    )


# ============================================================================
# Telemetry Schemas
# ============================================================================

class PositionNED(BaseModel):
    """NED (North-East-Down) position"""
    north: float = Field(..., description="North position (m)")
    east: float = Field(..., description="East position (m)")
    down: float = Field(..., description="Down position (m)")


class PositionGPS(BaseModel):
    """GPS coordinates"""
    latitude: float = Field(..., ge=-90, le=90, description="Latitude (degrees)")
    longitude: float = Field(..., ge=-180, le=180, description="Longitude (degrees)")
    altitude: float = Field(..., description="Altitude above MSL (m)")


class VelocityNED(BaseModel):
    """NED velocity components"""
    vn: float = Field(..., description="North velocity (m/s)")
    ve: float = Field(..., description="East velocity (m/s)")
    vd: float = Field(..., description="Down velocity (m/s)")


class AttitudeEuler(BaseModel):
    """Euler angles for attitude"""
    roll: float = Field(..., description="Roll angle (degrees)")
    pitch: float = Field(..., description="Pitch angle (degrees)")
    yaw: float = Field(..., description="Yaw angle (degrees)")


class BatteryStatus(BaseModel):
    """Battery telemetry"""
    voltage: float = Field(..., ge=0, description="Battery voltage (V)")
    current: Optional[float] = Field(None, description="Battery current (A)")
    remaining: Optional[float] = Field(None, ge=0, le=100, description="Battery remaining (%)")


class TelemetryReadinessCheck(BaseModel):
    """Per-check readiness detail surfaced from drone telemetry."""
    source: str = "mds_observation"
    id: str = Field(..., description="Stable readiness check identifier")
    label: str = Field(..., description="Human-readable check label")
    ready: bool = Field(..., description="Whether this readiness check is currently passing")
    detail: str = Field(..., description="Operator-facing detail for this readiness check")


class TelemetryReadinessMessage(BaseModel):
    """Structured readiness/preflight message from telemetry or PX4 STATUSTEXT."""
    source: str = Field(..., description="Message source such as 'px4', 'telemetry', or 'link'")
    severity: str = Field(..., description="Normalized severity level")
    message: str = Field(..., description="Operator-facing status text")
    timestamp: int = Field(..., ge=0, description="Message timestamp (Unix ms)")


class DroneTelemetry(BaseModel):
    """Typed snapshot for the unified telemetry payload exposed by the GCS."""
    model_config = ConfigDict(extra='ignore')

    pos_id: Any = Field(..., description="Configured position ID")
    hw_id: str = Field(..., description="Hardware ID")
    detected_pos_id: Any = Field(None, description="Auto-detected position ID, if available")

    state: Any = Field(..., description="Current drone state code")
    mission: Any = Field(..., description="Current mission code")
    last_mission: Any = Field(..., description="Last mission code")
    trigger_time: int = Field(0, description="Mission trigger time (Unix epoch seconds)")

    position_lat: Optional[float] = Field(None, description="Latitude in degrees; absent is unknown, not the equator")
    position_long: Optional[float] = Field(None, description="Longitude in degrees; absent is unknown, not the prime meridian")
    position_alt: Optional[float] = Field(None, description="Legacy absolute altitude in meters MSL; absent is unknown, not sea level")
    altitude_report: Optional[Dict[str, Any]] = Field(
        None,
        description="Source-aware altitude report with relative_home, absolute_msl, local_ned, and baro entries",
    )
    altitude_display_m: Optional[float] = Field(None, description="Operator-facing altitude value selected by the altitude policy")
    altitude_source: Optional[str] = Field(None, description="Selected altitude source: relative_home, absolute_msl, local_ned, baro, or unavailable")
    relative_altitude_m: Optional[float] = Field(None, description="Home-relative altitude in meters when available")
    baro_altitude_m: Optional[float] = Field(None, description="Barometric altitude estimate in meters when available")
    velocity_north: Optional[float] = Field(None, description="North velocity (m/s); absent is unknown, not a hover")
    velocity_east: Optional[float] = Field(None, description="East velocity (m/s); absent is unknown, not a hover")
    velocity_down: Optional[float] = Field(None, description="Down velocity (m/s); absent is unknown, not a hover")
    yaw: Optional[float] = Field(None, description="Heading in degrees; absent is unknown, not north")

    battery_voltage: Optional[float] = Field(None, ge=0, description="Battery voltage (V); absent is unknown")
    battery_remaining_percent: Optional[float] = Field(None, ge=0, le=100, description="Autopilot state-of-charge estimate in percentage points")
    battery_charge_state: Optional[int] = Field(None, ge=0, description="MAVLink battery charge-state enum value when available")
    battery_fault_bitmask: Optional[int] = Field(None, ge=0, description="MAVLink battery fault flags when available")
    battery_timestamp_ms: int = Field(0, ge=0, description="Battery sample timestamp (Unix ms)")
    battery_age_ms: Optional[int] = Field(None, ge=0, description="Battery sample age at the drone API")
    follow_mode: Any = Field(..., description="Current follow mode value")
    link_observation: OptionalSwarmLinkObservation = None
    smart_swarm_active: Optional[bool] = None
    swarm_land_timing_supported: Optional[bool] = None
    smart_swarm_rejoin: Optional[Dict[str, Any]] = None
    launch_reference: Optional[Dict[str, Any]] = None
    attitude_timestamp_ms: int = 0
    horizontal_accuracy_m: Optional[float] = None
    vertical_accuracy_m: Optional[float] = None
    last_control_command_id: Optional[str] = None

    update_time: Any = Field(..., description="Legacy update time field from the drone API")
    timestamp: int = Field(..., description="Telemetry timestamp (Unix ms)")
    server_time: Optional[int] = Field(None, description="Drone API response time (Unix ms)")
    telemetry_available: bool = Field(True, description="Whether the latest telemetry poll succeeded")
    telemetry_error: Optional[str] = Field(None, description="Latest telemetry fetch issue, if any")
    connection: Optional[ConnectionObservation] = Field(None, description="Station receipt for an identity-verified telemetry path")

    flight_mode: Any = Field(..., description="PX4 custom_mode / derived flight mode value")
    base_mode: Any = Field(..., description="MAVLink base_mode flags")
    system_status: Any = Field(..., description="PX4 / MAVLink system status")
    heartbeat_timestamp_ms: int = Field(0, ge=0, description="Last flight-controller HEARTBEAT receipt at the companion")
    heartbeat_age_ms: Optional[int] = Field(None, ge=0, description="Flight-controller heartbeat sample age at the drone API")
    is_armed: bool = Field(..., description="Whether the drone is currently armed")
    landed_state: Optional[int] = Field(None, description="Native MAV_LANDED_STATE; absent is not ON_GROUND")
    landed_state_timestamp_ms: int = Field(0, ge=0, description="Native landed-state receipt timestamp at the node")
    landed_state_age_ms: Optional[int] = Field(None, ge=0, description="Landed-state sample age at the drone API")
    is_ready_to_arm: bool = Field(..., description="Compatibility readiness boolean")
    home_position_set: bool = Field(False, description="Whether PX4 home position has been established")
    home_position_source: Optional[str] = Field(None, description="Source of the cached home position record (px4 or fallback_position)")
    distance_to_home_m: Optional[float] = Field(None, description="Horizontal distance from current position to cached home position (m)")
    global_position_valid: bool = Field(False, description="Whether PX4 has published a valid GLOBAL_POSITION_INT coordinate")
    global_position_timestamp_ms: int = Field(0, description="Last valid global position sample timestamp (Unix ms)")
    global_position_age_ms: Optional[int] = Field(None, description="Age of the last valid global position sample")
    gps_raw_valid: bool = Field(False, description="Whether GPS_RAW_INT reports at least a 3D fix")
    rtk_fixed_observed_since_ms: Optional[int] = Field(None, description="First source timestamp in a continuous series of observed RTK fixed samples")
    gps_raw_timestamp_ms: int = Field(0, description="Last raw GPS quality sample timestamp (Unix ms)")
    gps_raw_age_ms: Optional[int] = Field(None, description="Age of the last raw GPS quality sample")
    local_position_ok: bool = Field(False, description="Whether LOCAL_POSITION_NED has been observed")
    local_position_north: Optional[float] = Field(None, description="LOCAL_POSITION_NED north coordinate (m)")
    local_position_east: Optional[float] = Field(None, description="LOCAL_POSITION_NED east coordinate (m)")
    local_position_down: Optional[float] = Field(None, description="LOCAL_POSITION_NED down coordinate (m)")
    local_position_time_boot_ms: int = Field(0, description="LOCAL_POSITION_NED PX4 boot timestamp (ms)")
    local_position_timestamp_ms: int = Field(0, description="LOCAL_POSITION_NED wall-clock sample timestamp (Unix ms)")
    position_source: str = Field("unavailable", description="Source of the current position fields")
    position_unavailable_reason: Optional[str] = Field(None, description="Reason no mappable global position is available")

    readiness_status: str = Field("unknown", description="Operator-facing readiness state")
    px4_arming_report: Optional[FleetPx4PreflightReport] = None
    px4_takeoff_arming_report: Optional[FleetPx4PreflightReport] = None
    coordinated_takeoff_supported: Optional[bool] = None
    readiness_summary: str = Field("Readiness unavailable", description="High-level readiness summary")
    readiness_checks: List[TelemetryReadinessCheck] = Field(default_factory=list, description="Structured readiness check results")
    preflight_blockers: List[TelemetryReadinessMessage] = Field(default_factory=list, description="Active readiness blockers")
    preflight_warnings: List[TelemetryReadinessMessage] = Field(default_factory=list, description="Active readiness warnings")
    status_messages: List[TelemetryReadinessMessage] = Field(default_factory=list, description="Recent PX4 or telemetry status messages")
    preflight_last_update: int = Field(0, description="Last readiness update timestamp (Unix ms)")

    hdop: Optional[float] = Field(None, description="Horizontal dilution of precision; absent is unknown")
    vdop: Optional[float] = Field(None, description="Vertical dilution of precision; absent is unknown")
    gps_fix_type: int = Field(..., ge=0, le=6, description="MAVLink GPS fix type (0-6)")
    satellites_visible: int = Field(..., ge=0, description="Visible satellites")

    ip: str = Field(..., description="Drone IP address")
    heartbeat_last_seen: Optional[int] = Field(None, description="Last heartbeat timestamp (Unix ms)")
    heartbeat_network_info: Dict[str, Any] = Field(default_factory=dict, description="Recent heartbeat network metadata")
    heartbeat_first_seen: Optional[int] = Field(None, description="First heartbeat timestamp (Unix ms)")

    @field_validator('hw_id', mode='before')
    @classmethod
    def normalize_hw_id(cls, value: Any) -> str:
        """Normalize numeric hw_id values into the string form used by the GCS API."""
        return str(value)


class OverviewDisplayPolicy(BaseModel):
    """Heartbeat display windows only; not readiness or command authority."""

    model_config = ConfigDict(allow_inf_nan=False)

    stale_sec: float = Field(..., gt=0, description="Heartbeat age after which Overview shows a stale cue")
    available_sec: float = Field(..., gt=0, description="Maximum heartbeat age retained by Overview Available")

    height_review_threshold_m: float = Field(HEIGHT_REVIEW_THRESHOLD_M, gt=0, description="Advisory height difference to review, metres")
    height_sample_max_age_ms: int = Field(ALTITUDE_STALE_AFTER_MS, gt=0, description="Maximum native sample age for the height comparison")

    @model_validator(mode='after')
    def validate_window_order(self):
        if self.stale_sec > self.available_sec:
            raise ValueError("Overview stale cue must not exceed the Available window")
        return self

    @classmethod
    def resolve_default(cls):
        from overview_display_policy import resolve_overview_display_policy

        return cls(**resolve_overview_display_policy())


class ObservationSnapshotMetadata(BaseModel):
    """GCS publication identity, never aircraft freshness or execution evidence."""

    protocol_version: Literal[1]
    stream_id: str = Field(min_length=1, description="Publisher epoch; sequence restarts only in a new epoch")
    sequence: int = Field(ge=1, description="Publication sequence; latest-only delivery may skip generations")
    published_at_ms: int = Field(ge=0, description="GCS wall-clock publication time, not an FC sample time")
    delivery: Literal["latest_snapshot"]


class TelemetryResponse(BaseModel):
    """Response for GET /telemetry"""
    telemetry: Dict[str, DroneTelemetry] = Field(..., description="Telemetry by pos_id")
    total_drones: int = Field(..., ge=0, description="Total drones")
    online_drones: int = Field(..., ge=0, description="Online drones")
    timestamp: int = Field(..., description="Server timestamp (Unix ms)")
    display_policy: OverviewDisplayPolicy = Field(
        default_factory=OverviewDisplayPolicy.resolve_default,
        description="Overview heartbeat-display windows; never flight readiness or command admission",
    )

    @field_validator('telemetry', mode='before')
    @classmethod
    def normalize_telemetry_keys(cls, value: Any) -> Any:
        """Ensure telemetry maps always expose string keys on the API boundary."""
        if isinstance(value, dict):
            return {str(key): payload for key, payload in value.items()}
        return value


class TelemetrySnapshotResponse(TelemetryResponse, ObservationSnapshotMetadata):
    """Opt-in versioned HTTP view of the shared telemetry publication."""


class FleetActionReadinessTarget(BaseModel):
    """Bounded live readiness evidence for one guarded-action target."""

    hw_id: str
    configured: bool
    live: bool
    telemetry_available: bool
    ready_to_arm: Optional[bool] = None
    ready: bool
    presence_state: str
    telemetry_age_sec: Optional[float] = Field(None, ge=0)


class FleetActionReadinessResponse(BaseModel):
    """Runtime-neutral precondition evidence for guarded flight actions."""

    target_drone_ids: List[str]
    all_targets_ready: bool
    ready_target_count: int = Field(..., ge=0)
    unavailable_target_ids: List[str]
    targets: List[FleetActionReadinessTarget]
    timestamp: int


# ============================================================================
# Heartbeat Schemas
# ============================================================================

class NativeConfigurationScope(BaseModel):
    deployment_id: str = Field(min_length=1, max_length=80)
    project_id: str = Field(min_length=1, max_length=80)
    incarnation: str = Field(min_length=1, max_length=80)


class NativeConfigurationEvidence(BaseModel):
    revision: int = Field(gt=0)
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    boot_id: str | None = Field(default=None, max_length=80)
    scope: NativeConfigurationScope | None = None


class NativeConfigurationStatus(BaseModel):
    node_uuid: str = Field(min_length=1, max_length=80)
    hw_id: str = Field(min_length=1, max_length=30)
    runtime_mode: Literal["real", "sitl"]
    state: Literal["awaiting_configuration", "starting", "active", "draining", "recovery_required", "stopped"]
    delivery_state: str | None = Field(default=None, max_length=40)
    scope: NativeConfigurationScope | None = None
    running: NativeConfigurationEvidence | None = None
    desired: NativeConfigurationEvidence | None = None
    selected: NativeConfigurationEvidence | None = None
    generation: str | None = Field(default=None, max_length=80)
    verified_consumers: list[Literal["fleet", "swarm", "api-origin"]] = Field(default_factory=list, max_length=3)
    settings_override_keys: list[str] = Field(default_factory=list, max_length=200)
    settings_verified: bool = False
    formation_observed: bool = False
    active_formation: dict[str, Any] | None = None
    # Assigned by the station after validating the authenticated heartbeat.
    machine_token_id: str | None = Field(default=None, max_length=128)


class DataSettingsSummary(BaseModel):
    state: Literal["current", "pending", "review", "last_seen", "unknown"]
    label: Literal["Synced", "Pending", "Review", "Last seen", "Unknown"]
    stage: Literal["checking", "receiving", "activating", "waiting", "synced", "review", "unknown"]
    reason: str
    detail: str
    can_resync: bool = False
    formation_revision: str | None = None
    expected: NativeConfigurationEvidence | None = None
    received: bool = False
    running: bool = False
    verified_consumers: list[str] = Field(default_factory=list)
    settings_override_keys: list[str] = Field(default_factory=list)


class HeartbeatData(BaseModel):
    """Individual drone heartbeat data"""
    pos_id: int = Field(..., ge=0, description="Position ID")
    hw_id: str = Field(..., description="Hardware ID")
    ip: str = Field(..., description="Drone IP address")
    detected_pos_id: Optional[int] = Field(None, ge=0, description="Auto-detected position ID")
    runtime_mode: Optional[str] = Field(None, description="Declared node runtime mode if reported")
    last_heartbeat: Optional[int] = Field(None, description="Last heartbeat timestamp (Unix ms)")
    online: bool = Field(..., description="Online status")
    heartbeat_age_sec: Optional[float] = Field(None, ge=0, description="Age of the last accepted heartbeat in seconds")
    presence_state: str = Field("unknown", description="Operator presence state: live, recently_lost, stale, offline, never_seen, blocked, or unknown")
    presence: Dict[str, Any] = Field(default_factory=dict, description="Canonical GCS presence snapshot with freshness thresholds and source evidence")
    native_lifecycle: NativeConfigurationStatus | None = Field(None, description="Accepted receiver configuration evidence")
    data_settings: DataSettingsSummary | None = Field(None, description="Current station assignment compared with accepted receiver evidence")
    camera_pairing_available: Literal[True] | None = None
    camera_pairing_known: Literal[True] | None = None

    @model_serializer(mode="wrap")
    def omit_absent_camera_hint(self, serialize):
        body = serialize(self)
        if self.camera_pairing_available is None:
            body.pop("camera_pairing_available", None)
        if self.camera_pairing_known is None:
            body.pop("camera_pairing_known", None)
        return body


class HeartbeatResponse(BaseModel):
    """Response for GET /api/v1/fleet/heartbeats"""
    heartbeats: List[HeartbeatData] = Field(..., description="Heartbeat data for all drones")
    total_drones: int = Field(..., ge=0, description="Total drones")
    online_count: int = Field(..., ge=0, description="Online drones")
    state_counts: Dict[str, int] = Field(default_factory=dict, description="Heartbeat rows counted by canonical presence_state")
    timestamp: int = Field(..., description="Server timestamp (Unix ms)")


class HeartbeatSnapshotResponse(HeartbeatResponse, ObservationSnapshotMetadata):
    """Opt-in versioned HTTP view of the shared heartbeat publication."""


class HeartbeatRequest(BaseModel):
    """Request for POST /api/v1/fleet/heartbeats"""
    pos_id: int = Field(..., ge=0, description="Position ID")
    hw_id: str = Field(..., description="Hardware ID")
    detected_pos_id: Optional[int] = Field(None, ge=0, description="Auto-detected position ID")
    ip: Optional[str] = Field(None, description="Drone IP address")
    timestamp: Optional[int] = Field(None, description="Client timestamp (Unix ms)")
    network_info: Optional[Dict[str, Any]] = Field(None, description="Optional network details")
    runtime_mode: Optional[str] = Field(None, description="Canonical node runtime mode: real or sitl")

    @field_validator("hw_id", mode="before")
    @classmethod
    def normalize_hw_id(cls, value):
        """Accept legacy int IDs and normalize to string at the API boundary."""
        if value is None:
            raise ValueError("hw_id is required")
        if isinstance(value, str):
            value = value.strip()
            if not value:
                raise ValueError("hw_id must not be empty")
            return value
        if isinstance(value, int):
            return str(value)
        raise ValueError("hw_id must be a string or integer")

    @field_validator("ip", mode="before")
    @classmethod
    def normalize_ip(cls, value):
        """Normalize empty heartbeat IP values to None."""
        if value is None:
            return None
        value = str(value).strip()
        if not value:
            return None
        if value.lower() in {"unknown", "n/a", "none", "null"}:
            return None
        return value

    @field_validator("runtime_mode", mode="before")
    @classmethod
    def normalize_runtime_mode(cls, value):
        if value is None:
            return None
        value = str(value).strip().lower()
        if not value:
            return None
        if value == "real":
            return "real"
        if value == "sitl":
            return "sitl"
        raise ValueError("runtime_mode must be either 'real' or 'sitl'")


class HeartbeatPostResponse(BaseModel):
    """Response for POST /api/v1/fleet/heartbeats"""
    success: bool = Field(..., description="Heartbeat received status")
    accepted: bool = Field(True, description="Whether native heartbeat policy accepted this observation")
    message: str = Field(..., description="Status message")
    server_time: int = Field(..., description="Server timestamp (Unix ms)")
    camera_pairing_pending: Literal[True] | None = None


class NodeBootStatusReport(BaseModel):
    """Node boot/init progress reported before coordinator readiness."""

    hw_id: str = Field(..., max_length=32, description="Hardware ID reporting boot/init status")
    pos_id: Optional[int] = Field(None, ge=0, le=10000, description="Optional show position ID")
    ip: Optional[str] = Field(None, max_length=128, description="Optional node-observed IP address")
    runtime_mode: Optional[str] = Field(None, description="Canonical node runtime mode: real or sitl")
    phase: str = Field(..., min_length=1, max_length=64, description="Current boot/init phase")
    status: str = Field("running", max_length=16, description="running, success, warning, or error")
    message: Optional[str] = Field(None, max_length=240, description="Short operator-facing status message")
    source: str = Field("git-sync", max_length=64, description="Local node service reporting this status")
    timestamp: Optional[int] = Field(None, ge=0, description="Optional client timestamp; server receipt time is used for evidence staleness")

    @field_validator("hw_id", mode="before")
    @classmethod
    def normalize_boot_hw_id(cls, value):
        if value is None:
            raise ValueError("hw_id is required")
        text = str(value).strip()
        if not text:
            raise ValueError("hw_id must not be empty")
        return text

    @field_validator("runtime_mode", mode="before")
    @classmethod
    def normalize_boot_runtime_mode(cls, value):
        if value is None:
            return None
        normalized = str(value).strip().lower()
        if not normalized:
            return None
        if normalized in {"real", "sitl"}:
            return normalized
        raise ValueError("runtime_mode must be either real or sitl")

    @field_validator("phase", "source", mode="before")
    @classmethod
    def normalize_boot_label(cls, value):
        text = " ".join(str(value if value is not None else "").strip().split())
        if not text:
            raise ValueError("field must not be empty")
        return text

    @field_validator("status", mode="before")
    @classmethod
    def normalize_boot_status(cls, value):
        normalized = str(value if value is not None else "running").strip().lower().replace(" ", "_")
        if normalized not in {"running", "success", "warning", "error"}:
            raise ValueError("status must be one of running, success, warning, or error")
        return normalized


class NodeBootStatusData(NodeBootStatusReport):
    """Stored node boot/init progress with first-seen metadata."""

    first_seen: Optional[int] = Field(None, ge=0, description="First report timestamp for this boot sequence")
    identity_trust: Optional[str] = Field(
        None,
        description="Evidence trust label; config_bound is not cryptographic node identity",
    )
    source_ip_matched: Optional[bool] = Field(
        None,
        description="True when request source IP matched configured node IP",
    )


class NodeBootStatusPostResponse(BaseModel):
    """Response for POST /api/v1/fleet/node-boot-status."""

    success: bool = Field(..., description="Boot/init status accepted")
    message: str = Field(..., description="Status message")
    node: NodeBootStatusData = Field(..., description="Stored node boot/init status")
    server_time: int = Field(..., description="Server timestamp (Unix ms)")


class NodeBootStatusResponse(BaseModel):
    """Response for GET /api/v1/fleet/node-boot-status."""

    nodes: Dict[str, NodeBootStatusData] = Field(default_factory=dict, description="Latest status by hardware ID")
    total_nodes: int = Field(..., ge=0, description="Number of node boot/init records")
    timestamp: int = Field(..., description="Server timestamp (Unix ms)")


# ============================================================================
# Git Status Schemas
# ============================================================================

class DroneMavlinkRuntimeStatus(BaseModel):
    """Compact node-local mavlink-anywhere posture for fleet views."""

    tool: str = Field("mavlink-anywhere", description="Sidecar tool identifier")
    status_source: str = Field(..., description="How the node-local runtime status was resolved")
    mode: Optional[str] = Field(None, description="Canonical sidecar profile/control mode")
    management_mode: str = Field(..., description="Managed/manual posture")
    service_state: Optional[str] = Field(None, description="Canonical primary service state")
    ref: str = Field(..., description="Resolved runtime ref")
    installed_ref: Optional[str] = Field(None, description="Installed sidecar ref")
    dashboard_version: Optional[str] = Field(None, description="Version reported by the running dashboard")
    repo_web_url: Optional[str] = Field(None, description="Browsable repository URL")
    install_dir_present: bool = Field(..., description="Whether the install directory exists")
    runtime_present: bool = Field(..., description="Whether a managed runtime checkout exists")
    runtime_head: Optional[str] = Field(None, description="Current runtime checkout commit")
    router_service_status: str = Field(..., description="Current mavlink-router service status on the node")
    dashboard_enabled: bool = Field(..., description="Whether the mavlink-anywhere dashboard should be enabled")
    dashboard_listen: str = Field(..., description="Configured dashboard listen address")
    dashboard_service_status: str = Field(..., description="Current dashboard service status on the node")
    dashboard_access_mode: str = Field("unknown", description="Whether the dashboard is directly reachable, local-only, or disabled")
    dashboard_url: Optional[str] = Field(None, description="Direct dashboard URL when reachable from the GCS operator network")
    desired_config_hash: Optional[str] = Field(None, description="Hash of the node's desired mavlink-anywhere ownership/config inputs")
    applied_config_hash: Optional[str] = Field(None, description="Hash last recorded after mavlink-anywhere reconcile")
    config_hash_match: Optional[bool] = Field(None, description="Whether desired and applied mavlink-anywhere hashes match")
    profile_source: Optional[str] = Field(None, description="Where the sidecar profile baseline came from")
    desired_hash: Optional[str] = Field(None, description="Normalized desired profile/control hash")
    applied_hash: Optional[str] = Field(None, description="Normalized last-applied profile/control hash")
    local_hash: Optional[str] = Field(None, description="Normalized node-local profile/control hash")
    drift_state: Optional[str] = Field(None, description="Normalized sidecar drift state")
    profile_summary: Dict[str, Any] = Field(default_factory=dict, description="Safe compact profile summary")
    last_apply_result: Optional[str] = Field(None, description="Last sidecar reconcile/apply result")


class DroneConnectivityRuntimeStatus(BaseModel):
    """Compact node-local Smart Wi-Fi Manager posture for fleet views."""

    tool: str = Field("smart-wifi-manager", description="Sidecar tool identifier")
    status_source: str = Field(..., description="How the node-local runtime status was resolved")
    backend: str = Field(..., description="Resolved node connectivity backend")
    service_state: Optional[str] = Field(None, description="Canonical primary service state")
    ref: str = Field(..., description="Resolved Smart Wi-Fi Manager ref")
    installed_ref: Optional[str] = Field(None, description="Installed sidecar ref")
    dashboard_version: Optional[str] = Field(None, description="Version reported by the running dashboard")
    repo_web_url: Optional[str] = Field(None, description="Browsable repository URL")
    install_dir_present: bool = Field(..., description="Whether the install directory exists")
    mode: str = Field(..., description="Resolved Smart Wi-Fi Manager operating mode")
    import_mode: str = Field(..., description="Resolved Smart Wi-Fi Manager import mode")
    profile_present: Optional[bool] = Field(..., description="Whether the resolved profile file exists; null when it cannot be checked")
    profile_hash: Optional[str] = Field(None, description="SHA-256 hash of the resolved Smart Wi-Fi profile when present")
    dashboard_listen: str = Field(..., description="Configured dashboard listen address")
    service_status: str = Field(..., description="Current Smart Wi-Fi Manager service status on the node")
    dashboard_access_mode: str = Field("unknown", description="Whether the dashboard is directly reachable, local-only, or disabled")
    dashboard_url: Optional[str] = Field(None, description="Direct dashboard URL when reachable from the GCS operator network")
    desired_config_hash: Optional[str] = Field(None, description="Hash of the node's desired Smart Wi-Fi ownership/config inputs")
    applied_config_hash: Optional[str] = Field(None, description="Hash last recorded after Smart Wi-Fi reconcile")
    config_hash_match: Optional[bool] = Field(None, description="Whether desired and applied Smart Wi-Fi hashes match")
    profile_source: Optional[str] = Field(None, description="Where the sidecar profile baseline came from")
    desired_hash: Optional[str] = Field(None, description="Normalized desired profile/control hash")
    applied_hash: Optional[str] = Field(None, description="Normalized last-applied profile/control hash")
    local_hash: Optional[str] = Field(None, description="Normalized node-local profile/control hash")
    drift_state: Optional[str] = Field(None, description="Normalized sidecar drift state")
    profile_summary: Dict[str, Any] = Field(default_factory=dict, description="Safe compact profile summary")
    last_apply_result: Optional[str] = Field(None, description="Last sidecar reconcile/apply result")


class DroneGitSyncRuntimeStatus(BaseModel):
    """Compact post-sync runtime/reconcile summary from the node."""

    status: str = Field(..., description="Latest node-local git sync runtime status")
    summary: str = Field(..., description="Operator-facing post-sync summary")
    phase: str = Field("unknown", description="Current node-local git sync phase")
    phase_message: str = Field("", description="Current node-local git sync phase summary")
    last_run_at_ms: Optional[int] = Field(None, description="Last node-local git sync timestamp")
    updated_units: List[str] = Field(default_factory=list, description="Systemd units updated by the last node sync")
    service_reload_status: str = Field("unknown", description="Latest systemd unit reload outcome")
    service_reload_message: str = Field("", description="Systemd unit reload summary from the last node sync")
    deferred_unit_actions: List[str] = Field(default_factory=list, description="Unit apply actions deferred until next invocation, restart, or boot")
    coordinator_restart_scheduled: bool = Field(False, description="Whether the last sync scheduled a coordinator restart")
    connectivity_reconcile_status: str = Field("unknown", description="Latest connectivity reconcile result")
    mavlink_runtime_reconcile_status: str = Field("unknown", description="Latest MAVLink runtime reconcile result")
    mavsdk_runtime_status: str = Field("unknown", description="Latest mavsdk_server runtime artifact posture from node sync")
    requirements_update_status: str = Field("unknown", description="Latest Python requirements update result")
    recovery_action: str = Field("none", description="Latest git recovery action performed by node sync")
    recovery_backup_path: Optional[str] = Field(None, description="Backup path retained after clean reclone recovery")
    disk_available_status: str = Field("unknown", description="Disk availability posture captured during node sync")
    disk_free_kb: Optional[int] = Field(None, description="Free disk space in KiB at node sync time")


class DroneEnvRuntimeStatus(BaseModel):
    """Compact node-local MDS env posture without exposing values."""

    status_source: str = Field("unknown", description="How the node env posture was resolved")
    registry_version: int = Field(0, ge=0, description="Loaded MDS env registry version on the node")
    registry_hash: str = Field("", description="Loaded MDS env registry hash on the node")
    local_env_path: str = Field("", description="Node local env file path")
    local_env_present: bool = Field(False, description="Whether node local.env exists")
    node_identity_path: str = Field("", description="Node identity manifest path")
    node_identity_present: bool = Field(False, description="Whether node identity manifest exists")
    runtime_mode: str = Field("unknown", description="Resolved node runtime mode")
    runtime_mode_source: str = Field("unknown", description="Runtime mode source")
    hw_id: Optional[int] = Field(None, description="Resolved node hardware ID")
    hw_id_source: str = Field("unknown", description="Hardware ID source")
    configured_key_count: int = Field(0, ge=0, description="Registered keys configured in local.env")
    configured_node_key_count: int = Field(0, ge=0, description="Node-scoped keys configured in local.env")
    registered_node_key_count: int = Field(0, ge=0, description="Total node-scoped registry keys")
    unknown_keys: List[str] = Field(default_factory=list, description="Unregistered local.env keys")
    deprecated_keys: List[str] = Field(default_factory=list, description="Deprecated local.env keys")
    warnings: List[str] = Field(default_factory=list, description="Node env posture warnings")


class DroneGitStatus(BaseModel):
    """Git status for individual drone.

    Field names match the canonical drone API response (`GET /api/v1/git/status`)
    so the frontend can read them directly without remapping.
    """
    pos_id: int = Field(..., ge=1, description="Position ID")
    hw_id: str = Field(..., description="Hardware ID")
    ip: str = Field(..., description="Drone IP")

    # Git information (field names match drone API + frontend expectations)
    branch: str = Field(..., description="Current git branch")
    commit: str = Field(..., description="Latest commit hash")
    commit_message: Optional[str] = Field(None, description="Latest commit message")
    commit_date: Optional[str] = Field(None, description="Commit date (ISO format)")
    author_name: Optional[str] = Field(None, description="Commit author name")
    author_email: Optional[str] = Field(None, description="Commit author email")
    status: GitStatus = Field(..., description="Git sync status")

    # Synchronization
    in_sync_with_gcs: bool = Field(False, description="Whether the drone matches the current GCS revision and clean-worktree policy")
    reviewable: bool = Field(False, description="Presence qualifies this report for the fleet notice")
    maintenance_drift: bool = Field(False, description="A managed profile or runtime reports a confirmed discrepancy")
    commits_ahead: int = Field(0, ge=0, description="Commits ahead of origin")
    commits_behind: int = Field(0, ge=0, description="Commits behind origin")
    uncommitted_changes: List[str] = Field(default_factory=list, description="List of uncommitted file changes")
    repo_access_mode: str = Field("custom_or_unknown", description="Resolved node repository access posture")
    git_auth_health_status: str = Field("unknown", description="Resolved node git auth health status")
    git_auth_health_summary: Optional[str] = Field(None, description="Operator-facing node git auth health summary")
    git_auth_health_issues: List[str] = Field(default_factory=list, description="Operator-facing node git auth issues")
    mavlink_runtime: Optional["DroneMavlinkRuntimeStatus"] = Field(None, description="Node-local managed mavlink-anywhere posture")
    connectivity_runtime: Optional["DroneConnectivityRuntimeStatus"] = Field(None, description="Node-local connectivity backend posture")
    git_sync_runtime: Optional["DroneGitSyncRuntimeStatus"] = Field(None, description="Latest node-local sync/reconcile runtime summary")
    env_runtime: Optional["DroneEnvRuntimeStatus"] = Field(None, description="Node-local MDS env posture summary")

    # Timestamps
    last_check: int = Field(..., description="Last status check timestamp (Unix ms)")
    last_sync: Optional[int] = Field(None, description="Last successful sync timestamp (Unix ms)")


class GitStatusResponse(BaseModel):
    """Response for the unified GCS git-status resource."""
    git_status: Dict[str, DroneGitStatus] = Field(..., description="Git status by pos_id")
    total_drones: int = Field(..., ge=0, description="Total drones")
    synced_count: int = Field(..., ge=0, description="Drones fully synced")
    needs_sync_count: int = Field(..., ge=0, description="Drones needing sync")
    unknown_count: int = Field(0, ge=0, description="Online drones whose software revision is unconfirmed")
    maintenance_count: int = Field(0, ge=0, description="Reviewable aircraft with runtime or profile drift")
    attention_count: int = Field(0, ge=0, description="Distinct reviewable aircraft with revision or maintenance attention")
    branch_only_count: int = Field(0, ge=0, description="Reviewable aircraft with a clean matching commit on a different branch")
    gcs_status: Optional[Dict[str, Any]] = Field(None, description="GCS repository git status")
    sync_in_progress: bool = Field(False, description="Whether a sync operation is currently running")
    timestamp: int = Field(..., description="Server timestamp (Unix ms)")


class GitStatusSnapshotResponse(GitStatusResponse, ObservationSnapshotMetadata):
    """Opt-in versioned HTTP view of the shared software publication."""


class FleetGitSyncApplyResponse(BaseModel):
    """Response for a GCS-managed git sync operation."""
    success: bool = Field(..., description="Sync operation status")
    message: str = Field(..., description="Status message")
    synced_drones: List[int] = Field(..., description="Successfully synced drone IDs")
    failed_drones: List[int] = Field(..., description="Failed drone IDs")
    total_attempted: int = Field(..., ge=0, description="Total sync attempts")
    target_branch: Optional[str] = Field(None, description="Branch the drones were asked to match")
    target_commit: Optional[str] = Field(None, description="Commit the drones were verified against")


# ============================================================================
# Swarm Trajectory Schemas
# ============================================================================

class TrajectoryPoint(BaseModel):
    """Single trajectory waypoint"""
    t: float = Field(..., ge=0, description="Time (seconds)")
    x: float = Field(..., description="X coordinate (meters)")
    y: float = Field(..., description="Y coordinate (meters)")
    z: float = Field(..., ge=0, description="Z coordinate (meters)")
    yaw: Optional[float] = Field(0.0, description="Yaw angle (degrees)")


class DroneTrajectory(BaseModel):
    """Complete trajectory for one drone"""
    pos_id: int = Field(..., ge=1, description="Position ID")
    hw_id: Optional[str] = Field(None, description="Hardware ID")
    waypoints: List[TrajectoryPoint] = Field(..., min_length=1, description="Trajectory waypoints")
    total_duration: float = Field(..., ge=0, description="Total trajectory duration (s)")


class SwarmTrajectory(BaseModel):
    """Complete swarm trajectory"""
    show_name: str = Field(..., min_length=1, description="Show/trajectory name")
    drones: List[DroneTrajectory] = Field(..., min_length=1, description="Trajectories for all drones")
    total_drones: int = Field(..., ge=1, description="Total number of drones")
    max_duration: float = Field(..., ge=0, description="Maximum trajectory duration (s)")
    created_at: Optional[int] = Field(None, description="Creation timestamp (Unix ms)")


class SwarmTrajectoryLeaderListResponse(BaseModel):
    """Response for GET /api/v1/swarm-trajectories/leaders."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    leaders: List[int] = Field(default_factory=list, description="Current top-level leader drone IDs")
    hierarchies: Dict[str, int] = Field(
        default_factory=dict,
        description="Follower counts keyed by leader drone ID",
    )
    follower_details: Dict[str, List[int]] = Field(
        default_factory=dict,
        description="Follower drone IDs keyed by leader drone ID",
    )
    uploaded_leaders: List[int] = Field(default_factory=list, description="Leader IDs with uploaded CSV inputs")
    simulation_mode: bool = Field(False, description="Whether the system is running in SITL mode")

    @field_validator("hierarchies", "follower_details", mode="before")
    @classmethod
    def _normalize_swarm_mapping_keys(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {str(key): payload for key, payload in value.items()}
        return value


class SwarmTrajectoryUploadResponse(BaseModel):
    """Response for POST /api/v1/swarm-trajectories/upload/{leader_id}."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    message: str = Field(..., description="Operator-facing upload summary")
    filepath: str = Field(..., description="Saved raw CSV path relative to the active runtime filesystem")


class SwarmTrajectoryProcessRequest(BaseModel):
    """Optional processing controls for POST /api/v1/swarm-trajectories/process."""

    model_config = ConfigDict(extra='forbid')

    force_clear: bool = Field(False, description="Regenerate all paths without auto-reloading; preserve the previous package until publication")
    auto_reload: bool = Field(True, description="Auto-include unchanged leader uploads from the active workspace")


class SwarmTrajectoryProcessingJobState(str, Enum):
    """Long-running Swarm Trajectory processing job states."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"


class SwarmTrajectoryIssue(BaseModel):
    """Machine-readable Swarm Trajectory validation issue."""

    code: str = Field(..., description="Stable issue code")
    message: str = Field(..., description="Operator-facing issue summary")
    severity: Literal["blocker", "warning", "advisory"] = Field(..., description="Issue severity")
    drone_id: Optional[int] = Field(None, ge=1, description="Related drone ID when applicable")
    leader_id: Optional[int] = Field(None, ge=1, description="Related cluster leader ID when applicable")
    details: Optional[Dict[str, Any]] = Field(None, description="Optional machine-readable issue details")


class SwarmTrajectoryValidationResponse(BaseModel):
    """Validation/readiness response for processed Swarm Trajectory packages."""

    success: Literal[True] = Field(True, description="Always true for successful validation responses")
    ready: bool = Field(..., description="Whether the current processed package is ready for commit/transfer review")
    state: str = Field(..., description="High-level workspace readiness state")
    blockers: List[SwarmTrajectoryIssue] = Field(default_factory=list, description="Blocking issues")
    warnings: List[SwarmTrajectoryIssue] = Field(default_factory=list, description="Warnings requiring operator review")
    advisories: List[SwarmTrajectoryIssue] = Field(default_factory=list, description="Non-blocking advisories")
    processed_drone_ids: List[int] = Field(default_factory=list, description="Drones with processed trajectory outputs")
    expected_drone_ids: List[int] = Field(default_factory=list, description="Drones expected by current swarm configuration")
    missing_drone_ids: List[int] = Field(default_factory=list, description="Expected drones missing processed outputs")
    cluster_summary: Optional[Dict[str, Any]] = Field(None, description="Cluster readiness summary")
    package_stats: Optional[Dict[str, Any]] = Field(None, description="Aggregate processed package stats")


class SwarmTrajectoryPreviewPoint(BaseModel):
    """Downsampled processed trajectory point for map/3D preview."""

    sequence: int = Field(..., ge=0, description="Point sequence in the downsampled preview")
    time_s: Optional[float] = Field(None, ge=0, description="Mission time at this point")
    lat: Optional[float] = Field(None, ge=-90, le=90, description="Latitude when global coordinates are available")
    lng: Optional[float] = Field(None, ge=-180, le=180, description="Longitude when global coordinates are available")
    alt_msl: Optional[float] = Field(None, description="Altitude MSL")
    yaw_deg: Optional[float] = Field(None, description="Yaw/heading in degrees")


class SwarmTrajectoryPreviewDrone(BaseModel):
    """Visualization-ready processed trajectory for one drone."""

    drone_id: int = Field(..., ge=1, description="Drone ID")
    role: Literal["leader", "follower", "unknown"] = Field(..., description="Role in current swarm graph")
    top_leader_id: Optional[int] = Field(None, ge=1, description="Top-level cluster leader ID")
    direct_leader_id: Optional[int] = Field(None, ge=1, description="Direct follow target when this is a follower")
    point_count: int = Field(..., ge=0, description="Full processed CSV row count")
    preview_point_count: int = Field(..., ge=0, description="Returned downsampled point count")
    global_coordinates_available: bool = Field(..., description="Whether lat/lng columns are present and usable")
    points: List[SwarmTrajectoryPreviewPoint] = Field(default_factory=list, description="Downsampled preview points")
    warnings: List[str] = Field(default_factory=list, description="Drone-specific preview warnings")
    package_stats: Optional[Dict[str, Any]] = Field(None, description="Per-drone package stats")


class SwarmTrajectoryPreviewCluster(BaseModel):
    """Visualization grouping for one leader/follower cluster."""

    leader_id: int = Field(..., ge=1, description="Cluster leader ID")
    drone_ids: List[int] = Field(default_factory=list, description="Processed drones in this preview cluster")
    expected_drone_ids: List[int] = Field(default_factory=list, description="Expected drones in this cluster")
    ready: bool = Field(..., description="Whether this cluster is fully processed")
    state: str = Field(..., description="Cluster readiness state")
    issues: List[str] = Field(default_factory=list, description="Cluster issues")
    advisories: List[str] = Field(default_factory=list, description="Cluster advisories")


class SwarmTrajectoryPreviewResponse(BaseModel):
    """Processed package preview for map/3D visualization."""

    success: Literal[True] = Field(True, description="Always true for successful preview responses")
    generated_at: str = Field(..., description="Preview generation timestamp")
    drones: List[SwarmTrajectoryPreviewDrone] = Field(default_factory=list, description="Per-drone preview paths")
    clusters: List[SwarmTrajectoryPreviewCluster] = Field(default_factory=list, description="Cluster preview groups")
    summary: Dict[str, Any] = Field(default_factory=dict, description="Workspace and package summary")
    blockers: List[SwarmTrajectoryIssue] = Field(default_factory=list, description="Blocking validation issues")
    warnings: List[SwarmTrajectoryIssue] = Field(default_factory=list, description="Warnings requiring operator review")
    advisories: List[SwarmTrajectoryIssue] = Field(default_factory=list, description="Non-blocking advisories")


class SwarmTrajectoryElevationPoint(BaseModel):
    """Coordinate requested for Swarm Trajectory terrain context."""

    id: Optional[str] = Field(None, max_length=80, description="Caller-supplied point ID")
    lat: float = Field(..., ge=-90, le=90, description="Latitude")
    lng: float = Field(..., ge=-180, le=180, description="Longitude")


class SwarmTrajectoryElevationBatchRequest(BaseModel):
    """Batch terrain/elevation lookup request."""

    model_config = ConfigDict(extra='forbid')

    points: List[SwarmTrajectoryElevationPoint] = Field(..., min_length=1, max_length=500)


class SwarmTrajectoryElevationResult(BaseModel):
    """Per-point terrain/elevation lookup result."""

    id: Optional[str] = Field(None, description="Caller-supplied point ID")
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)
    elevation_m: Optional[float] = Field(None, description="Resolved ground elevation MSL")
    status: Literal["ok", "unavailable"] = Field(..., description="Lookup status")
    source: str = Field(..., description="Elevation provider/source")
    provider: Optional[str] = Field(None, description="Normalized backend terrain provider")
    confidence: Optional[str] = Field(None, description="Provider confidence or quality hint")
    message: Optional[str] = Field(None, description="Operator-facing provider status")
    sample_time: Optional[Any] = Field(None, description="Provider sample timestamp when available")


class SwarmTrajectoryElevationBatchResponse(BaseModel):
    """Batch terrain/elevation lookup response with explicit unavailable state."""

    success: Literal[True] = Field(True, description="Always true for successful batch responses")
    results: List[SwarmTrajectoryElevationResult] = Field(default_factory=list)
    summary: Dict[str, Any] = Field(default_factory=dict, description="Lookup summary")


class SwarmTrajectoryProcessingJobResponse(BaseModel):
    """Long-running processing job state for Swarm Trajectory."""

    job_id: str = Field(..., description="Processing job ID")
    status: SwarmTrajectoryProcessingJobState = Field(..., description="Current job state")
    phase: str = Field(..., description="Current processing phase")
    progress_percent: Optional[int] = Field(None, ge=0, le=100, description="Measured progress, or null when indeterminate")
    message: Optional[str] = Field(None, description="Operator-facing job status")
    result: Optional[Dict[str, Any]] = Field(None, description="Process result when succeeded")
    error_code: Optional[str] = Field(None, description="Stable failure code")
    error_message: Optional[str] = Field(None, description="Operator-facing failure detail")
    cancel_requested: bool = Field(False, description="Whether cancellation has been requested")
    created_at: float = Field(..., description="Job creation time (Unix epoch)")
    updated_at: float = Field(..., description="Last update time (Unix epoch)")
    started_at: Optional[float] = Field(None, description="Job start time (Unix epoch)")
    completed_at: Optional[float] = Field(None, description="Terminal time (Unix epoch)")


class SwarmTrajectoryCommitRequest(BaseModel):
    """Optional git commit metadata for POST /api/v1/swarm-trajectories/commit."""

    model_config = ConfigDict(extra='forbid')

    message: Optional[str] = Field(None, min_length=1, description="Optional git commit message override")

    @field_validator("message", mode="before")
    @classmethod
    def _normalize_commit_message(cls, value: Any) -> Any:
        if value in (None, ""):
            return None
        normalized = str(value).strip()
        return normalized or None


class SwarmTrajectoryProcessingChanges(BaseModel):
    """Change-detection details from the current workspace session."""

    has_previous_session: bool = Field(..., description="Whether the workspace has a prior processed session record")
    swarm_structure_changed: bool = Field(..., description="Whether swarm relationships changed since last process")
    parameters_changed: bool = Field(..., description="Whether trajectory processing parameters changed")
    trajectory_files_changed: bool = Field(..., description="Whether uploaded leader CSV contents changed")
    processed_outputs_changed: bool = Field(False, description="Whether generated CSV identity changed or was never verified")
    new_uploads: List[int] = Field(default_factory=list, description="Leader IDs newly uploaded since last process")
    missing_uploads: List[int] = Field(default_factory=list, description="Leader IDs removed since last process")
    leader_structure_changed: bool = Field(..., description="Whether leader coverage changed in a way that invalidates outputs")
    requires_full_reprocess: bool = Field(..., description="Whether the workspace requires a full reprocess")
    safe_to_incremental: bool = Field(..., description="Whether incremental processing is considered safe")


class SwarmTrajectoryProcessingRecommendation(BaseModel):
    """Operator-facing processing recommendation for the active workspace."""

    action: str = Field(..., description="Recommended processing action identifier")
    message: str = Field(..., description="Short operator-facing recommendation summary")
    details: List[str] = Field(default_factory=list, description="Detailed recommendation bullets")
    requires_confirmation: bool = Field(False, description="Whether the operator should explicitly confirm before proceeding")
    uploaded_count: int = Field(0, ge=0, description="Count of currently uploaded leader CSV files")
    changes: SwarmTrajectoryProcessingChanges = Field(..., description="Detected workspace changes behind this recommendation")
    expected_top_leaders: List[int] = Field(default_factory=list, description="Leader IDs required by the current swarm configuration")
    uploaded_leaders: List[int] = Field(default_factory=list, description="Leader IDs currently uploaded in the workspace")
    missing_uploaded_leaders: List[int] = Field(default_factory=list, description="Expected leaders still missing uploads")
    orphan_uploaded_leaders: List[int] = Field(default_factory=list, description="Uploaded leaders no longer present in the swarm configuration")


class SwarmTrajectoryRecommendationResponse(BaseModel):
    """Response for GET /api/v1/swarm-trajectories/recommendation."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    recommendation: SwarmTrajectoryProcessingRecommendation = Field(..., description="Current processing recommendation")


class SwarmTrajectoryDronePackageStats(BaseModel):
    """Per-drone processed package timing and altitude stats."""

    drone_id: int = Field(..., ge=1, description="Drone ID")
    route_entry_time_s: Optional[float] = Field(None, ge=0, description="First route-entry timestamp in seconds")
    mission_clock_s: Optional[float] = Field(None, ge=0, description="Mission completion timestamp in seconds")
    route_motion_time_s: Optional[float] = Field(None, ge=0, description="Time between route entry and completion")
    max_altitude_msl_m: Optional[float] = Field(None, description="Maximum altitude above MSL in meters")
    min_altitude_msl_m: Optional[float] = Field(None, description="Minimum altitude above MSL in meters")
    altitude_window_m: Optional[float] = Field(None, ge=0, description="Altitude envelope across the package")


class SwarmTrajectoryPackageStats(BaseModel):
    """Aggregate timing and altitude stats for a processed package."""

    available: bool = Field(..., description="Whether processed package stats are currently available")
    drone_count: int = Field(..., ge=0, description="Number of drones contributing to this package summary")
    drone_ids: List[int] = Field(default_factory=list, description="Drone IDs included in the package summary")
    route_entry_time_s: Optional[float] = Field(None, ge=0, description="Earliest route-entry timestamp in seconds")
    mission_clock_s: Optional[float] = Field(None, ge=0, description="Latest mission completion timestamp in seconds")
    route_motion_time_s: Optional[float] = Field(None, ge=0, description="Envelope duration between entry and completion")
    max_altitude_msl_m: Optional[float] = Field(None, description="Maximum altitude above MSL in meters")
    min_altitude_msl_m: Optional[float] = Field(None, description="Minimum altitude above MSL in meters")
    altitude_window_m: Optional[float] = Field(None, ge=0, description="Altitude envelope across the package")


class SwarmTrajectoryClusterSummary(BaseModel):
    """Readiness summary for all swarm clusters in the active workspace."""

    cluster_count: int = Field(..., ge=0, description="Number of top-level leader clusters in the swarm")
    ready_cluster_count: int = Field(..., ge=0, description="Clusters fully ready for launch packaging")
    needs_processing_cluster_count: int = Field(..., ge=0, description="Clusters waiting for processed outputs")
    missing_upload_cluster_count: int = Field(..., ge=0, description="Clusters missing required leader uploads")
    partial_output_cluster_count: int = Field(..., ge=0, description="Clusters with incomplete processed outputs")
    processed_cluster_count: int = Field(..., ge=0, description="Clusters with a processed leader output")
    all_clusters_ready: bool = Field(..., description="Whether every cluster is fully ready")
    overall_state: str = Field(..., description="High-level readiness state for the full workspace")


class SwarmTrajectoryClusterStatus(BaseModel):
    """Per-cluster readiness and artifact state for the active workspace."""

    leader_id: int = Field(..., ge=1, description="Top-level leader drone ID")
    follower_ids: List[int] = Field(default_factory=list, description="Follower drone IDs in this cluster")
    follower_count: int = Field(..., ge=0, description="Number of followers in this cluster")
    expected_drone_count: int = Field(..., ge=1, description="Expected total drones for the cluster")
    processed_drone_count: int = Field(..., ge=0, description="Processed drones currently available for the cluster")
    leader_uploaded: bool = Field(..., description="Whether the leader CSV upload is present")
    leader_processed: bool = Field(..., description="Whether the leader output was successfully processed")
    processed_follower_ids: List[int] = Field(default_factory=list, description="Follower drone IDs with processed outputs")
    missing_follower_ids: List[int] = Field(default_factory=list, description="Follower drone IDs still missing outputs")
    leader_plot_available: bool = Field(..., description="Whether the individual leader plot exists")
    cluster_plot_available: bool = Field(..., description="Whether the aggregate cluster plot exists")
    package_stats: SwarmTrajectoryPackageStats = Field(..., description="Processed package statistics scoped to this cluster")
    ready: bool = Field(..., description="Whether this cluster is fully ready")
    state: str = Field(..., description="Cluster readiness state identifier")
    issues: List[str] = Field(default_factory=list, description="Blocking issues for the cluster")
    advisories: List[str] = Field(default_factory=list, description="Non-blocking operator advisories for the cluster")


class SwarmTrajectorySessionStatus(BaseModel):
    """Saved processing-session metadata for the active workspace."""

    exists: bool = Field(..., description="Whether a processing session exists")
    session_id: Optional[str] = Field(None, description="Current processing session identifier")
    timestamp: Optional[str] = Field(None, description="ISO-8601 timestamp when the current session was created")
    processed_leaders: List[int] = Field(default_factory=list, description="Leader IDs included in the current session")
    total_drones: int = Field(0, ge=0, description="Total drones processed in the current session")


class SwarmTrajectoryStatusPayload(BaseModel):
    """Current Swarm Trajectory workspace state and readiness envelope."""

    raw_trajectories: int = Field(..., ge=0, description="Raw leader CSV file count")
    processed_trajectories: int = Field(..., ge=0, description="Processed per-drone CSV file count")
    generated_plots: int = Field(..., ge=0, description="Generated plot image count")
    raw_leaders: List[int] = Field(default_factory=list, description="Leader IDs with uploaded raw CSV files")
    processed_drones: List[int] = Field(default_factory=list, description="Drone IDs with processed outputs")
    processed_leaders: List[int] = Field(default_factory=list, description="Leader IDs with processed outputs")
    processed_followers: List[int] = Field(default_factory=list, description="Follower IDs with processed outputs")
    unassigned_processed_drones: List[int] = Field(default_factory=list,
        description="Retained output IDs absent from this mission formation; not fleet membership")
    follow_map: Dict[str, int] = Field(default_factory=dict, description="Current follow assignments keyed by drone ID")
    leader_count: int = Field(..., ge=0, description="Processed leader count")
    follower_count: int = Field(..., ge=0, description="Processed follower count")
    package_stats: SwarmTrajectoryPackageStats = Field(..., description="Aggregate package timing and altitude stats")
    package_drone_stats: Dict[str, SwarmTrajectoryDronePackageStats] = Field(
        default_factory=dict,
        description="Per-drone processed package stats keyed by drone ID",
    )
    has_results: bool = Field(..., description="Whether processed outputs are currently available")
    plots_available: bool = Field(..., description="Whether any processed plots are currently available")
    expected_top_leaders: List[int] = Field(default_factory=list, description="Leader IDs expected by the current swarm configuration")
    uploaded_leaders: List[int] = Field(default_factory=list, description="Leader IDs currently uploaded")
    missing_uploaded_leaders: List[int] = Field(default_factory=list, description="Expected leaders still missing uploads")
    orphan_uploaded_leaders: List[int] = Field(default_factory=list, description="Uploaded leaders no longer present in the swarm configuration")
    clusters: List[SwarmTrajectoryClusterStatus] = Field(default_factory=list, description="Per-cluster readiness state")
    cluster_summary: SwarmTrajectoryClusterSummary = Field(..., description="Workspace-wide cluster readiness summary")
    session: SwarmTrajectorySessionStatus = Field(..., description="Saved processing session metadata")
    session_changes: SwarmTrajectoryProcessingChanges = Field(..., description="Detected workspace changes relative to the saved session")
    processing_recommendation: SwarmTrajectoryProcessingRecommendation = Field(..., description="Operator-facing processing recommendation")

    @field_validator("follow_map", "package_drone_stats", mode="before")
    @classmethod
    def _normalize_status_mapping_keys(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {str(key): payload for key, payload in value.items()}
        return value


class SwarmTrajectoryStatusResponse(BaseModel):
    """Response for GET /api/v1/swarm-trajectories/status."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    status: SwarmTrajectoryStatusPayload = Field(..., description="Current workspace state")
    folders: Dict[str, str] = Field(default_factory=dict, description="Active raw/processed/plot workspace paths")


class SwarmTrajectoryWorkspaceResponse(BaseModel):
    status: SwarmTrajectoryStatusPayload
    validation: SwarmTrajectoryValidationResponse
    formation: TrajectoryFormationResponse
    launch_identity: Optional[SwarmTrajectoryPackage] = None
    preview: SwarmTrajectoryPreviewResponse
    simulation_mode: bool
    timestamp: int


class SwarmTrajectoryProcessingStatistics(BaseModel):
    """Processing totals from a successful reprocess run."""

    leaders: int = Field(..., ge=0, description="Number of leaders processed")
    followers: int = Field(..., ge=0, description="Number of followers processed")
    errors: int = Field(..., ge=0, description="Number of drones skipped due to processing errors")


class SwarmTrajectoryProcessResponse(BaseModel):
    """Response for POST /api/v1/swarm-trajectories/process."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    outcome: Literal["success", "partial"] = Field(..., description="Overall processing outcome")
    message: str = Field(..., description="Operator-facing processing summary")
    processed_drones: int = Field(..., ge=0, description="Number of drones processed into the output package")
    processed_drone_list: List[int] = Field(default_factory=list, description="Drone IDs included in the processed package")
    expected_drone_list: List[int] = Field(default_factory=list, description="Drone IDs expected by the current swarm configuration")
    skipped_drone_ids: List[int] = Field(default_factory=list, description="Drone IDs still missing outputs after processing")
    statistics: SwarmTrajectoryProcessingStatistics = Field(..., description="Processing totals")
    session_id: Optional[str] = Field(None, description="Saved processing session identifier")
    recommendation: SwarmTrajectoryProcessingRecommendation = Field(..., description="Recommendation snapshot captured at processing time")
    processed_leaders: List[int] = Field(default_factory=list, description="Leader IDs included in the processed package")
    missing_leaders: List[int] = Field(default_factory=list, description="Expected leaders still missing raw uploads")
    auto_reloaded: List[int] = Field(default_factory=list, description="Leader IDs auto-reloaded from the current workspace")
    ignored_leaders: List[int] = Field(default_factory=list, description="Uploaded leader IDs ignored because they are no longer valid top leaders")


class SwarmTrajectoryPolicyAltitude(BaseModel):
    """Altitude policy envelope for Swarm Trajectory planning."""

    default_msl: float = Field(..., description="Default altitude above mean sea level")
    default_target_agl: float = Field(..., description="Default target altitude above ground level")
    min_msl: float = Field(..., description="Minimum allowed altitude above mean sea level")
    max_msl: float = Field(..., description="Maximum allowed altitude above mean sea level")


class SwarmTrajectoryPolicySpeed(BaseModel):
    """Speed policy envelope for Swarm Trajectory planning."""

    default_preferred: float = Field(..., description="Default preferred route speed")
    min_preferred: float = Field(..., description="Minimum preferred route speed")
    optimal_max: float = Field(..., description="Preferred upper bound for routine authoring")
    absolute_max: float = Field(..., description="Hard speed ceiling")


class SwarmTrajectoryPolicyTiming(BaseModel):
    """Timing policy envelope for Swarm Trajectory planning."""

    default_route_entry_delay_s: float = Field(..., description="Default delay before route entry")
    default_fallback_leg_duration_s: float = Field(..., description="Fallback leg duration used when explicit timing is unavailable")
    derived_time_step_s: float = Field(..., description="Derived waypoint interpolation time step")


class SwarmTrajectoryPolicyTerrain(BaseModel):
    """Terrain clearance policy envelope for Swarm Trajectory planning."""

    min_safe_clearance_m: float = Field(..., description="Minimum allowed terrain clearance")
    default_safe_clearance_m: float = Field(..., description="Default terrain clearance target")


class SwarmTrajectoryPolicyPayload(BaseModel):
    """Operator-facing planning envelope sourced from Params."""

    altitude: SwarmTrajectoryPolicyAltitude = Field(..., description="Altitude planning policy")
    speed: SwarmTrajectoryPolicySpeed = Field(..., description="Speed planning policy")
    timing: SwarmTrajectoryPolicyTiming = Field(..., description="Timing planning policy")
    terrain: SwarmTrajectoryPolicyTerrain = Field(..., description="Terrain planning policy")


class SwarmTrajectoryPolicyResponse(BaseModel):
    """Response for GET /api/v1/swarm-trajectories/policy."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    policy: SwarmTrajectoryPolicyPayload = Field(..., description="Current planning envelope")


class SwarmTrajectoryClearProcessedResponse(BaseModel):
    """Response for POST /api/v1/swarm-trajectories/clear-processed."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    cleared_items: List[str] = Field(default_factory=list, description="Processed outputs and plots removed by the clear operation")
    message: str = Field(..., description="Operator-facing clear summary")


class SwarmTrajectoryClearAllResponse(BaseModel):
    """Response for POST /api/v1/swarm-trajectories/clear."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    message: str = Field(..., description="Operator-facing clear summary")
    cleared_directories: List[str] = Field(default_factory=list, description="Workspace artifacts removed by the clear operation")


class SwarmTrajectoryRemoveLeaderResponse(BaseModel):
    """Response for DELETE /api/v1/swarm-trajectories/remove/{leader_id}."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    message: str = Field(..., description="Operator-facing removal summary")
    removed_files: List[str] = Field(default_factory=list, description="Raw and derived files removed for the leader cluster")
    files_removed: int = Field(..., ge=0, description="Count of removed files")


class SwarmTrajectoryClearLeaderResponse(BaseModel):
    """Response for POST /api/v1/swarm-trajectories/clear-leader/{leader_id}."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    message: str = Field(..., description="Operator-facing clear summary")
    removed_files: List[str] = Field(default_factory=list, description="Files removed for the cleared leader cluster")


class SwarmTrajectoryClearDroneResponse(BaseModel):
    """Response for POST /api/v1/swarm-trajectories/clear-drone/{drone_id}."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    message: str = Field(..., description="Operator-facing clear summary")
    removed_files: List[str] = Field(default_factory=list, description="Follower files removed by the clear operation")


class SwarmTrajectoryCommitResponse(BaseModel):
    """Response for POST /api/v1/swarm-trajectories/commit."""

    success: Literal[True] = Field(True, description="Always true for successful responses")
    message: str = Field(..., description="Operator-facing git commit summary")
    git_info: Optional[Dict[str, Any]] = Field(None, description="Git commit and push result details")


# ============================================================================
# Show Control Schemas
# ============================================================================

class ShowImportRequest(BaseModel):
    """Request metadata for POST /api/v1/shows/skybrush/import"""
    show_name: str = Field(..., min_length=1, description="Show name")
    overwrite: bool = Field(False, description="Overwrite existing show")


class ShowImportResponse(BaseModel):
    """Response for POST /api/v1/shows/skybrush/import"""
    success: bool = Field(..., description="Import success status")
    message: str = Field(..., description="Status message")
    show_name: str = Field(..., description="Imported show name")
    files_processed: int = Field(..., ge=0, description="Number of files processed")
    drones_configured: int = Field(..., ge=0, description="Number of drones configured")
    raw_files_found: int = Field(0, ge=0, description="Number of raw CSV files found in the uploaded archive")
    plots_generated: int = Field(0, ge=0, description="Number of generated plot images")
    warnings: List[str] = Field(default_factory=list, description="Non-fatal warnings raised during import")
    next_steps: List[str] = Field(default_factory=list, description="Operator follow-up actions after import")
    git_info: Optional[Dict[str, Any]] = Field(None, description="Legacy field. Show imports return null.")
    project_id: Optional[str] = None
    show_revision: Optional[int] = None
    workspace_generation: Optional[int] = None
    operational_adoption: Optional[bool] = None


class ShowDeploymentRequest(BaseModel):
    """Optional deployment metadata for POST /api/v1/shows/skybrush/deployments."""
    model_config = ConfigDict(extra='forbid')

    message: Optional[str] = Field(None, min_length=1, description="Optional git commit message override")

    @field_validator("message", mode="before")
    @classmethod
    def _normalize_show_deployment_message(cls, value):
        if value in (None, ""):
            return None
        normalized = str(value).strip()
        return normalized or None


class ShowDeploymentResponse(BaseModel):
    """Response for POST /api/v1/shows/skybrush/deployments."""
    success: bool = Field(..., description="Deployment success status")
    message: str = Field(..., description="Operator-facing deployment result")
    git_info: Optional[Dict[str, Any]] = Field(None, description="Git commit/push result")


class CustomShowPathMetrics(BaseModel):
    path_count: Optional[Literal[1]] = Field(None, description="One shared trajectory in the CSV")
    elapsed_duration_sec: Optional[float] = Field(None, ge=0, description="Time from first to last sample in seconds")
    max_height_above_start_m: Optional[float] = Field(None, ge=0, description="Peak rise above the first sample in meters")
    max_distance_from_start_m: Optional[float] = Field(None, ge=0, description="Peak three-dimensional displacement from the first sample in meters")
    max_speed_m_s: Optional[float] = Field(None, ge=0, description="Peak magnitude of the provided velocity vectors in meters per second")


class CustomShowInfoResponse(CustomShowPathMetrics):
    """Response for GET /api/v1/shows/custom"""
    exists: bool = Field(..., description="Whether an active custom CSV exists")
    filename: str = Field(..., description="Active custom CSV filename")
    sha256: Optional[str] = Field(None, description="GCS CSV review fingerprint; not drone-side execution binding")
    row_count: int = Field(..., ge=0, description="Number of trajectory rows")
    duration_sec: float = Field(..., ge=0, description="Legacy final CSV timestamp in seconds")
    max_altitude: float = Field(..., ge=0, description="Legacy peak height above the CSV frame origin in meters")
    preview_exists: bool = Field(..., description="Whether a preview image has been generated")
    preview_regeneration_available: Optional[bool] = Field(None, description="False for a pinned GCS copy with saved previews")
    preview_themes: Dict[str, bool] = Field(default_factory=dict, description="Available light/dark preview variants")
    execution_mode: str = Field(..., description="Execution mode summary")
    required_columns: List[str] = Field(default_factory=list, description="Required CSV protocol columns")


class CustomShowProjectFields(BaseModel):
    source: Optional[Literal["station", "project"]] = None
    project_id: Optional[str] = None
    workspace_generation: Optional[int] = None
    show_revision: Optional[int] = None
    operational_adoption: Optional[Literal[False]] = None


class CustomShowDesignInfoResponse(CustomShowInfoResponse, CustomShowProjectFields):
    """Current Custom Show design, including an empty project review."""
    source: Literal["station", "project"]
    filename: Optional[str] = Field(None, description="Saved CSV filename when a show exists")


class CustomShowPreviewResponse(BaseModel):
    """Image-only regeneration result; no change to flight CSV identity."""
    success: bool
    preview_generated: bool
    preview_themes: Dict[str, bool]


class CustomShowImportResponse(CustomShowPathMetrics, CustomShowProjectFields):
    """Response for POST /api/v1/shows/custom/import"""
    success: bool = Field(..., description="Import success status")
    message: str = Field(..., description="Status message")
    filename: str = Field(..., description="Uploaded source filename")
    stored_as: Optional[str] = Field(None, description="Active filename for a station-file import")
    sha256: Optional[str] = Field(None, description="Original CSV fingerprint for a project show")
    row_count: int = Field(..., ge=0, description="Number of validated trajectory rows")
    duration_sec: float = Field(..., ge=0, description="Legacy final CSV timestamp in seconds")
    max_altitude: float = Field(..., ge=0, description="Legacy peak height above the CSV frame origin in meters")
    preview_generated: bool = Field(..., description="Whether the preview image was regenerated")
    warnings: List[str] = Field(default_factory=list, description="Non-fatal warnings raised during import")
    next_steps: List[str] = Field(default_factory=list, description="Operator follow-up actions after import")
    git_info: Optional[Dict[str, Any]] = Field(None, description="Legacy field. Show imports return null.")


class CommandRequest(BaseModel):
    """Request schema for commands (used internally, not directly exposed)"""
    command: str = Field(..., min_length=1, description="Command to send")
    drone_ids: Optional[List[int]] = Field(None, description="Target drone IDs (all if empty)")
    params: Optional[Dict[str, Any]] = Field(None, description="Command parameters")


class CommandResponse(BaseModel):
    """Response for POST /api/v1/commands (GCS endpoint for command submission)"""
    success: bool = Field(..., description="Command sent status")
    message: str = Field(..., description="Status message")
    command: str = Field(..., description="Command that was sent")
    target_drones: List[int] = Field(..., description="Targeted drone IDs")
    sent_count: int = Field(..., ge=0, description="Successfully sent count")


# ============================================================================
# Origin & GPS Schemas
# ============================================================================

class ManualOriginRequest(BaseModel):
    """Persist an operator-entered formation origin."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    method: Literal["manual"] = Field(..., description="Manual origin workflow discriminator")
    lat: float = Field(..., ge=-90, le=90, description="Origin latitude")
    lon: float = Field(..., ge=-180, le=180, description="Origin longitude")
    alt: float = Field(0.0, description="Origin altitude (m MSL)")


class DroneReferenceOriginRequest(BaseModel):
    """Atomically derive and persist origin from one live drone reference."""

    model_config = ConfigDict(extra="forbid")

    method: Literal["drone_reference"] = Field(..., description="Live-drone origin workflow discriminator")
    hw_id: str = Field(..., min_length=1, description="Configured drone hardware identity")


OriginRequest = Union[ManualOriginRequest, DroneReferenceOriginRequest]


class OriginComputeRequest(BaseModel):
    """Request a server-authoritative live-drone origin preview."""

    model_config = ConfigDict(extra="forbid")

    hw_id: str = Field(..., min_length=1, description="Configured drone hardware identity")
    station_show_mode: Literal["sitl", "real"] | None = Field(
        default=None, description="Capture from the installed station show in this mode"
    )


class OriginShowSlots(BaseModel):
    """Usable launch rows in this station's currently installed show."""
    mode: Literal["sitl", "real"]
    position_ids: list[int]


class OriginCandidate(BaseModel):
    """Candidate formation origin derived from a reference snapshot."""

    model_config = ConfigDict(allow_inf_nan=False)

    lat: float = Field(..., ge=-90, le=90)
    lon: float = Field(..., ge=-180, le=180)
    alt: float = Field(..., description="Absolute altitude (m MSL)")
    source: Literal["drone_global_position_msl"]


class OriginReferenceEvidence(BaseModel):
    """Exact live position evidence used for an origin computation."""

    model_config = ConfigDict(allow_inf_nan=False)

    hw_id: str
    pos_id: int = Field(..., ge=1)
    latitude: float = Field(..., ge=-90, le=90)
    longitude: float = Field(..., ge=-180, le=180)
    altitude_msl: float
    position_source: Literal["global_position_int"]
    position_timestamp_ms: int = Field(..., ge=1)
    position_age_ms: int = Field(..., ge=0)
    gps_fix_type: int = Field(..., ge=3, le=6)


class OriginIntendedOffset(BaseModel):
    """Configured show-slot offset used to recover the formation origin."""

    model_config = ConfigDict(allow_inf_nan=False)

    north_m: float
    east_m: float


class OriginComputeResponse(BaseModel):
    """Response for POST /api/v1/origin/compute."""

    status: Literal["success"] = "success"
    origin: OriginCandidate
    reference: OriginReferenceEvidence
    intended_offset: OriginIntendedOffset
    reference_max_age_ms: int = Field(..., gt=0)


class OriginResponse(BaseModel):
    """Response for canonical origin read/write endpoints"""
    lat: float = Field(..., description="Origin latitude")
    lon: float = Field(..., description="Origin longitude")
    alt: float = Field(..., description="Origin altitude (m MSL)")
    timestamp: Optional[int] = Field(None, description="Last update timestamp (Unix ms)")
    source: Optional[str] = Field(None, description="Origin source")


class GPSGlobalOriginResponse(BaseModel):
    """Response for GET /api/v1/navigation/global-origin"""
    latitude: float = Field(..., description="GPS global origin latitude")
    longitude: float = Field(..., description="GPS global origin longitude")
    altitude: float = Field(..., description="GPS global origin altitude (m MSL)")
    has_origin: bool = Field(..., description="Origin has been set")


class GCSConfigResponse(BaseModel):
    """Response for GET /get-gcs-config."""
    sim_mode: bool = Field(..., description="Whether the GCS is running in simulation mode")
    mode: str = Field(..., description="Canonical running runtime mode")
    mode_source: str = Field(..., description="How the running runtime mode was resolved")
    configured_mode: str = Field(..., description="Configured host runtime mode from the system config")
    configured_sim_mode: bool = Field(..., description="Whether the configured host runtime mode is simulation mode")
    gcs_port: int = Field(..., ge=1, description="Configured GCS API port")
    git_auto_push: bool = Field(..., description="Retired compatibility field; always false")
    configured_git_auto_push: bool = Field(..., description="Retired compatibility field; always false")
    acceptable_deviation: float = Field(..., ge=0, description="Allowed launch-position deviation in meters")
    gcs_config_path: str = Field(..., description="Path to the system GCS config file")
    gcs_config_present: bool = Field(..., description="Whether the system GCS config file exists")
    sitl_instance_count: Optional[int] = Field(None, ge=0, description="Detected local SITL instance count on this GCS host")
    restart_required: bool = Field(..., description="Whether the running process differs from the persisted host config")


class GCSConfigUpdateRequest(BaseModel):
    """Request payload for safe host-local GCS config persistence."""
    model_config = ConfigDict(extra='allow')

    mode: Optional[str] = Field(None, description="Requested canonical runtime mode: real or sitl")
    sim_mode: Optional[bool] = Field(None, description="Requested simulation mode flag")
    gcs_port: Optional[int] = Field(None, ge=1, description="Requested GCS API port")
    git_auto_push: Optional[bool] = Field(None, description="Retired compatibility input; ignored with a warning")
    acceptable_deviation: Optional[float] = Field(None, ge=0, description="Requested acceptable launch deviation")


class GCSConfigSaveResponse(BaseModel):
    """Response for safe host-local GCS config persistence."""
    success: bool = Field(..., description="Whether the request was accepted")
    status: str = Field(..., description="Compatibility status string")
    message: str = Field(..., description="Operator-facing result summary")
    persisted: bool = Field(..., description="Whether the config was actually written to disk/runtime state")
    config_path: Optional[str] = Field(None, description="Path to the persisted system config file")
    updated_keys: List[str] = Field(default_factory=list, description="System-config keys that were updated")
    configured_mode: Optional[str] = Field(None, description="Configured host runtime mode after persistence")
    configured_git_auto_push: Optional[bool] = Field(None, description="Retired compatibility field; always false")
    restart_required: bool = Field(..., description="Whether the running process must restart to apply the persisted config")
    warnings: List[str] = Field(default_factory=list, description="Non-fatal warnings for the operator")


class GCSConfigApplyResponse(BaseModel):
    """Response for applying persisted host-local GCS runtime settings."""
    success: bool = Field(..., description="Whether the apply request was accepted")
    status: str = Field(..., description="Apply status such as scheduled or no_restart_required")
    message: str = Field(..., description="Operator-facing result summary")
    configured_mode: str = Field(..., description="Configured host runtime mode that will be applied")
    configured_git_auto_push: bool = Field(..., description="Retired compatibility field; always false")
    restart_required: bool = Field(..., description="Whether a restart was required at call time")
    scheduled: bool = Field(..., description="Whether a restart was scheduled")
    restart_delay_ms: int = Field(0, ge=0, description="Delay before the scheduled restart starts")
    warnings: List[str] = Field(default_factory=list, description="Non-fatal warnings for the operator")


class GCSRuntimeUpdateResponse(BaseModel):
    """Response for the constrained GCS fast-forward update flow."""

    success: bool = Field(..., description="Whether the update request was accepted")
    status: str = Field(..., description="Update status such as scheduled, no_update_available, or manual_update_required")
    message: str = Field(..., description="Operator-facing update result summary")
    update_readiness: str = Field(..., description="Resolved repo update posture at decision time")
    current_commit: str = Field(..., description="Current local commit when the decision was made")
    target_commit: Optional[str] = Field(None, description="Fetched upstream commit that would be applied")
    previous_launch_id: Optional[UUID] = None
    tracking_branch: Optional[str] = Field(None, description="Tracking branch used for the update decision")
    pending_paths_count: int = Field(0, ge=0, description="Number of pending changed paths between HEAD and tracking branch")
    blocked_paths: List[str] = Field(default_factory=list, description="Changed paths that require manual update handling")
    scheduled: bool = Field(..., description="Whether a fast-forward update and restart were scheduled")
    restart_delay_ms: int = Field(0, ge=0, description="Delay before the scheduled update launcher starts")
    warnings: List[str] = Field(default_factory=list, description="Non-fatal warnings for the operator")


class EnvRegistryEntryResponse(BaseModel):
    """Public metadata for one MDS environment variable."""

    name: str = Field(..., description="Canonical environment variable name")
    title: str = Field(..., description="Short operator-facing label")
    scope: str = Field(..., description="Owning scope such as gcs, node, or deployment")
    domain: str = Field(..., description="Functional domain such as auth, git, or mavlink")
    group_label: Optional[str] = Field(None, description="Operator-facing group name from the registry")
    source_of_truth: str = Field(..., description="Authoritative config layer for this key")
    value_type: str = Field(..., description="Typed value kind used for validation")
    default: Optional[Any] = Field(None, description="Redacted default value")
    secret: bool = Field(..., description="Whether the key stores raw secret material")
    editable: bool = Field(..., description="Whether operator APIs may mutate this key")
    ui_visibility: str = Field(..., description="Suggested UI visibility tier")
    restart_required: str = Field(..., description="Required runtime action after change")
    apply_action: str = Field(..., description="Concrete apply action for automation")
    project_portable: bool = Field(False, description="Eligible for explicit inclusion in a project settings preset")
    params_attribute: Optional[str] = Field(None, description="Documented attribute name on the MDS Params class")
    minimum: Optional[float] = Field(None, description="Smallest allowed numeric value")
    exclusive_minimum: Optional[float] = Field(None, description="Value must exceed this numeric bound when supplied")
    maximum: Optional[float] = Field(None, description="Largest allowed numeric value")
    allowed_values: List[Any] = Field(default_factory=list, description="Allowed values when constrained")
    aliases: List[str] = Field(default_factory=list, description="Historical aliases, diagnostics only")
    deprecated: bool = Field(False, description="Whether this key is deprecated")
    replacement: Optional[str] = Field(None, description="Replacement key when deprecated")
    docs: str = Field(..., description="Relative documentation path")
    consumers: List[str] = Field(default_factory=list, description="Known code/script consumers")
    notes: str = Field("", description="Operational notes")
    owner: str = Field("platform", description="Owning subsystem")


class EnvRegistryResponse(BaseModel):
    """Canonical environment registry payload."""

    version: int = Field(..., ge=1, description="Registry version")
    registry_hash: str = Field(..., description="SHA-256 hash of the registry file")
    path: str = Field(..., description="Loaded registry file path")
    entries: List[EnvRegistryEntryResponse] = Field(default_factory=list, description="Registered env entries")


class RuntimeEnvEntryResponse(BaseModel):
    """Saved env value paired with registry metadata."""

    params_attribute: Optional[str] = Field(None, description="Documented attribute name on the MDS Params class")
    minimum: Optional[float] = Field(None, description="Smallest allowed numeric value")
    exclusive_minimum: Optional[float] = Field(None, description="Value must exceed this numeric bound when supplied")
    maximum: Optional[float] = Field(None, description="Largest allowed numeric value")
    name: str = Field(..., description="Canonical env key")
    title: str = Field(..., description="Short label")
    scope: str = Field(..., description="Registry scope")
    domain: str = Field(..., description="Registry domain")
    group_label: Optional[str] = Field(None, description="Operator-facing group name from the registry")
    source_of_truth: str = Field(..., description="Authoritative config layer for this key")
    value_type: str = Field(..., description="Registry value type")
    value: Optional[Any] = Field(None, description="Current redacted value")
    value_present: bool = Field(..., description="Whether the key exists in the env file")
    secret: bool = Field(..., description="Whether the value is raw secret material")
    secret_configured: bool = Field(False, description="Whether a secret value is configured without exposing it")
    default: Optional[Any] = Field(None, description="Redacted default value")
    editable: bool = Field(..., description="Whether this key can be changed through the env API")
    ui_visibility: str = Field(..., description="Suggested UI visibility")
    restart_required: str = Field(..., description="Runtime action required after change")
    apply_action: str = Field(..., description="Automation action required after change")
    allowed_values: List[Any] = Field(default_factory=list, description="Allowed values when constrained")
    docs: str = Field(..., description="Relative docs path")
    deprecated: bool = Field(False, description="Whether the key is deprecated")
    replacement: Optional[str] = Field(None, description="Replacement key when deprecated")
    notes: str = Field("", description="Operational notes")
    effective_value: Optional[str] = Field(None, description="Value observed through the running consumer")
    effective_source: Optional[str] = Field(None, description="Origin reported by the running consumer")
    inherited_value: Optional[str] = Field(None, description="Verified project baseline beneath an explicit local override")


class GCSRuntimeEnvEntryResponse(RuntimeEnvEntryResponse):
    """Ground station settings response row retained for existing API clients."""


class GCSRuntimeEnvResponse(BaseModel):
    """GCS host-local env posture."""

    config_path: str = Field(..., description="GCS env file path")
    revision: str = Field(..., description="Opaque revision of this station settings baseline")
    config_present: bool = Field(..., description="Whether the env file exists")
    registry_version: int = Field(..., ge=1, description="Registry version")
    registry_hash: str = Field(..., description="Registry hash")
    values: List[GCSRuntimeEnvEntryResponse] = Field(default_factory=list, description="Registered GCS env entries")
    unknown_keys: List[str] = Field(default_factory=list, description="Keys present in the file but not registered")
    deprecated_keys: List[str] = Field(default_factory=list, description="Registered deprecated keys present in the file")
    warnings: List[str] = Field(default_factory=list, description="Operator warnings")


class RuntimeEnvUpdateRequest(BaseModel):
    """Env updates constrained by the registry."""

    updates: Dict[str, Any] = Field(default_factory=dict, description="Registry-approved key/value updates")
    dry_run: bool = Field(False, description="Validate and plan without writing")


class GCSRuntimeEnvUpdateRequest(RuntimeEnvUpdateRequest):
    expected_revision: Optional[str] = Field(None, description="Reviewed station settings revision")


class GCSRuntimeEnvChange(BaseModel):
    name: str
    before: Optional[str]
    before_present: bool
    after: str


class GCSRuntimeEnvUpdateResponse(BaseModel):
    """Result of a registry-constrained GCS env update."""

    success: bool = Field(..., description="Whether the update was accepted")
    dry_run: bool = Field(..., description="Whether the update was validation-only")
    config_path: str = Field(..., description="GCS env file path")
    revision: str = Field(..., description="Current station settings revision after this operation")
    changes: List[GCSRuntimeEnvChange] = Field(default_factory=list, description="Changes from the reviewed baseline")
    updated_keys: List[str] = Field(default_factory=list, description="Requested update keys after validation")
    changed_keys: List[str] = Field(default_factory=list, description="Keys actually changed on disk")
    restart_required: bool = Field(..., description="Whether a GCS restart is required")
    apply_actions: List[str] = Field(default_factory=list, description="Required apply actions")
    warnings: List[str] = Field(default_factory=list, description="Operator warnings")


class FleetRuntimeEnvPlanRequest(BaseModel):
    """Dry-run plan request for future fleet-node env mutation."""

    model_config = ConfigDict(extra='forbid')

    updates: Dict[str, Any] = Field(default_factory=dict, description="Registry-approved node key/value updates")
    target_hw_ids: List[Union[int, str]] = Field(
        default_factory=list,
        description="Optional target hardware IDs; empty means all configured/reporting nodes",
    )


class FleetRuntimeEnvNodePlan(BaseModel):
    """Per-node dry-run result for fleet env planning."""

    hw_id: str = Field(..., description="Target node hardware ID")
    status: str = Field(..., description="planned, blocked, or unavailable")
    env_report_present: bool = Field(..., description="Whether the node reported env runtime posture")
    local_env_present: bool = Field(False, description="Whether /etc/mds/local.env is present on the node")
    registry_hash: str = Field("", description="Node-reported registry hash")
    registry_hash_match: bool = Field(False, description="Whether node registry hash matches the GCS registry")
    validated_keys: List[str] = Field(default_factory=list, description="Validated keys for this node")
    apply_actions: List[str] = Field(default_factory=list, description="Runtime actions that would be required")
    restart_required: bool = Field(False, description="Whether node service restart/reconcile would be required")
    blocked_reasons: List[str] = Field(default_factory=list, description="Reasons this node cannot currently be safely mutated")
    warnings: List[str] = Field(default_factory=list, description="Non-blocking operator warnings")


class FleetRuntimeEnvPlanResponse(BaseModel):
    """Safe dry-run response for fleet-node env changes."""

    success: bool = Field(..., description="Whether the dry-run request was accepted")
    dry_run: bool = Field(True, description="Always true; this endpoint never writes node env files")
    mutation_enabled: bool = Field(False, description="Whether node mutation is enabled in this API")
    mutation_policy: str = Field(..., description="Operator-facing mutation policy summary")
    registry_version: int = Field(..., ge=1, description="GCS registry version used for validation")
    registry_hash: str = Field(..., description="GCS registry hash used for validation")
    validated_keys: List[str] = Field(default_factory=list, description="Validated update keys")
    apply_actions: List[str] = Field(default_factory=list, description="Required actions if mutation is later enabled")
    target_count: int = Field(0, ge=0, description="Number of planned target nodes")
    blocked_count: int = Field(0, ge=0, description="Number of blocked or unavailable targets")
    node_plans: List[FleetRuntimeEnvNodePlan] = Field(default_factory=list, description="Per-node dry-run plans")
    warnings: List[str] = Field(default_factory=list, description="Request-level warnings")


class FleetRuntimeEnvNodeResponse(BaseModel):
    """Single fleet-node env payload proxied through the GCS."""

    hw_id: str = Field(..., description="Target node hardware ID")
    node_uuid: str | None = Field(None, description="Receiver identity measured on the serving companion")
    connection_path: Literal["preferred", "backup"] | None = Field(None, description="Reviewed path used by Settings")
    connection_revision: str | None = Field(None, description="Station connection approval checked on this read")
    endpoint: str = Field(..., description="Resolved node env API endpoint")
    reachable: bool = Field(..., description="Whether the node env API was reachable")
    revision: Optional[str] = Field(None, description="Reviewed baseline supplied by a matching native node")
    config_path: str = Field("", description="Node local env file path")
    config_present: bool = Field(False, description="Whether the node local env file exists")
    registry_version: int = Field(0, description="Node registry version")
    registry_hash: str = Field("", description="Node registry hash")
    values: List[RuntimeEnvEntryResponse] = Field(default_factory=list, description="Registered node env entries")
    unknown_keys: List[str] = Field(default_factory=list, description="Unregistered keys present on the node")
    deprecated_keys: List[str] = Field(default_factory=list, description="Deprecated keys present on the node")
    summary: Dict[str, Any] = Field(default_factory=dict, description="Safe node env posture summary")
    warnings: List[str] = Field(default_factory=list, description="Operator warnings")


class FleetRuntimeEnvNodeUpdateResponse(BaseModel):
    """Single fleet-node env update response proxied through the GCS."""

    success: bool = Field(..., description="Whether the update was accepted")
    hw_id: str = Field(..., description="Target node hardware ID")
    endpoint: str = Field(..., description="Resolved node env API endpoint")
    dry_run: bool = Field(..., description="Whether the update was validation-only")
    config_path: str = Field("", description="Node local env file path")
    updated_keys: List[str] = Field(default_factory=list, description="Validated update keys")
    changed_keys: List[str] = Field(default_factory=list, description="Keys changed on disk")
    restart_required: bool = Field(False, description="Whether a node service restart or reconcile is required")
    apply_actions: List[str] = Field(default_factory=list, description="Required apply actions")
    warnings: List[str] = Field(default_factory=list, description="Operator warnings")


class FleetRuntimeEnvNodeReviewResponse(DroneEnvReviewResponse):
    endpoint: str = Field(..., description="Node endpoint that processed this review or save")


class GCSRuntimeEnvApplyResponse(BaseModel):
    """Apply persisted GCS env changes."""

    success: bool = Field(..., description="Whether the apply request was accepted")
    status: str = Field(..., description="Apply status")
    message: str = Field(..., description="Operator-facing result summary")
    restart_required: bool = Field(..., description="Whether a restart was required")
    scheduled: bool = Field(..., description="Whether a restart was scheduled")
    restart_delay_ms: int = Field(0, ge=0, description="Delay before scheduled restart starts")
    warnings: List[str] = Field(default_factory=list, description="Operator warnings")


class RuntimeDocsResponse(BaseModel):
    """Doc links surfaced in the GCS Runtime view."""

    mds_init_setup: Optional[str] = Field(None, description="Bootstrap/setup guide URL")
    gcs_auth: Optional[str] = Field(None, description="GCS auth guide URL")
    fleet_sync_and_secrets: Optional[str] = Field(None, description="Fleet sync and secrets guide URL")
    mavlink_routing_setup: Optional[str] = Field(None, description="MAVLink routing guide URL")
    git_sync_feature: Optional[str] = Field(None, description="Git sync feature guide URL")


class RuntimeFleetDefaultsResponse(BaseModel):
    """Git-tracked fleet defaults exposed to the operator."""

    profile_id: str = Field(..., description="Deployment profile identifier")
    profile_source: str = Field(..., description="Deployment profile source")
    connectivity_backend: str = Field(..., description="Default connectivity backend for new nodes")
    smart_wifi_manager_repo_url_https: str = Field(..., description="Default Smart Wi-Fi Manager repo URL")
    smart_wifi_manager_ref: str = Field(..., description="Default Smart Wi-Fi Manager ref")
    smart_wifi_manager_mode: str = Field(..., description="Default Smart Wi-Fi Manager mode")
    smart_wifi_manager_import_mode: str = Field(..., description="Default Smart Wi-Fi Manager import mode")
    smart_wifi_manager_install_dir: str = Field(..., description="Default Smart Wi-Fi Manager install dir")
    smart_wifi_manager_dashboard_listen: str = Field(..., description="Default Smart Wi-Fi Manager dashboard listen address")
    smart_wifi_manager_profile_path: str = Field(..., description="Default Smart Wi-Fi Manager profile path")
    mavlink_management_mode: str = Field(..., description="Default mavlink-anywhere management mode")
    mavlink_anywhere_repo_url_https: str = Field(..., description="Default mavlink-anywhere repo URL")
    mavlink_anywhere_ref: str = Field(..., description="Default mavlink-anywhere ref")
    mavlink_anywhere_install_dir: str = Field(..., description="Default mavlink-anywhere install dir")
    mavlink_anywhere_dashboard_listen: str = Field(..., description="Default mavlink-anywhere dashboard listen address")
    mavlink_anywhere_skip_dashboard: bool = Field(..., description="Whether mavlink-anywhere dashboard is disabled by default")


class RuntimeGitAuthHealthResponse(BaseModel):
    """Resolved git auth/runtime health posture for the current host."""

    status: str = Field(..., description="Resolved auth health status")
    summary: str = Field(..., description="Operator-facing auth health summary")
    issues: List[str] = Field(default_factory=list, description="Actionable auth/runtime issues")


class RuntimeRepoSyncStatusResponse(BaseModel):
    """Resolved GCS repo sync/update posture for GCS Runtime."""

    branch: str = Field(..., description="Current branch")
    commit: str = Field(..., description="Current commit hash")
    remote_url: Optional[str] = Field(None, description="Current remote URL")
    tracking_branch: Optional[str] = Field(None, description="Current tracking branch")
    status: str = Field(..., description="Current working tree status")
    commits_ahead: int = Field(0, ge=0, description="Commits ahead of tracking branch")
    commits_behind: int = Field(0, ge=0, description="Commits behind tracking branch")
    update_readiness: str = Field(..., description="Resolved update posture such as up_to_date or ready_to_fast_forward")
    update_summary: str = Field(..., description="Operator-facing repo sync/update summary")
    fast_forward_update_available: bool = Field(..., description="Whether a safe fast-forward update is available")


class RuntimeMavlinkRuntimeResponse(BaseModel):
    """Managed mavlink-anywhere runtime status surfaced to GCS Runtime diagnostics."""

    tool: str = Field("mavlink-anywhere", description="Sidecar tool identifier")
    status_source: str = Field(..., description="How the runtime status was resolved")
    mode: Optional[str] = Field(None, description="Canonical sidecar profile/control mode")
    management_mode: str = Field(..., description="Managed/manual posture for mavlink-anywhere")
    service_state: Optional[str] = Field(None, description="Canonical primary service state")
    repo_url: str = Field(..., description="Resolved mavlink-anywhere repo URL")
    ref: str = Field(..., description="Resolved mavlink-anywhere git ref")
    installed_ref: Optional[str] = Field(None, description="Installed sidecar ref")
    dashboard_version: Optional[str] = Field(None, description="Version reported by the running dashboard")
    repo_web_url: Optional[str] = Field(None, description="Browsable repository URL")
    install_dir: str = Field(..., description="Resolved mavlink-anywhere install dir")
    install_dir_present: bool = Field(..., description="Whether the install dir exists")
    runtime_present: bool = Field(..., description="Whether a managed runtime checkout is present")
    runtime_head: Optional[str] = Field(None, description="Current managed runtime checkout commit")
    router_binary_present: bool = Field(..., description="Whether mavlink-router binary is present")
    router_service_status: str = Field(..., description="Current mavlink-router service status")
    dashboard_enabled: bool = Field(..., description="Whether the dashboard should be enabled")
    dashboard_listen: str = Field(..., description="Configured dashboard listen address")
    dashboard_service_status: str = Field(..., description="Current mavlink-anywhere dashboard service status")
    desired_config_hash: Optional[str] = Field(None, description="Hash of desired mavlink-anywhere ownership/config inputs")
    applied_config_hash: Optional[str] = Field(None, description="Hash last recorded after mavlink-anywhere reconcile")
    config_hash_match: Optional[bool] = Field(None, description="Whether desired and applied mavlink-anywhere hashes match")
    profile_source: Optional[str] = Field(None, description="Where the sidecar profile baseline came from")
    desired_hash: Optional[str] = Field(None, description="Normalized desired profile/control hash")
    applied_hash: Optional[str] = Field(None, description="Normalized last-applied profile/control hash")
    local_hash: Optional[str] = Field(None, description="Normalized node-local profile/control hash")
    drift_state: Optional[str] = Field(None, description="Normalized sidecar drift state")
    profile_summary: Dict[str, Any] = Field(default_factory=dict, description="Safe compact profile summary")
    last_apply_result: Optional[str] = Field(None, description="Last sidecar reconcile/apply result")


class RuntimeConnectivityRuntimeResponse(BaseModel):
    """Connectivity backend runtime status surfaced to GCS Runtime diagnostics."""

    tool: str = Field("smart-wifi-manager", description="Sidecar tool identifier")
    status_source: str = Field(..., description="How the connectivity status was resolved")
    backend: str = Field(..., description="Resolved connectivity backend")
    service_state: Optional[str] = Field(None, description="Canonical primary service state")
    repo_url: str = Field(..., description="Resolved Smart Wi-Fi Manager repo URL")
    ref: str = Field(..., description="Resolved Smart Wi-Fi Manager git ref")
    installed_ref: Optional[str] = Field(None, description="Installed sidecar ref")
    dashboard_version: Optional[str] = Field(None, description="Version reported by the running dashboard")
    repo_web_url: Optional[str] = Field(None, description="Browsable repository URL")
    install_dir: str = Field(..., description="Resolved Smart Wi-Fi Manager install dir")
    install_dir_present: bool = Field(..., description="Whether the install dir exists")
    mode: str = Field(..., description="Resolved Smart Wi-Fi Manager mode")
    import_mode: str = Field(..., description="Resolved Smart Wi-Fi Manager import mode")
    profile_path: str = Field(..., description="Resolved Smart Wi-Fi Manager profile path")
    profile_present: Optional[bool] = Field(..., description="Whether the resolved profile path exists; null when it cannot be checked")
    profile_hash: Optional[str] = Field(None, description="SHA-256 hash of the resolved Smart Wi-Fi profile when present")
    dashboard_listen: str = Field(..., description="Configured Smart Wi-Fi Manager dashboard listen address")
    service_status: str = Field(..., description="Current Smart Wi-Fi Manager service status")
    desired_config_hash: Optional[str] = Field(None, description="Hash of desired Smart Wi-Fi ownership/config inputs")
    applied_config_hash: Optional[str] = Field(None, description="Hash last recorded after Smart Wi-Fi reconcile")
    config_hash_match: Optional[bool] = Field(None, description="Whether desired and applied Smart Wi-Fi hashes match")
    profile_source: Optional[str] = Field(None, description="Where the sidecar profile baseline came from")
    desired_hash: Optional[str] = Field(None, description="Normalized desired profile/control hash")
    applied_hash: Optional[str] = Field(None, description="Normalized last-applied profile/control hash")
    local_hash: Optional[str] = Field(None, description="Normalized node-local profile/control hash")
    drift_state: Optional[str] = Field(None, description="Normalized sidecar drift state")
    profile_summary: Dict[str, Any] = Field(default_factory=dict, description="Safe compact profile summary")
    last_apply_result: Optional[str] = Field(None, description="Last sidecar reconcile/apply result")


class GCSRunningSoftware(BaseModel):
    """Source seen at worker startup, independent of later checkout changes."""

    model_config = ConfigDict(frozen=True)
    launch_id: UUID
    commit: Optional[str] = None
    branch: Optional[str] = None
    tracked_changes: Optional[bool] = None
    repository: Optional[str] = None
    source_ref: Optional[str] = None


class GCSRunningDashboard(BaseModel):
    """Served dashboard observation bound to one backend startup."""

    model_config = ConfigDict(frozen=True)
    launch_id: UUID
    commit: Optional[str] = None
    state: Literal["verified", "unconfirmed", "unmanaged"]
    checked_at: int = Field(ge=0)
    index_sha256: Optional[str] = Field(None, pattern=r"^[a-f0-9]{64}$")
    runtime_config_sha256: Optional[str] = Field(None, pattern=r"^[a-f0-9]{64}$")


class GCSInstallerSource(BaseModel):
    """Tracked source selected by the installer for the next worker."""

    repository: str
    branch: str
    source_ref: str


class GCSUpdateReceipt(BaseModel):
    operation_id: UUID
    phase: Literal["pending", "verified", "unconfirmed", "restore_pending", "restored"]
    previous: GCSRunningSoftware
    target_commit: str
    last_verified: GCSRunningSoftware
    installer_source: Optional[GCSInstallerSource] = None


class RuntimeStatusResponse(BaseModel):
    """Expanded runtime/admin status surface for the GCS."""

    version: str = Field(..., description="Running MDS version")
    running_software: Optional[GCSRunningSoftware] = None
    running_dashboard: Optional[GCSRunningDashboard] = None
    software_update: Optional[GCSUpdateReceipt] = None
    timestamp: int = Field(..., description="Server timestamp (Unix ms)")
    uptime_seconds: float = Field(..., ge=0, description="GCS process uptime in seconds")
    mode: str = Field(..., description="Canonical runtime mode")
    mode_source: str = Field(..., description="How the runtime mode was resolved")
    sim_mode: bool = Field(..., description="Whether the current runtime is simulation mode")
    configured_mode: str = Field(..., description="Configured host runtime mode from the system config")
    configured_sim_mode: bool = Field(..., description="Whether the configured host runtime mode is simulation mode")
    gcs_port: int = Field(..., ge=1, description="Configured GCS API port")
    acceptable_deviation: float = Field(..., ge=0, description="Allowed launch-position deviation in meters")
    repo_url: str = Field(..., description="Configured repository URL")
    repo_branch: str = Field(..., description="Configured repository branch")
    repo_access_mode: str = Field(..., description="Resolved repository access posture")
    git_auto_push: bool = Field(..., description="Retired compatibility field; always false")
    configured_git_auto_push: bool = Field(..., description="Retired compatibility field; always false")
    restart_required: bool = Field(..., description="Whether the running process differs from the persisted host config")
    sitl_instance_count: Optional[int] = Field(None, ge=0, description="Detected local SITL instance count on this GCS host")
    install_dir: Optional[str] = Field(None, description="Configured install directory for the GCS checkout")
    gcs_config_path: str = Field(..., description="Path to the system GCS config file")
    gcs_config_present: bool = Field(..., description="Whether the system GCS config file exists")
    git_auth_token_file: Optional[str] = Field(None, description="Configured HTTPS token-file path")
    git_auth_token_file_readable: bool = Field(..., description="Whether the configured HTTPS token-file path is readable")
    git_ssh_key_file: Optional[str] = Field(None, description="Configured SSH private key path")
    git_ssh_key_file_readable: bool = Field(..., description="Whether the configured SSH private key path is readable")
    git_auth_health: RuntimeGitAuthHealthResponse = Field(..., description="Resolved runtime git auth health posture")
    repo_sync_status: RuntimeRepoSyncStatusResponse = Field(..., description="Resolved GCS repo sync/update posture")
    takeoff_timing: Literal["coordinated", "independent", "best_effort"] = "coordinated"
    landing_timing: Literal["independent", "best_effort"] = "independent"
    fleet_defaults: RuntimeFleetDefaultsResponse = Field(..., description="Git-tracked defaults for future node bootstraps")
    mavlink_runtime: RuntimeMavlinkRuntimeResponse = Field(..., description="Resolved local managed mavlink-anywhere runtime status")
    connectivity_runtime: RuntimeConnectivityRuntimeResponse = Field(..., description="Resolved local connectivity backend runtime status")
    docs: RuntimeDocsResponse = Field(..., description="Relevant operator and agent guide links")


# ============================================================================
# Network & System Schemas
# ============================================================================

class NetworkStatus(BaseModel):
    """Last accepted companion heartbeat for a reported slot."""
    hw_id: Optional[str] = Field(None, description="Hardware ID that reported this slot")
    pos_id: int = Field(..., ge=1, description="Position ID")
    ip: str = Field(..., description="IP address")
    reachable: bool = Field(..., description="Network reachable")
    packet_loss: Optional[float] = Field(None, ge=0, le=100, description="Packet loss (%)")
    last_check: int = Field(..., description="Last check timestamp (Unix ms)")


class NetworkStatusResponse(BaseModel):
    """Response for GET /api/v1/fleet/network-status"""
    network_status: Dict[str, NetworkStatus] = Field(..., description="Network status by pos_id")
    total_drones: int = Field(..., ge=0, description="Total drones")
    reachable_count: int = Field(..., ge=0, description="Reachable drones")
    timestamp: int = Field(..., description="Server timestamp (Unix ms)")


class HealthCheckResponse(BaseModel):
    """Response for GET /ping or /health"""
    status: str = Field(..., description="Health status")
    timestamp: int = Field(..., description="Server timestamp (Unix ms)")
    uptime_seconds: Optional[float] = Field(None, ge=0, description="Server uptime")
    version: Optional[str] = Field(None, description="Server version")
    running_software: Optional[GCSRunningSoftware] = None


# ============================================================================
# Error Schemas
# ============================================================================

class ErrorDetail(BaseModel):
    """Detailed error information"""
    loc: Optional[List[Union[str, int]]] = Field(None, description="Error location path")
    msg: str = Field(..., description="Error message")
    type: str = Field(..., description="Error type")


class ErrorResponse(BaseModel):
    """Standard error response"""
    error: str = Field(..., description="Error message")
    detail: Optional[Union[str, Dict[str, Any], List[ErrorDetail]]] = Field(None, description="Detailed error info")
    timestamp: int = Field(..., description="Error timestamp (Unix ms)")
    path: Optional[str] = Field(None, description="Request path that caused error")


# ============================================================================
# WebSocket Message Schemas
# ============================================================================

class WebSocketMessage(BaseModel):
    """Base WebSocket message structure"""
    type: str = Field(..., description="Message type")
    timestamp: int = Field(..., description="Message timestamp (Unix ms)")
    data: Dict[str, Any] = Field(..., description="Message payload")


class TelemetryStreamMessage(WebSocketMessage):
    """WebSocket telemetry stream message"""
    type: str = Field(default="telemetry", description="Message type")
    data: Dict[str, DroneTelemetry] = Field(..., description="Telemetry data by pos_id")

    @field_validator('data', mode='before')
    @classmethod
    def normalize_data_keys(cls, value: Any) -> Any:
        """Keep WebSocket telemetry keying consistent with the HTTP telemetry API."""
        if isinstance(value, dict):
            return {str(key): payload for key, payload in value.items()}
        return value


class TelemetrySnapshotStreamMessage(TelemetryStreamMessage, ObservationSnapshotMetadata):
    display_policy: OverviewDisplayPolicy


class GitStatusStreamMessage(WebSocketMessage):
    """WebSocket git status stream message"""
    type: str = Field(default="git_status", description="Message type")
    data: Dict[str, Any] = Field(..., description="Git status data")
    sync_in_progress: bool = Field(False, description="Whether a sync operation is currently running")


class HeartbeatStreamMessage(WebSocketMessage):
    """WebSocket heartbeat stream message"""
    type: str = Field(default="heartbeat", description="Message type")
    data: List[HeartbeatData] = Field(..., description="Heartbeat data for all drones")


class GitStatusSnapshotStreamMessage(GitStatusStreamMessage, ObservationSnapshotMetadata):
    pass


class HeartbeatSnapshotStreamMessage(HeartbeatStreamMessage, ObservationSnapshotMetadata):
    pass


# ============================================================================
# Command Tracking Schemas
# ============================================================================
# Note: CommandStatus enum is imported from src/enums.py to avoid duplication

class DroneAckDetail(BaseModel):
    """Acknowledgment detail from a single drone"""
    status: str = Field(
        ...,
        pattern="^(accepted|offline|rejected|error)$",
        description="'accepted', 'offline', 'rejected', or 'error'"
    )
    category: str = Field(
        "accepted",
        pattern="^(accepted|offline|rejected|error)$",
        description="Result category: 'accepted' (success), 'offline' (unreachable - neutral), 'rejected' (drone refused), 'error' (unexpected)"
    )
    message: Optional[str] = Field(None, max_length=500, description="Status message")
    error_code: Optional[str] = Field(None, pattern="^E[0-9]{3}$", description="Error code if rejected/error (e.g., E202)")
    error_detail: Optional[str] = Field(None, max_length=500, description="Detailed error information")
    delivery_state: Optional[str] = Field(
        None,
        max_length=64,
        description="Transport certainty: accepted, rejected, dispatch_unreachable, delivery_unknown, or related state",
    )
    timestamp: int = Field(..., ge=0, description="ACK timestamp (Unix ms)")


class DroneExecutionDetail(BaseModel):
    """Execution detail from a single drone"""
    success: bool = Field(..., description="Whether execution succeeded")
    outcome: Optional[DroneExecutionOutcome] = Field(
        None,
        description="Typed per-drone terminal outcome when reported by the node",
    )
    error: Optional[str] = Field(None, description="Error message if failed")
    exit_code: Optional[int] = Field(None, description="Script exit code")
    duration_ms: Optional[int] = Field(None, description="Execution duration (ms)")
    timestamp: int = Field(..., description="Execution timestamp (Unix ms)")
    action_result: Optional[ActionResultEvidence] = None
    control_release: Optional[ControlReleaseResult] = None
    teardown_forced: Optional[StrictBool] = None


class AckSummary(BaseModel):
    """Summary of acknowledgments for a command"""
    expected: int = Field(..., ge=0, description="Number of ACKs expected")
    received: int = Field(..., ge=0, description="Number of ACKs received")
    accepted: int = Field(..., ge=0, description="Number accepted")
    offline: int = Field(0, ge=0, description="Number offline (unreachable - neutral, not an error)")
    rejected: int = Field(0, ge=0, description="Number rejected (drone refused command)")
    errors: int = Field(0, ge=0, description="Number with unexpected errors")
    result_summary: Optional[str] = Field(None, description="Human-readable result summary (e.g., '1 accepted, 4 offline')")
    details: Dict[str, DroneAckDetail] = Field(default_factory=dict, description="Per-drone ACK details")


class ExecutionSummary(BaseModel):
    """Summary of executions for a command"""
    expected: int = Field(..., ge=0, description="Number of executions expected")
    started: int = Field(0, ge=0, description="Number of drones that reported execution start")
    started_hw_ids: List[str] = Field(
        default_factory=list,
        description="Exact hardware IDs that reported execution start",
    )
    active: int = Field(0, ge=0, description="Number of drones currently executing without a terminal result yet")
    active_hw_ids: List[str] = Field(
        default_factory=list,
        description="Exact hardware IDs executing without a terminal result",
    )
    received: int = Field(..., ge=0, description="Number of executions received")
    succeeded: int = Field(..., ge=0, description="Number succeeded")
    failed: int = Field(..., ge=0, description="Number failed")
    details: Dict[str, DroneExecutionDetail] = Field(default_factory=dict, description="Per-drone execution details")


class NodeExecutionReportSummary(BaseModel):
    """Authenticated node reports retained as advisory verifier evidence."""

    started: int = Field(0, ge=0, description="Number of node-reported starts")
    started_hw_ids: List[str] = Field(
        default_factory=list,
        description="Hardware IDs with authenticated node-reported starts",
    )
    received: int = Field(0, ge=0, description="Number of node-reported results")
    succeeded: int = Field(0, ge=0, description="Node-reported successful results")
    failed: int = Field(0, ge=0, description="Node-reported failed results")
    details: Dict[str, DroneExecutionDetail] = Field(
        default_factory=dict,
        description="Per-drone authenticated advisory execution reports",
    )


class LateAckSummary(BaseModel):
    """Late acknowledgments recorded after the command already reached a terminal state."""
    received: int = Field(0, ge=0, description="Number of late ACKs received after terminal state")
    accepted: int = Field(0, ge=0, description="Late ACKs categorized as accepted")
    offline: int = Field(0, ge=0, description="Late ACKs categorized as offline")
    rejected: int = Field(0, ge=0, description="Late ACKs categorized as rejected")
    errors: int = Field(0, ge=0, description="Late ACKs categorized as errors")
    details: Dict[str, DroneAckDetail] = Field(default_factory=dict, description="Per-drone late ACK details")


class LateExecutionStartSummary(BaseModel):
    """Late execution-start reports recorded after the command already reached a terminal state."""
    received: int = Field(0, ge=0, description="Number of late execution-start reports")
    details: Dict[str, int] = Field(default_factory=dict, description="Per-drone late execution-start timestamps (Unix ms)")


class LateExecutionSummary(BaseModel):
    """Late execution results recorded after the command already reached a terminal state."""
    received: int = Field(0, ge=0, description="Number of late execution results received")
    succeeded: int = Field(0, ge=0, description="Late execution results marked successful")
    failed: int = Field(0, ge=0, description="Late execution results marked failed")
    details: Dict[str, DroneExecutionDetail] = Field(default_factory=dict, description="Per-drone late execution details")


class LateReportSummary(BaseModel):
    """Post-terminal evidence captured without mutating the original terminal outcome."""
    acks: LateAckSummary = Field(default_factory=LateAckSummary, description="Late acknowledgments captured after terminal state")
    execution_starts: LateExecutionStartSummary = Field(default_factory=LateExecutionStartSummary, description="Late execution-start reports captured after terminal state")
    executions: LateExecutionSummary = Field(default_factory=LateExecutionSummary, description="Late execution results captured after terminal state")


class CommandProgressSummary(BaseModel):
    """Operator-facing progress snapshot for a tracked command."""
    stage: str = Field(..., description="Normalized progress stage (awaiting_ack, scheduled, pending_execution, executing, finishing, completed, partial, failed, cancelled, timeout, superseded)")
    label: str = Field(..., description="Short operator-facing progress label")
    message: str = Field(..., description="Human-readable progress detail for dashboards and notifications")
    preparation_pending: int = Field(0, ge=0, description="Launch targets still awaiting a current readiness result")
    preparation_ready: int = Field(0, ge=0, description="Launch targets with a current ready result")
    preparation_blocked: int = Field(0, ge=0, description="Launch targets explicitly not ready")
    preparation_unavailable: int = Field(0, ge=0, description="Launch targets whose readiness path was unavailable")
    ack_pending: int = Field(0, ge=0, description="Number of target drones still missing ACKs")
    accepted: int = Field(0, ge=0, description="Number of drones that accepted the command")
    execution_pending: int = Field(0, ge=0, description="Accepted drones that have not yet reported execution start")
    active: int = Field(0, ge=0, description="Drones currently executing without a terminal result")
    completed: int = Field(0, ge=0, description="Accepted drones that have reported a terminal execution result")
    remaining: int = Field(0, ge=0, description="Accepted drones still missing a terminal execution result")
    scheduled_trigger_time: Optional[int] = Field(None, description="Scheduled trigger time in Unix ms when the command is waiting for a future trigger")


class DronePreparationDetail(BaseModel):
    """Per-target current-operation launch-readiness evidence."""

    state: str = Field(..., description="ready, blocked, or unavailable")
    message: Optional[str] = None
    error_code: Optional[str] = None
    error_detail: Optional[str] = None
    observation: Optional[Dict[str, Any]] = None
    timestamp: int = Field(..., description="GCS receipt timestamp (Unix ms)")


class PreparationSummary(BaseModel):
    """All-required launch preparation results, separate from delivery ACKs."""

    expected: int = Field(0, ge=0)
    received: int = Field(0, ge=0)
    ready: int = Field(0, ge=0)
    blocked: int = Field(0, ge=0)
    unavailable: int = Field(0, ge=0)
    policy: Optional[str] = None
    details: Dict[str, DronePreparationDetail] = Field(default_factory=dict)


class CommandStatusResponse(BaseModel):
    """Detailed command status response"""
    command_id: str = Field(..., description="Command UUID")
    idempotency_key: Optional[str] = Field(None, description="Client-supplied idempotency key when the command was created via replay-safe submission")
    mission_type: int = Field(..., description="Mission type code")
    mission_name: str = Field(..., description="Human-readable mission name")
    target_drones: List[str] = Field(..., description="Target drone hardware IDs")
    active_swarm_return_id: Optional[str] = Field(None,
        description="Linked Swarm Return accepted by all targets and executing after confirmed controller release")
    completed_swarm_return_id: Optional[str] = Field(None,
        description="Confirmed Swarm Return following a mix of completed and superseded controllers")
    superseded_by: Dict[str, str] = Field(default_factory=dict,
        description="Per-aircraft newer GCS command intent; does not establish delivery or native handover")
    params: Dict[str, Any] = Field(default_factory=dict, description="Command parameters")
    swarm_runtime: Optional[Dict[str, Any]] = None
    coordinated_takeoff: Optional[Dict[str, Any]] = None
    status: CommandStatus = Field(..., description="Current command status")
    phase: CommandPhase = Field(..., description="Operational phase separating ACK collection from actual execution")
    outcome: Optional[CommandOutcome] = Field(None, description="Terminal outcome when the command has finished")
    completion_authority: Literal[
        "node_callback", "fleet_git_postcondition"
    ] = Field(
        "node_callback",
        description="Evidence source with sole authority to terminalize this command",
    )
    completion_discrepancies: Dict[str, str] = Field(
        default_factory=dict,
        description="Per-target disagreements between advisory and authoritative evidence",
    )

    # Timing
    created_at: int = Field(..., description="Creation timestamp (Unix ms)")
    submitted_at: Optional[int] = Field(None, description="Submission timestamp (Unix ms)")
    execution_started_at: Optional[int] = Field(None, description="Timestamp when execution was first confirmed (Unix ms)")
    completed_at: Optional[int] = Field(None, description="Completion timestamp (Unix ms)")
    timeout_at: Optional[int] = Field(None, description="Current authoritative tracker deadline (Unix ms)")
    updated_at: int = Field(..., description="Last update timestamp (Unix ms)")
    observed_at: int = Field(..., description="GCS time when this status snapshot was serialized (Unix ms)")

    # Summaries
    preparations: PreparationSummary = Field(default_factory=PreparationSummary, description="Launch preparation evidence; empty for commands that do not require it")
    acks: AckSummary = Field(..., description="Acknowledgment summary")
    executions: ExecutionSummary = Field(..., description="Execution summary")
    node_execution_reports: NodeExecutionReportSummary = Field(
        default_factory=NodeExecutionReportSummary,
        description="Authenticated node reports retained separately when an external verifier owns completion",
    )
    late_reports: LateReportSummary = Field(default_factory=LateReportSummary, description="Late post-terminal ACK/execution evidence that did not change the final outcome")
    progress: CommandProgressSummary = Field(..., description="Operator-facing lifecycle progress snapshot")

    error_summary: Optional[str] = Field(None, description="Error summary if failed/partial")


class CommandListResponse(BaseModel):
    """Response for command list endpoint"""
    commands: List[CommandStatusResponse] = Field(..., description="List of commands")
    total: int = Field(..., ge=0, description="Total commands returned")
    timestamp: int = Field(..., description="Response timestamp (Unix ms)")


class CommandStatisticsResponse(BaseModel):
    """Response for command statistics endpoint"""
    total_commands: int = Field(..., ge=0, description="Total commands ever tracked")
    successful_commands: int = Field(..., ge=0, description="Number of successful commands")
    failed_commands: int = Field(..., ge=0, description="Number of failed commands")
    partial_commands: int = Field(..., ge=0, description="Number of partial success commands")
    timeout_commands: int = Field(..., ge=0, description="Number of timed out commands")
    cancelled_commands: int = Field(..., ge=0, description="Number of cancelled commands")
    active_commands: int = Field(..., ge=0, description="Currently active commands")
    tracked_commands: int = Field(..., ge=0, description="Commands in tracking history")
    success_rate: float = Field(..., ge=0, le=100, description="Success rate percentage")
    timestamp: int = Field(..., description="Response timestamp (Unix ms)")


class PrecisionMovePolicyDefaults(BaseModel):
    """Runtime defaults for the Precision Move action."""
    speed_m_s: float = Field(..., gt=0, description="Default translation speed in m/s")
    position_tolerance_m: float = Field(..., gt=0, description="Default convergence position tolerance in metres")
    yaw_tolerance_deg: float = Field(..., gt=0, description="Default convergence yaw tolerance in degrees")
    settle_time_sec: float = Field(..., gt=0, description="Default settle duration after entering tolerance")
    timeout_sec: float = Field(..., gt=0, description="Default maximum execution timeout in seconds")


class PrecisionMovePolicyLimits(BaseModel):
    """Runtime safety and control limits for the Precision Move action."""
    max_translation_m: float = Field(..., gt=0, description="Maximum total translation magnitude in metres")
    max_speed_m_s: float = Field(..., gt=0, description="Maximum allowed translation speed in m/s")
    max_vertical_speed_m_s: float = Field(..., gt=0, description="Maximum vertical command speed in m/s")
    max_acceleration_m_s2: float = Field(..., gt=0, description="Maximum command acceleration magnitude")
    max_jerk_m_s3: float = Field(..., gt=0, description="Maximum command jerk magnitude")
    settle_speed_m_s: float = Field(..., gt=0, description="Maximum commanded/measured speed for arrival settling")
    position_gain: float = Field(..., gt=0, description="Outer position-to-velocity approach gain")
    velocity_damping_gain: float = Field(..., ge=0, description="Measured velocity damping for approach/braking")
    min_position_tolerance_m: float = Field(..., gt=0, description="Minimum allowed position tolerance in metres")
    max_timeout_sec: float = Field(..., gt=0, description="Maximum allowed action timeout in seconds")
    min_airborne_altitude_m: float = Field(..., gt=0, description="Minimum relative altitude required before the move is allowed")
    control_rate_hz: float = Field(..., gt=0, description="Offboard control-loop update rate in Hz")


class PrecisionMovePolicyExecution(BaseModel):
    """Operator-facing execution constraints for the Precision Move action."""
    supported_frames: List[str] = Field(..., description="Supported input frames")
    supported_yaw_modes: List[str] = Field(..., description="Supported yaw command modes")
    hold_mode: str = Field(..., description="Post-move hold handoff strategy")
    immediate_only: bool = Field(..., description="Whether the action must dispatch immediately")
    requires_airborne: bool = Field(..., description="Whether the drone must already be airborne")
    requires_local_position: bool = Field(..., description="Whether local position telemetry is required")


class PrecisionMovePolicyResponse(BaseModel):
    """Response for GET /api/v1/commands/policy/precision-move."""
    action: str = Field(..., description="Canonical action key")
    defaults: PrecisionMovePolicyDefaults = Field(..., description="Runtime defaults used when fields are omitted")
    limits: PrecisionMovePolicyLimits = Field(..., description="Runtime safety and control limits")
    execution: PrecisionMovePolicyExecution = Field(..., description="Execution constraints for operators and clients")


class SubmitCommandRequest(SharedSubmitCommandRequest):
    """Request body for POST /api/v1/commands."""


class CommandSubmissionReceipt(BaseModel):
    """Receipt proving that the GCS created or recovered tracked command work.

    This response deliberately contains no transport, ACK, execution, or
    terminal-status snapshot. Those facts can change immediately after the
    receipt is returned and have a single authoritative representation at
    ``tracking_url``.
    """

    accepted_for_tracking: Literal[True] = Field(
        True,
        description="The GCS created or recovered the command's tracker record",
    )
    command_id: str = Field(..., description="Command tracking UUID")
    idempotency_key: Optional[str] = Field(None, description="Client-supplied idempotency key when present on submission")
    replayed: bool = Field(False, description="Whether this receipt recovered an existing idempotent submission")
    mission_type: int = Field(..., description="Mission type code")
    mission_name: str = Field(..., description="Human-readable mission name")
    target_drones: List[str] = Field(..., description="Target drone hardware IDs")
    tracking_url: str = Field(
        ...,
        min_length=1,
        description="Relative URL of the authoritative command lifecycle resource",
    )
    message: str = Field(..., description="Human-readable receipt message")
    timestamp: int = Field(..., description="Response timestamp (Unix ms)")


class ExecutionReportRequest(BaseModel):
    """Request from drone reporting execution result"""
    model_config = ConfigDict(extra="forbid")

    command_id: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Command UUID from GCS",
    )
    hw_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Reporting drone's hardware ID",
    )
    success: bool = Field(..., description="Whether execution succeeded")
    outcome: Optional[DroneExecutionOutcome] = Field(
        None,
        description="Typed per-drone terminal outcome; omitted by legacy nodes",
    )
    error_message: Optional[str] = Field(
        None,
        max_length=500,
        description="Bounded operator-facing error message if failed",
    )
    exit_code: Optional[int] = Field(None, description="Script exit code")
    script_output: Optional[str] = Field(
        None,
        max_length=65536,
        description="Bounded diagnostic script output; never callback authority",
    )
    duration_ms: Optional[int] = Field(None, ge=0, description="Execution duration (ms)")
    action_result: Optional[ActionResultEvidence] = None
    control_release: Optional[ControlReleaseResult] = None
    teardown_forced: Optional[StrictBool] = None

    @model_validator(mode="after")
    def _validate_outcome_consistency(self) -> "ExecutionReportRequest":
        normalize_execution_evidence(command_id=self.command_id, hw_id=self.hw_id,
            action_result=self.action_result, control_release=self.control_release,
            teardown_forced=self.teardown_forced)
        if self.outcome is None:
            return self
        if self.success != (self.outcome == DroneExecutionOutcome.COMPLETED):
            raise ValueError("success must be true exactly when outcome is completed")
        return self


class ExecutionStartRequest(BaseModel):
    """Request from drone reporting that command execution has actually started."""
    model_config = ConfigDict(extra="forbid")

    command_id: str = Field(
        ...,
        min_length=1,
        max_length=200,
        description="Command UUID from GCS",
    )
    hw_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Reporting drone's hardware ID",
    )
    script_name: Optional[str] = Field(
        None,
        max_length=256,
        description="Mission/action script responsible for execution",
    )


class ExecutionStartResponse(BaseModel):
    """Response for execution-start report."""
    received: bool = Field(..., description="Whether report was recorded")
    command_id: str = Field(..., description="Command UUID")
    command_status: CommandStatus = Field(..., description="Updated legacy command status")
    command_phase: CommandPhase = Field(..., description="Updated command phase")
    message: str = Field(..., description="Status message")
    timestamp: int = Field(..., description="Response timestamp (Unix ms)")


class ExecutionReportResponse(BaseModel):
    """Response for execution report"""
    received: bool = Field(..., description="Whether report was recorded")
    command_id: str = Field(..., description="Command UUID")
    command_status: CommandStatus = Field(..., description="Updated command status")
    message: str = Field(..., description="Status message")
    timestamp: int = Field(..., description="Response timestamp (Unix ms)")
