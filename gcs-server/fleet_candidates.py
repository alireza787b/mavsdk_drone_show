"""Durable GCS-side fleet candidate registry for enrollment and replacement workflows."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from functools import partial
from ipaddress import AddressValueError, IPv4Address
import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from functions.file_utils import load_json, save_json
from mds_logging import get_logger
from presence import resolve_presence_thresholds
from pydantic import ValidationError
from src.endpoint_probe import IdentityProbe
from src.enrollment_endpoints import (
    ConnectionProbeResult, ConnectionReview, ControlPolicy, EndpointReport, EndpointReview,
)
from src.network_address import address_conflict_owner, host_address
from src.project_data.contracts import content_digest
from src.project_data.runtime_paths import EVENTS, REGISTRY, resolve_gcs_runtime_dir
from schemas import (
    FleetCandidateAcceptRequest,
    FleetCandidateAnnounceRequest,
    FleetCandidateRecoverRequest,
    FleetCandidateRecord,
    FleetCandidateReplaceRequest,
    FleetCandidateState,
)

logger = get_logger("fleet_candidates")

_registry_instance: "FleetCandidateRegistry | None" = None
_registry_lock = threading.Lock()
_RESOLVED_STATES = {
    FleetCandidateState.ACCEPTED.value,
    FleetCandidateState.REJECTED.value,
    FleetCandidateState.IGNORED.value,
    FleetCandidateState.SUPERSEDED.value,
}
_LIVE_ENDPOINT_FIELDS = {"endpoint_report", "endpoint_conflicts"}
_CONNECTION_CLAIM_FIELDS = ("node_uuid", "hw_id", "runtime_mode", "registration_state", "first_seen")


def get_fleet_candidate_registry(*, station_store=None) -> "FleetCandidateRegistry":
    global _registry_instance
    if _registry_instance is None:
        with _registry_lock:
            if _registry_instance is None:
                _registry_instance = FleetCandidateRegistry(station_store=station_store)
    return _registry_instance


class FleetCandidateError(RuntimeError):
    """Base class for fleet candidate service failures."""


class FleetCandidateNotFoundError(FleetCandidateError):
    """Raised when a requested candidate does not exist."""


class FleetCandidateConflictError(FleetCandidateError):
    """Raised when a requested candidate mutation conflicts with current fleet state."""


class FleetCandidateValidationError(FleetCandidateError):
    """Raised when a candidate mutation is invalid."""


def _now_ms() -> int:
    return int(time.time() * 1000)


def _normalize_string(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return str(value).strip() or None


def _normalize_ip(value: Any) -> Optional[str]:
    normalized = _normalize_string(value)
    if normalized is None:
        return None
    if normalized.lower() in {"unknown", "n/a", "none"}:
        return None
    try:
        return host_address(normalized)
    except ValueError:
        # Keep an invalid observation visible for review; enrollment validates it on save.
        return normalized


def _normalize_runtime_mode(value: Any) -> Optional[str]:
    normalized = _normalize_string(value)
    if normalized is None:
        return None
    normalized = normalized.lower()
    if normalized in {"real", "sitl"}:
        return normalized
    return None


def _normalize_hw_id_int(value: Any) -> int:
    try:
        normalized = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise FleetCandidateValidationError("Candidate hw_id must be a positive integer for enrollment") from exc
    if normalized <= 0:
        raise FleetCandidateValidationError("Candidate hw_id must be a positive integer for enrollment")
    return normalized


def _review_address(value, fleet, *, existing_hw_id=None):
    try:
        address = host_address(value)
        owner = address_conflict_owner(address, fleet, exclude_hw_id=existing_hw_id)
    except ValueError as error:
        raise FleetCandidateValidationError(str(error)) from error
    if owner is not None:
        raise FleetCandidateConflictError(f"Address {address} is assigned to H{owner}")
    return address


def _endpoint_identity_matches(identity, record):
    return (
        identity.node_uuid == record.get("node_uuid")
        and identity.hw_id == record.get("hw_id")
        and identity.runtime_mode == record.get("runtime_mode")
    )


def _heartbeat_endpoint_report(heartbeat, hw_id, runtime_mode, now_ms):
    network = heartbeat.get("network_info")
    if not isinstance(network, dict) or "enrollment_endpoints" not in network:
        return None
    try:
        report = EndpointReport.model_validate(network["enrollment_endpoints"])
    except ValidationError:
        return None
    live_ms = resolve_presence_thresholds().live_sec * 1000
    if (
        report.hw_id == hw_id
        and report.runtime_mode == runtime_mode
        and report.observed_at_ms == heartbeat.get("timestamp")
        and abs(now_ms - report.observed_at_ms) <= live_ms
    ):
        return report
    return None


def _active_candidate_sort_key(candidate: FleetCandidateRecord) -> tuple[int, int, int, str]:
    state_rank = {
        FleetCandidateState.CONFLICT.value: 0,
        FleetCandidateState.PENDING_OPERATOR_REVIEW.value: 1,
        FleetCandidateState.ACCEPTED.value: 2,
        FleetCandidateState.REJECTED.value: 3,
        FleetCandidateState.IGNORED.value: 4,
        FleetCandidateState.SUPERSEDED.value: 5,
    }
    try:
        hw_rank = int(candidate.hw_id or 0)
    except (TypeError, ValueError):
        hw_rank = 0
    return (
        state_rank.get(candidate.registration_state.value, 99),
        -int(candidate.last_seen or 0),
        hw_rank,
        candidate.candidate_id,
    )


class FleetCandidateRegistry:
    """Small durable registry for nodes awaiting enrollment, replacement, or review."""

    def __init__(self, state_path: str | None = None, events_path: str | None = None, *, station_store=None):
        if not state_path or not events_path:
            runtime_dir = resolve_gcs_runtime_dir(code_root=Path(__file__).resolve().parents[1])
        self.state_path = Path(state_path) if state_path else runtime_dir / REGISTRY
        self.events_path = Path(events_path) if events_path else runtime_dir / EVENTS
        managed = "MDS_GCS_RUNTIME_DIR" in os.environ
        managed_state = managed and not state_path
        self._managed_events = managed and not events_path
        self._strict_state = managed_state or station_store is not None
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.events_path.parent.mkdir(parents=True, exist_ok=True)
        self._station_store = station_store
        self._delivery_pending = station_store is not None
        self._lock = threading.RLock()
        self._candidates: dict[str, dict[str, Any]] = {}
        self._endpoint_reports: dict[str, tuple[EndpointReport, int, str | None, str | None]] = {}
        self._connection_claim_epoch = 0
        self._claim_clock_ms = _now_ms()
        self._next_claim_change_ms = None
        if not self.state_path.exists():
            if managed_state or (station_store is not None and
                                 (self.events_path.exists() or station_store.has_decision_history())):
                raise FileNotFoundError("Fleet candidate registry is missing. Restore the installation registry.")
            self._persist_state_locked()
        saved_at = self._load_state()
        self._deliver_receipts_locked()
        # Older registries stored node time. A contact later than the station's
        # save time is impossible. Reconcile enrollment receipts first.
        corrected = False
        if isinstance(saved_at, int) and saved_at > 0:
            for record in self._candidates.values():
                for field in ("first_seen", "last_seen", "last_announce"):
                    if (record.get(field) or 0) > saved_at:
                        record[field] = saved_at
                        corrected = True
                if (record.get("last_heartbeat") or 0) > saved_at:
                    record["last_heartbeat"] = None
                    corrected = True
        if corrected:
            self._persist_state_locked()

    def _load_state(self) -> int | None:
        if not self._strict_state:
            payload = load_json(str(self.state_path))
        else:
            # A projection cannot safely merge a decision into unreadable state.
            with self.state_path.open(encoding="utf-8") as stream:
                payload = json.load(stream)
            if not isinstance(payload, dict) or not isinstance(payload.get("candidates"), list):
                raise ValueError("Invalid fleet candidate registry")
        raw_candidates = payload.get("candidates", []) if isinstance(payload, dict) else []
        loaded: dict[str, dict[str, Any]] = {}
        for raw_candidate in raw_candidates:
            candidate_id = _normalize_string(raw_candidate.get("candidate_id")) if isinstance(raw_candidate, dict) else None
            if not candidate_id or (self._strict_state and candidate_id in loaded):
                if self._strict_state:
                    raise ValueError("Fleet candidate registry contains a missing or duplicate candidate ID")
                continue
            try:
                record = FleetCandidateRecord.model_validate(raw_candidate)
            except ValidationError as exc:
                if self._strict_state:
                    raise
                logger.warning("Skipping invalid fleet candidate %s: %s", candidate_id, exc)
                continue
            loaded[candidate_id] = record.model_dump(mode="json", exclude=_LIVE_ENDPOINT_FIELDS)
        self._candidates = loaded
        return payload.get("updated_at") if isinstance(payload, dict) else None

    def _store_candidate_locked(self, record: FleetCandidateRecord) -> None:
        self._put_candidate_locked(record.model_dump(mode="json", exclude=_LIVE_ENDPOINT_FIELDS))

    def _put_candidate_locked(self, record):
        key = record["candidate_id"]
        previous = self._candidates.get(key)
        if previous is None or any(previous.get(k) != record.get(k) for k in _CONNECTION_CLAIM_FIELDS):
            self._connection_claim_epoch += 1
        self._candidates[key] = record

    def _persist_state_locked(self) -> None:
        ordered = [self._candidates[key] for key in sorted(self._candidates)]
        payload = {"version": 1, "updated_at": _now_ms(), "candidates": ordered}
        if not self._strict_state:
            save_json(payload, str(self.state_path))
        else:
            from config import _save_station_json
            _save_station_json(self.state_path.resolve(), payload)
            self._sync_directory(self.state_path.resolve().parent)

    @staticmethod
    def _sync_directory(directory: Path) -> None:
        fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _open_events_for_append(self):
        if self._managed_events:
            return open(self.events_path, "a+b", opener=lambda path, flags: os.open(path, flags | os.O_NOFOLLOW, 0o600))
        return self.events_path.open("a+b")

    def _event_position(self) -> tuple[int, bool]:
        try:
            with self.events_path.open("rb") as stream:
                os.fsync(stream.fileno())
                self._sync_directory(self.events_path.resolve().parent)
                size = stream.seek(0, os.SEEK_END)
                if not size:
                    return 0, False
                stream.seek(-1, os.SEEK_END)
                return size, stream.read(1) != b"\n"
        except FileNotFoundError:
            return 0, False

    def _deliver_event_locked(self, receipt: dict) -> None:
        # The registry lock fences later appends until this exact suffix is
        # durable. Restart can observe zero bytes, a prefix, or the entire line.
        offset = receipt["event_offset"]
        line = (json.dumps(receipt["event"], sort_keys=True) + "\n").encode("utf-8")
        if receipt["separator"]:
            line = b"\n" + line
        with self._open_events_for_append() as stream:
            if stream.seek(0, os.SEEK_END) < offset:
                raise OSError("Fleet enrollment event history is shorter than the enrollment receipt")
            stream.seek(offset)
            written = stream.read(len(line))
            if not line.startswith(written):
                raise OSError("Fleet enrollment event history diverged from the enrollment receipt")
            stream.write(line[len(written):])
            stream.flush()
            os.fsync(stream.fileno())
        self._sync_directory(self.events_path.resolve().parent)

    def _deliver_receipts_locked(self) -> None:
        store = self._station_store
        if not self._delivery_pending:
            return
        for receipt_id, receipt in store.pending_receipts().items():
            candidate = FleetCandidateRecord.model_validate(receipt["event"]["payload"])
            self._project_decision_locked(receipt["previous_candidate"], candidate, receipt.get("previously_accepted", []))
            self._deliver_event_locked(receipt)
            store.finish_receipt(receipt_id)
        self._delivery_pending = False

    def _project_decision_locked(self, previous, candidate, previously_accepted):
        changes = [(previous, candidate.model_dump(mode="json", exclude=_LIVE_ENDPOINT_FIELDS))]
        for old in previously_accepted:
            changes.append((old, {**old, "registration_state": FleetCandidateState.SUPERSEDED.value}))
        # SQLite delivery can restart before or after the registry save. Check all rows before changing any.
        for before, after in changes:
            if self._candidates.get(after["candidate_id"]) not in (before, after):
                raise FleetCandidateConflictError("Fleet candidate changed before enrollment history was saved")
        for _, after in changes:
            self._put_candidate_locked(after)
        self._persist_state_locked()

    @staticmethod
    def _require_current_candidate(record):
        if record.get("registration_state") == FleetCandidateState.SUPERSEDED.value:
            raise FleetCandidateConflictError("This candidate was superseded. Review the current aircraft.")

    def _decision_subject_locked(self, candidate_id):
        record = self._require_candidate_locked(candidate_id)
        if self._station_store is None or record.get("runtime_mode") != self._station_store.mode:
            raise FleetCandidateConflictError("Decision history requires the active SQLite station and mode")
        return record

    def get_decision_receipt(self, candidate_id: str, request_id: uuid.UUID):
        with self._reconciled():
            self._decision_subject_locked(candidate_id)
            receipt = self._station_store.read_receipt(f"decision:{request_id}")
            if receipt is None:
                return None
            if receipt["candidate_id"] != candidate_id:
                raise FleetCandidateConflictError("This decision belongs to another aircraft")
            return {"request_id": request_id, "candidate_id": candidate_id, "action": receipt["operation"],
                    "warnings": receipt["warnings"]}

    def recover_configuration_scope(self, candidate_id, request, *, reviewed, review_scope, load_config,
                                    validate_principal, actor):
        """Commit explicit scope/principal recovery without changing the saved fleet row."""
        with self._reconciled():
            previous = self._decision_subject_locked(candidate_id)
            store = self._station_store
            with store.transaction():
                receipt_id = f"decision:{request.request_id}"
                receipt = store.read_receipt(receipt_id)
                if receipt is not None:
                    if (receipt.get("configuration_review"), receipt["candidate_id"], receipt["request"]) != (
                            reviewed, candidate_id, request.model_dump(mode="json")):
                        raise FleetCandidateConflictError("Request ID already belongs to another enrollment decision")
                    candidate = FleetCandidateRecord.model_validate(receipt["event"]["payload"])
                    if candidate.machine_token_id != previous.get("machine_token_id"):
                        raise FleetCandidateConflictError("This receiver credential has changed. Review it again.")
                    return candidate, receipt["event"]["project_scope"]
                with self.enrolled_receiver(previous["hw_id"], runtime_mode=store.mode, load_config=load_config) as (candidate, _):
                    if candidate.candidate_id != candidate_id:
                        raise FleetCandidateConflictError("Review the current enrolled aircraft.")
                    scope = review_scope(candidate)
                    next_principal = request.machine_token_id
                    if next_principal is not None:
                        validate_principal(next_principal)
                        if any(record.get("machine_token_id") == next_principal
                               and record["candidate_id"] != candidate_id
                               for record in self._candidates.values()):
                            raise FleetCandidateConflictError("This credential already belongs to another enrollment.")
                        candidate = candidate.model_copy(update={"machine_token_id": next_principal})
                    self._stage_decision_locked(receipt_id, "candidate.recovered", previous, candidate, request, [],
                                                candidate_id=candidate_id, operation="recover", configuration_review=reviewed,
                                                event_details={"project_scope": scope, "reviewed_by": actor})
            self._deliver_receipts_locked()
            return candidate, scope

    def submit_decision(self, candidate_id: str, request: FleetCandidateAcceptRequest | FleetCandidateRecoverRequest,
                        *, load_config, save_config, validate_and_process_config, reviewed_project_scope=None, actor=None):
        accepting = isinstance(request, FleetCandidateAcceptRequest)
        action, event_type = ("accept", "candidate.accepted") if accepting else ("recover", "candidate.recovered")
        plan = self._plan_accept_locked if accepting else self._plan_recover_locked
        with self._reconciled():
            store = self._station_store
            with store.transaction() if store is not None else nullcontext():
                if request.request_id is not None:
                    previous = self._decision_subject_locked(candidate_id)
                    receipt_id = f"decision:{request.request_id}"
                    receipt = store.read_receipt(receipt_id)
                    if receipt is not None:
                        # Optional request fields added after a lost response
                        # must not make its original receipt a different action.
                        try:
                            saved_request = type(request).model_validate(receipt["request"]).model_dump(mode="json")
                        except ValidationError:
                            raise FleetCandidateConflictError("Request ID already belongs to another enrollment decision") from None
                        if (receipt["operation"] != action or receipt["candidate_id"] != candidate_id
                                or saved_request != request.model_dump(mode="json")):
                            raise FleetCandidateConflictError("Request ID already belongs to another enrollment decision")
                        return FleetCandidateRecord.model_validate(receipt["event"]["payload"]), receipt["warnings"], True
                else:
                    previous = self._require_candidate_locked(candidate_id)
                    receipt_id = f"{action}:{uuid.uuid4()}"
                if store is not None and previous.get("runtime_mode") != store.mode:
                    raise FleetCandidateConflictError("Select an aircraft from the active station mode")
                self._require_current_candidate(previous)
                fleet = store.read("fleet") if store is not None else list(load_config())
                candidate, warnings, fleet = plan(dict(previous), request, fleet, validate_and_process_config)
                displaced = [] if accepting else [
                    other for other in self._other_candidates_locked(previous)
                    if other.get("hw_id") == candidate.hw_id
                    and other.get("registration_state") == FleetCandidateState.ACCEPTED
                ]
                if displaced and not candidate.node_uuid:
                    raise FleetCandidateConflictError("Recovery of an enrolled receiver requires a companion UUID.")
                affected = {"actor": actor, **({"superseded_candidate_ids": [old["candidate_id"] for old in displaced]} if displaced else {})}
                if store is not None and reviewed_project_scope is not None:
                    scope = reviewed_project_scope(FleetCandidateRecord.model_validate(previous))
                    if scope is not None:
                        affected["project_scope"] = scope
                if store is None:
                    save_config(fleet)
                    self._project_decision_locked(previous, candidate, displaced)
                    self._append_event_locked(event_type, candidate_id, candidate.model_dump(mode="json"), **affected)
                else:
                    store.write("fleet", fleet)
                    self._stage_decision_locked(receipt_id, event_type, previous, candidate, request, warnings,
                                                operation=action, candidate_id=candidate_id,
                                                previously_accepted=displaced, event_details=affected)
            self._deliver_receipts_locked()
            return candidate, warnings, False

    def _stage_decision_locked(self, receipt_id, event_type, previous, candidate, request, warnings,
                               *, event_details=None, **metadata):
        offset, separator = self._event_position()
        # An exception at COMMIT may hide the outcome. Recheck the outbox before the next registry operation.
        self._delivery_pending = True
        self._station_store.record_receipt(receipt_id, {
            **metadata, "request": request.model_dump(mode="json"), "warnings": warnings,
            "previous_candidate": previous, "event_offset": offset, "separator": separator,
            "event": {"timestamp": _now_ms(), "candidate_id": candidate.candidate_id, "event_type": event_type,
                      "payload": candidate.model_dump(mode="json"), **(event_details or {})},
        })

    @contextmanager
    def _reconciled(self):
        with self._lock:
            self._deliver_receipts_locked()
            yield

    def enrollment_history(self, *, runtime_mode=None, limit=50):
        from enrollment_history import read_enrollment_history
        with self._reconciled():
            if not self.events_path.exists():
                return {"events": [], "limited": False}
            return read_enrollment_history(self.events_path, self._candidates,
                                           runtime_mode=runtime_mode, limit=limit)

    def _append_event_locked(self, event_type: str, candidate_id: str, payload: dict[str, Any], **details) -> None:
        event = {
            "timestamp": _now_ms(),
            "event_type": event_type,
            "candidate_id": candidate_id,
            "payload": payload,
            **details,
        }
        with self._open_events_for_append() as stream:
            # Preserve an older journal ending without a newline.
            if stream.seek(0, os.SEEK_END):
                stream.seek(-1, os.SEEK_END)
                if stream.read(1) != b"\n":
                    stream.write(b"\n")
            stream.write((json.dumps(event, sort_keys=True) + "\n").encode("utf-8"))

    def _candidate_key_seed(self, *, runtime_mode: Optional[str], node_uuid: Optional[str], hw_id: Optional[str]) -> str:
        base_id = node_uuid or (f"hw-{hw_id}" if hw_id else None) or f"candidate-{uuid.uuid4().hex[:8]}"
        seed = f"{runtime_mode}:{base_id}" if runtime_mode else base_id
        return f"{seed}:{uuid.uuid4().hex[:8]}" if seed in self._candidates else seed

    def _find_candidate_key_locked(
        self,
        *,
        node_uuid: Optional[str],
        hw_id: Optional[str],
        runtime_mode: Optional[str] = None,
    ) -> Optional[str]:
        domain = [(key, record) for key, record in self._candidates.items()
                  if record.get("runtime_mode") == runtime_mode]
        if node_uuid:
            identified = [key for key, record in domain if record.get("node_uuid") == node_uuid
                          and (not hw_id or record.get("hw_id") in (None, hw_id))]
            if len(identified) == 1:
                return identified[0]
        if not hw_id:
            return None
        matches = [(key, record) for key, record in domain if record.get("hw_id") == hw_id]
        if len(matches) == 1:
            key, record = matches[0]
            if not record.get("node_uuid") or (not node_uuid and not record.get("endpoint_observation_supported")):
                return key
        return None

    @staticmethod
    def _report_window(report, received_at, live_ms):
        # Both the station's receipt and the source timestamp must be fresh.
        return max(received_at, report.observed_at_ms - live_ms), min(received_at, report.observed_at_ms) + live_ms

    def _advance_claim_clock_locked(self, now_ms):
        previous, self._claim_clock_ms = self._claim_clock_ms, now_ms
        if now_ms >= previous and (self._next_claim_change_ms is None or now_ms < self._next_claim_change_ms):
            return
        live_ms = resolve_presence_thresholds().live_sec * 1000
        self._next_claim_change_ms = None
        for report, received_at, _, _ in self._endpoint_reports.values():
            start, end = self._report_window(report, received_at, live_ms)
            if (start <= previous <= end) != (start <= now_ms <= end):
                self._connection_claim_epoch += 1
            boundary = start if now_ms < start else int(end) + 1
            if boundary > now_ms:
                self._schedule_claim_check(boundary)

    def _schedule_claim_check(self, boundary):
        if self._next_claim_change_ms is None or boundary < self._next_claim_change_ms:
            self._next_claim_change_ms = boundary

    def _remember_endpoint_report_locked(self, record, report, now_ms, principal, process_boot_id):
        self._advance_claim_clock_locked(now_ms)
        live_ms = resolve_presence_thresholds().live_sec * 1000
        previous = self._current_endpoint_report_locked(record, now_ms, live_ms)
        if previous is None or {a.ip for a in previous.addresses} != {a.ip for a in report.addresses}:
            self._connection_claim_epoch += 1
        self._endpoint_reports[record["candidate_id"]] = (report, now_ms, principal, process_boot_id)
        _, end = self._report_window(report, now_ms, live_ms)
        self._schedule_claim_check(int(end) + 1)

    def connection_claim_epoch(self):
        with self._lock:
            self._advance_claim_clock_locked(_now_ms())
            return self._connection_claim_epoch

    def _current_endpoint_report_locked(self, record, now_ms, live_ms):
        observation = self._endpoint_reports.get(record["candidate_id"])
        if observation is None:
            return None
        report, received_at, _, _ = observation
        start, end = self._report_window(report, received_at, live_ms)
        if start <= now_ms <= end and _endpoint_identity_matches(report, record):
            return report
        return None

    def _other_candidates_locked(self, record):
        return (
            other for other in self._candidates.values()
            if other["candidate_id"] != record["candidate_id"]
            and other.get("runtime_mode") == record.get("runtime_mode")
        )

    def _has_competing_hw_id_locked(self, record):
        return any(
            other.get("hw_id") == record.get("hw_id") and other.get("registration_state") not in _RESOLVED_STATES
            for other in self._other_candidates_locked(record)
        )

    def _has_competing_node_uuid_locked(self, record):
        node_uuid = record.get("node_uuid")
        hw_id = record.get("hw_id")
        if not node_uuid or not hw_id:
            return False
        return any(
            other.get("node_uuid") == node_uuid
            and other.get("hw_id") not in (None, hw_id)
            and other.get("registration_state") in {
                FleetCandidateState.PENDING_OPERATOR_REVIEW.value,
                FleetCandidateState.CONFLICT.value,
                FleetCandidateState.ACCEPTED.value,
            }
            for other in self._other_candidates_locked(record)
        )

    def _endpoint_owners_locked(self, now_ms, live_ms):
        owners: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for candidate_id in self._endpoint_reports:
            record = self._candidates[candidate_id]
            state = record.get("registration_state")
            if state in _RESOLVED_STATES and state != FleetCandidateState.ACCEPTED.value:
                continue
            report = self._current_endpoint_report_locked(record, now_ms, live_ms)
            if report is None:
                continue
            for ip in {entry.ip for entry in report.addresses}:
                claims = owners.setdefault((report.runtime_mode, ip), [])
                # Two distinct claimants are enough to find an owner other than the selected candidate.
                if len(claims) < 2:
                    claims.append((candidate_id, f"H{report.hw_id} ({report.node_uuid})"))
        return owners

    @staticmethod
    def _other_endpoint_owner(record, address, owners):
        claims = owners.get((record.get("runtime_mode"), address), ())
        return next((owner for candidate_id, owner in claims if candidate_id != record["candidate_id"]), None)

    def _resolve_candidate_address_locked(
        self, record, ip, endpoint_review: EndpointReview | None, fleet, *, existing_hw_id=None, fallback=None,
    ):
        if self._has_competing_hw_id_locked(record):
            raise FleetCandidateConflictError("Another active candidate uses this hardware ID. Review its identity first.")
        if self._has_competing_node_uuid_locked(record):
            raise FleetCandidateConflictError("Another hardware ID uses this companion UUID. Review its identity first.")
        requested = _normalize_ip(ip)
        if endpoint_review is not None and not requested:
            raise FleetCandidateValidationError("Choose a reported interface address")
        if record.get("endpoint_observation_supported") and not requested:
            raise FleetCandidateValidationError("Choose a control address before saving this candidate")
        address = requested or _normalize_ip(record.get("primary_control_ip")) or fallback
        if not address:
            return None
        address = _review_address(address, fleet, existing_hw_id=existing_hw_id)
        now_ms = _now_ms()
        live_ms = resolve_presence_thresholds().live_sec * 1000
        if endpoint_review is not None:
            report = self._current_endpoint_report_locked(record, now_ms, live_ms)
            if not (
                report and _endpoint_identity_matches(endpoint_review, record)
                and any(entry.ip == address and entry.interface == endpoint_review.interface for entry in report.addresses)
            ):
                raise FleetCandidateConflictError("The selected interface address is no longer current. Review the address again.")
        owner = self._other_endpoint_owner(record, address, self._endpoint_owners_locked(now_ms, live_ms))
        if owner is not None:
            raise FleetCandidateConflictError(f"Address {address} is also reported by {owner}")
        return address

    def _build_candidate_locked(
        self,
        *,
        candidate_id: str,
        runtime_mode: Optional[str],
        hw_id: Optional[str],
        node_uuid: Optional[str],
        first_seen: int,
    ) -> dict[str, Any]:
        return FleetCandidateRecord(
            candidate_id=candidate_id,
            runtime_mode=runtime_mode,
            node_uuid=node_uuid,
            hw_id=hw_id,
            first_seen=first_seen,
            last_seen=first_seen,
            registration_state=FleetCandidateState.PENDING_OPERATOR_REVIEW,
        ).model_dump(mode="json")

    def _configured_maps(self, config_entries: list[dict[str, Any]]) -> tuple[dict[str, str | None], dict[str, str]]:
        address_by_hw: dict[str, str | None] = {}
        owner_by_ip: dict[str, str] = {}
        for entry in config_entries:
            hw_id = _normalize_string(entry.get("hw_id"))
            if hw_id:
                ip = _normalize_ip(entry.get("ip"))
                # Duplicate hardware rows still claim the ID but have no unique address to review.
                address_by_hw[hw_id] = None if hw_id in address_by_hw else ip
                if ip:
                    owner_by_ip[ip] = hw_id
        return address_by_hw, owner_by_ip

    def _refresh_candidate_state_locked(
        self,
        raw_record: dict[str, Any],
        *,
        fleet_index: tuple[dict[str, str | None], dict[str, str]],
        now_ms: Optional[int] = None,
        endpoint_owners: Optional[dict] = None,
    ) -> FleetCandidateRecord:
        now_ms = now_ms or _now_ms()
        record = dict(raw_record)
        state = _normalize_string(record.get("registration_state")) or FleetCandidateState.PENDING_OPERATOR_REVIEW.value
        address_by_hw, configured_ips = fleet_index
        conflict_reasons: list[str] = []

        hw_id = _normalize_string(record.get("hw_id"))
        runtime_mode = _normalize_runtime_mode(record.get("runtime_mode"))
        if not hw_id and not _normalize_string(record.get("node_uuid")):
            conflict_reasons.append("missing_identity")

        if state not in _RESOLVED_STATES:
            if hw_id and hw_id in address_by_hw:
                conflict_reasons.append("hw_id_already_in_fleet")

            for ip in record.get("ip_addresses") or []:
                normalized_ip = _normalize_ip(ip)
                if not normalized_ip:
                    continue
                owner = configured_ips.get(normalized_ip)
                if owner and owner != hw_id:
                    conflict_reasons.append("ip_already_in_fleet")
                    break

            if hw_id and self._has_competing_hw_id_locked(record):
                conflict_reasons.append("duplicate_candidate_hw_id")
            if self._has_competing_node_uuid_locked(record):
                conflict_reasons.append("duplicate_candidate_node_uuid")

            state = (
                FleetCandidateState.CONFLICT.value
                if conflict_reasons
                else FleetCandidateState.PENDING_OPERATOR_REVIEW.value
            )

        last_heartbeat = record.get("last_heartbeat")
        heartbeat_age_sec = None
        heartbeat_status = "unknown"
        thresholds = resolve_presence_thresholds()
        if last_heartbeat and last_heartbeat <= now_ms:
            heartbeat_age_sec = (now_ms - last_heartbeat) // 1000
            if heartbeat_age_sec <= thresholds.live_sec:
                heartbeat_status = "online"
            elif heartbeat_age_sec <= thresholds.stale_sec:
                heartbeat_status = "stale"
            else:
                heartbeat_status = "offline"

        record["registration_state"] = state
        record["runtime_mode"] = runtime_mode
        record["conflict_reasons"] = sorted(set(conflict_reasons))
        record["heartbeat_age_sec"] = heartbeat_age_sec
        record["heartbeat_status"] = heartbeat_status
        record["ip_addresses"] = sorted({_normalize_ip(ip) for ip in record.get("ip_addresses") or [] if _normalize_ip(ip)})
        endpoint_report = self._current_endpoint_report_locked(record, now_ms, thresholds.live_sec * 1000)
        changed_address = False
        if (state == FleetCandidateState.ACCEPTED and endpoint_owners is not None
                and endpoint_report and endpoint_report.addresses):
            try:
                saved = str(IPv4Address(address_by_hw.get(hw_id) or ""))
            except AddressValueError:
                # The device reports IPv4 interfaces. DNS names and IPv6 addresses cannot be compared here.
                pass
            else:
                changed_address = all(entry.ip != saved for entry in endpoint_report.addresses)
        if endpoint_report is not None and (state not in _RESOLVED_STATES or changed_address):
            record["endpoint_report"] = endpoint_report
            if endpoint_owners:
                record["endpoint_conflicts"] = {
                    address: owner for address in {entry.ip for entry in endpoint_report.addresses}
                    if (owner := self._other_endpoint_owner(record, address, endpoint_owners))
                }
        return FleetCandidateRecord.model_validate(record)

    @contextmanager
    def enrolled_receiver(self, hw_id: str, *, runtime_mode: str, load_config,
                          require_unique_machine_principal: bool = False):
        """Hold enrollment and managed station data stable for a local review.

        Legacy file-backed stations keep the registry lock and read the fleet once.
        Release this scope before contacting the receiver.
        """
        with (
            self._reconciled(),
            self._station_store.snapshot() if self._station_store is not None else nullcontext(),
        ):
            claims = [r for r in self._candidates.values() if r.get("runtime_mode") == runtime_mode
                      and r.get("registration_state") not in {"ignored", "rejected", "superseded"}]
            matches = [r for r in claims if r.get("hw_id") == hw_id]
            configured = [r for r in load_config() if str(r.get("hw_id")) == hw_id]
            if len(matches) != 1 or len(configured) != 1:
                raise FleetCandidateConflictError("Review this aircraft's enrollment and configured hardware ID.")
            candidate = matches[0]
            node_uuid = candidate.get("node_uuid")
            if (candidate.get("registration_state") != FleetCandidateState.ACCEPTED or not node_uuid
                    or sum(r.get("node_uuid") == node_uuid for r in claims) != 1):
                raise FleetCandidateConflictError("A unique enrolled receiver identity is required.")
            if require_unique_machine_principal and not self._unique_machine_principal_locked(candidate):
                raise FleetCandidateConflictError("Announce this aircraft with its own drone API token before reviewing delivery.")
            yield FleetCandidateRecord.model_validate(candidate), configured[0]

    def _unique_machine_principal_locked(self, candidate):
        principal = candidate.get("machine_token_id")
        # Retired hardware and other modes can still possess a shared token.
        if principal and not any(record.get("machine_token_id") == principal
                and record.get("node_uuid") != candidate.get("node_uuid") for record in self._candidates.values()):
            return principal
        return None

    def _connection_owner_locked(self, raw, fleet, address):
        other = address_conflict_owner(address, fleet, exclude_hw_id=raw["hw_id"])
        if other:
            return f"H{other}"
        owners = self._endpoint_owners_locked(_now_ms(), resolve_presence_thresholds().live_sec * 1000)
        return self._other_endpoint_owner(raw, address, owners)

    def _connection_review_locked(self, candidate_id, fleet):
        raw = self._candidates.get(candidate_id)
        if raw is None:
            raise FleetCandidateNotFoundError("Aircraft enrollment was not found.")
        store = self._station_store
        if raw.get("runtime_mode") != store.mode:
            raise FleetCandidateConflictError("Review this aircraft in its enrolled station mode.")
        with self.enrolled_receiver(raw["hw_id"], runtime_mode=store.mode, load_config=lambda: fleet) as (candidate, row):
            if candidate.candidate_id != candidate_id:
                raise FleetCandidateConflictError("The enrolled receiver changed.")
            # The active fleet owns the preferred address. Heartbeats only suggest additional paths.
            primary = host_address(row["ip"])
            hint = row.get("backup_ip")
            decision, accepted, receipt = store.connection_review_basis(candidate_id)
            if accepted and (
                (accepted.get("hw_id"), accepted.get("node_uuid"), accepted.get("runtime_mode")) !=
                (candidate.hw_id, candidate.node_uuid, store.mode)
                or accepted.get("registration_state") != FleetCandidateState.ACCEPTED.value
                or host_address(accepted.get("primary_control_ip")) != primary
            ):
                raise FleetCandidateConflictError("Review the enrolled receiver and preferred address again.")
            binding = [candidate_id, candidate.node_uuid, candidate.hw_id, store.mode,
                       decision or f"restored:{candidate.first_seen}"]
            incarnation = content_digest(binding, ())
            receipt = receipt or {}
            revision = content_digest([incarnation, primary, hint, receipt.get("review_id")], ())
            proof_mode = receipt.get("proof_mode", "direct")
            principal = self._unique_machine_principal_locked(raw) if proof_mode == "reported_peer" else None
            enabled = bool(hint and receipt.get("enabled") and receipt.get("incarnation") == incarnation
                           and receipt.get("backup_ip") == hint and receipt.get("primary_ip") == primary
                           and (proof_mode == "direct" or (proof_mode == "reported_peer" and principal
                                                          and receipt.get("machine_token_id") == principal))
                           and not self._connection_owner_locked(raw, fleet, hint)
                           and not self._connection_owner_locked(raw, fleet, primary))
            report = self._current_endpoint_report_locked(raw, _now_ms(), resolve_presence_thresholds().live_sec * 1000)
            suggestions = [{"address": a.ip, "interface": a.interface, "network": a.network}
                           for a in (report.addresses if report else ()) if a.ip != primary
                           and not self._connection_owner_locked(raw, fleet, a.ip)]
            return ConnectionReview(candidate_id=candidate_id, node_uuid=candidate.node_uuid, hw_id=candidate.hw_id,
                                    runtime_mode=store.mode, incarnation=incarnation, revision=revision,
                                    primary_ip=primary, backup_ip=hint, enabled=enabled, suggestions=suggestions,
                                    proof_mode=proof_mode if enabled else None)

    def _connection_store(self):
        if self._station_store is None:
            raise FleetCandidateConflictError("This station needs managed storage to approve a backup address.")
        return self._station_store

    def inspect_connections(self, candidate_id):
        store = self._connection_store()
        with self._reconciled(), store.snapshot():
            return self._connection_review_locked(candidate_id, store.read("fleet"))

    def _check_proposal_locked(self, candidate_id, request, fleet):
        review = self._connection_review_locked(candidate_id, fleet)
        if review.revision != request.expected_revision:
            raise FleetCandidateConflictError("Enrollment or connection settings changed. Review the current addresses.")
        if getattr(request, "enabled", False):
            owner = self._connection_owner_locked(self._candidates[candidate_id], fleet, review.primary_ip)
            if owner:
                raise FleetCandidateConflictError(f"Preferred address {review.primary_ip} belongs to {owner}.")
        if request.backup_ip:
            if request.backup_ip == review.primary_ip:
                raise FleetCandidateConflictError("Choose a backup address different from the preferred address.")
            owner = self._connection_owner_locked(self._candidates[candidate_id], fleet, request.backup_ip)
            if owner:
                raise FleetCandidateConflictError(f"Address {request.backup_ip} belongs to {owner}.")
        return review

    def _reported_peer_locked(self, candidate_id, address):
        candidate = self._candidates[candidate_id]
        report = self._current_endpoint_report_locked(candidate, _now_ms(), resolve_presence_thresholds().live_sec * 1000)
        if report is None or not any(entry.ip == address for entry in report.addresses):
            return None
        observation = self._endpoint_reports[candidate_id]
        principal = observation[2]
        if principal and principal == self._unique_machine_principal_locked(candidate):
            return observation
        return None

    def _verify_connection(self, candidate_id, request, *, identify):
        store = self._connection_store()
        with self._reconciled(), store.snapshot():
            review = self._check_proposal_locked(candidate_id, request, store.read("fleet"))
        probe = identify(request.backup_ip)
        if not isinstance(probe, IdentityProbe):
            probe = IdentityProbe(probe)
        observed = probe.identity
        with self._reconciled(), store.snapshot():
            self._check_proposal_locked(candidate_id, request, store.read("fleet"))
            report = self._reported_peer_locked(candidate_id, request.backup_ip) if probe.unreachable else None
        verified = bool(observed and review.matches_identity(hw_id=observed.hw_id, node_uuid=observed.node_uuid,
                                                              runtime_mode=observed.runtime_mode))
        proof_mode = None
        if verified:
            proof_mode = "direct"
            reason = "The enrolled board answered at this address."
        elif observed:
            reason = "A different board answered. Check the backup address."
        elif report is not None:
            preferred = identify(review.primary_ip)
            if isinstance(preferred, IdentityProbe):
                preferred = preferred.identity
            with self._reconciled(), store.snapshot():
                self._check_proposal_locked(candidate_id, request, store.read("fleet"))
                if self._reported_peer_locked(candidate_id, request.backup_ip) != report:
                    raise FleetCandidateConflictError("The aircraft's address report changed. Verify the backup again.")
            boot = report[3]
            if (preferred is not None and review.matches_identity(hw_id=preferred.hw_id, node_uuid=preferred.node_uuid,
                    runtime_mode=preferred.runtime_mode) and (boot is None or preferred.native_boot_id == boot)):
                verified, proof_mode = True, "reported_peer"
                reason = "Reported by the enrolled board for aircraft-to-aircraft use. The station could not reach it directly."
            else:
                reason = "The aircraft report could not be matched to the serving board at the preferred address."
        else:
            reason = "The board identity service did not answer with a usable identity. Check the address and board software."
        return ConnectionProbeResult(address=request.backup_ip, verified=verified, reason=reason, proof_mode=proof_mode), report

    def probe_connection(self, candidate_id, request, *, identify):
        result, _ = self._verify_connection(candidate_id, request, identify=identify)
        return result

    def save_connections(self, candidate_id, request, *, identify, actor):
        peer_report, proof_mode = None, "direct"
        if request.enabled:
            proof, peer_report = self._verify_connection(candidate_id, request, identify=identify)
            if not proof.verified:
                raise FleetCandidateConflictError(proof.reason)
            proof_mode = proof.proof_mode
        store = self._connection_store()
        with self._reconciled(), store.transaction():
            fleet = store.read("fleet")
            review = self._check_proposal_locked(candidate_id, request, fleet)
            if proof_mode == "reported_peer" and self._reported_peer_locked(candidate_id, request.backup_ip) != peer_report:
                raise FleetCandidateConflictError("The aircraft's address report changed. Verify the backup again.")
            row = next(row for row in fleet if str(row["hw_id"]) == review.hw_id)
            if request.backup_ip is None:
                row.pop("backup_ip", None)
            else:
                row["backup_ip"] = request.backup_ip
            store.write("fleet", fleet)
            receipt_id = f"connection:{uuid.uuid4()}"
            store.record_receipt(receipt_id, {
                "connection_candidate_id": candidate_id, "connection_hw_id": review.hw_id,
                "review_id": receipt_id, "actor": actor,
                "timestamp": _now_ms(), "incarnation": review.incarnation, "primary_ip": review.primary_ip,
                "backup_ip": request.backup_ip, "enabled": request.enabled,
                "proof_mode": proof_mode,
                **({"machine_token_id": peer_report[2]} if proof_mode == "reported_peer" else {}),
            })
            # This review has no JSON registry projection. Finish it within the same transaction.
            store.finish_receipt(receipt_id)
            return self._connection_review_locked(candidate_id, fleet)

    def get_control_policy(self, hw_id, primary_ip):
        """Return a local approved pair only while its exact enrolled and configured binding is current."""
        store = self._station_store
        if store is None:
            return None
        with self._reconciled(), store.snapshot():
            fleet = store.read("fleet")
            if not any(str(row.get("hw_id")) == str(hw_id) and row.get("backup_ip") for row in fleet):
                return None
            try:
                with self.enrolled_receiver(str(hw_id), runtime_mode=store.mode, load_config=lambda: fleet) as (candidate, row):
                    if host_address(primary_ip) != host_address(row["ip"]):
                        return None
                    review = self._connection_review_locked(candidate.candidate_id, fleet)
            except (FleetCandidateConflictError, ValueError):
                return None
            if review.enabled:
                return ControlPolicy(**review.model_dump(include=set(ControlPolicy.model_fields)))
            return None

    def control_policy_snapshot(self):
        """One read snapshot for the station's explicitly enabled address pairs."""
        store = self._station_store
        if store is None:
            return {}
        with self._reconciled(), store.snapshot():
            fleet = store.read('fleet')
            policies = {}
            for row in fleet:
                if row.get('backup_ip'):
                    policy = self.get_control_policy(str(row['hw_id']), row['ip'])
                    if policy is not None:
                        policies[policy.hw_id] = policy
            return policies

    def list_candidates(
        self,
        *,
        load_config,
        include_inactive: bool = False,
        runtime_mode: Optional[str] = None,
    ) -> list[FleetCandidateRecord]:
        normalized_runtime_mode = _normalize_runtime_mode(runtime_mode)
        with self._reconciled():
            fleet_index = self._configured_maps(load_config())
            now_ms = _now_ms()
            endpoint_owners = self._endpoint_owners_locked(now_ms, resolve_presence_thresholds().live_sec * 1000)
            results: list[FleetCandidateRecord] = []
            for candidate_id in sorted(self._candidates):
                raw_record = self._candidates[candidate_id]
                record = self._refresh_candidate_state_locked(
                    raw_record, fleet_index=fleet_index, now_ms=now_ms, endpoint_owners=endpoint_owners,
                )
                self._store_candidate_locked(record)
                if normalized_runtime_mode and record.runtime_mode != normalized_runtime_mode:
                    continue
                if include_inactive or record.registration_state.value not in _RESOLVED_STATES:
                    results.append(record)
            self._persist_state_locked()
            return sorted(results, key=_active_candidate_sort_key)

    def get_candidate(self, candidate_id: str, *, load_config) -> FleetCandidateRecord:
        normalized_candidate_id = _normalize_string(candidate_id)
        with self._reconciled():
            raw_record = self._candidates.get(normalized_candidate_id or "")
            if raw_record is None:
                raise FleetCandidateNotFoundError(f"Candidate {candidate_id} not found")
            now_ms = _now_ms()
            endpoint_owners = self._endpoint_owners_locked(now_ms, resolve_presence_thresholds().live_sec * 1000)
            record = self._refresh_candidate_state_locked(
                raw_record, fleet_index=self._configured_maps(load_config()), now_ms=now_ms, endpoint_owners=endpoint_owners,
            )
            self._store_candidate_locked(record)
            self._persist_state_locked()
            return record

    def observe_heartbeat(self, heartbeat: dict[str, Any], *, load_config, machine_token_id=None,
                          process_boot_id=None) -> Optional[FleetCandidateRecord]:
        hw_id = _normalize_string(heartbeat.get("hw_id"))
        if not hw_id:
            return None

        heartbeat_ip = _normalize_ip(heartbeat.get("ip"))
        runtime_mode = _normalize_runtime_mode(heartbeat.get("runtime_mode"))
        network = heartbeat.get("network_info")
        has_endpoint_metadata = isinstance(network, dict) and "enrollment_endpoints" in network

        with self._reconciled():
            now_ms = _now_ms()
            report = _heartbeat_endpoint_report(heartbeat, hw_id, runtime_mode, now_ms)
            config_entries = load_config()
            fleet_index = self._configured_maps(config_entries)
            configured_hw_ids, _ = fleet_index
            candidate_key = None
            if report is not None:
                candidate_key = next((
                    key for key, record in self._candidates.items()
                    if record.get("last_announce") is not None and _endpoint_identity_matches(report, record)
                ), None)
            if candidate_key is None:
                report = None
                candidate_key = self._find_candidate_key_locked(node_uuid=None, hw_id=hw_id, runtime_mode=runtime_mode)
                if candidate_key and has_endpoint_metadata and self._candidates[candidate_key].get("node_uuid"):
                    # An unbound or malformed report cannot update an announced identity.
                    return None
            is_new_candidate = False

            if candidate_key is None:
                if hw_id in configured_hw_ids or (report is None and any(
                    record.get("runtime_mode") == runtime_mode and record.get("hw_id") == hw_id
                    for record in self._candidates.values()
                )):
                    return None
                candidate_key = self._candidate_key_seed(runtime_mode=runtime_mode, node_uuid=None, hw_id=hw_id)
                self._put_candidate_locked(self._build_candidate_locked(
                    candidate_id=candidate_key,
                    runtime_mode=runtime_mode,
                    hw_id=hw_id,
                    node_uuid=None,
                    first_seen=now_ms,
                ))
                is_new_candidate = True

            record = dict(self._candidates[candidate_key])
            if report is not None:
                previous = self._endpoint_reports.get(candidate_key)
                if previous is not None and report.observed_at_ms <= previous[0].observed_at_ms:
                    return None
                record["endpoint_observation_supported"] = True
                principal = self._unique_machine_principal_locked(record) if machine_token_id else None
                if record.get("registration_state") != FleetCandidateState.ACCEPTED or principal != machine_token_id:
                    principal = None
                self._remember_endpoint_report_locked(record, report, now_ms, principal, process_boot_id if principal else None)
            previous_state = _normalize_string(record.get("registration_state")) or FleetCandidateState.PENDING_OPERATOR_REVIEW.value
            record["hw_id"] = hw_id
            record["runtime_mode"] = runtime_mode or record.get("runtime_mode")
            record["first_seen"] = min(record["first_seen"], now_ms)
            record["last_seen"] = now_ms
            record["last_heartbeat"] = now_ms

            reported_pos_id = _normalize_string(heartbeat.get("pos_id"))
            detected_pos_id = _normalize_string(heartbeat.get("detected_pos_id"))
            if reported_pos_id:
                record["reported_pos_id"] = reported_pos_id
            if detected_pos_id:
                record["detected_pos_id"] = detected_pos_id
            # Only legacy senders can suggest an address outside the identity-bound report.
            if heartbeat_ip and not has_endpoint_metadata and previous_state not in _RESOLVED_STATES:
                ip_addresses = list(record.get("ip_addresses") or [])
                if heartbeat_ip not in ip_addresses:
                    ip_addresses.append(heartbeat_ip)
                record["ip_addresses"] = ip_addresses
                record["primary_control_ip"] = heartbeat_ip

            refreshed = self._refresh_candidate_state_locked(record, fleet_index=fleet_index, now_ms=now_ms)
            self._store_candidate_locked(refreshed)
            self._persist_state_locked()

            if is_new_candidate:
                self._append_event_locked("candidate.first_seen", candidate_key, refreshed.model_dump(mode="json"))
            elif refreshed.registration_state.value != previous_state:
                self._append_event_locked(
                    "candidate.state_changed",
                    candidate_key,
                    {
                        "previous_state": previous_state,
                        "new_state": refreshed.registration_state.value,
                        "conflict_reasons": refreshed.conflict_reasons,
                    },
                )
            return refreshed

    def announce_candidate(
        self, request: FleetCandidateAnnounceRequest, *, load_config, machine_token_id: str | None = None
    ) -> FleetCandidateRecord:
        hw_id = _normalize_string(request.hw_id)
        node_uuid = _normalize_string(request.node_uuid)
        hostname = _normalize_string(request.hostname)
        runtime_mode = _normalize_runtime_mode(request.runtime_mode)
        with self._reconciled():
            now_ms = _now_ms()
            config_entries = load_config()
            candidate_key = self._find_candidate_key_locked(
                node_uuid=node_uuid,
                hw_id=hw_id,
                runtime_mode=runtime_mode,
            ) or self._candidate_key_seed(runtime_mode=runtime_mode, node_uuid=node_uuid, hw_id=hw_id)
            record = dict(
                self._candidates.get(candidate_key)
                or self._build_candidate_locked(
                    candidate_id=candidate_key,
                    runtime_mode=runtime_mode,
                    hw_id=hw_id,
                    node_uuid=node_uuid,
                    first_seen=now_ms,
                )
            )
            if machine_token_id:
                observed = record.get("machine_token_id")
                if observed and observed != machine_token_id:
                    raise FleetCandidateConflictError("This candidate already has a different machine principal observation.")
                # Hardware-only legacy announcements can merge into another UUID's record.
                if node_uuid and hw_id and runtime_mode and record.get("registration_state") != FleetCandidateState.ACCEPTED:
                    record["machine_token_id"] = machine_token_id
            previous_state = _normalize_string(record.get("registration_state")) or FleetCandidateState.PENDING_OPERATOR_REVIEW.value

            record.update(
                {
                    "node_uuid": node_uuid or record.get("node_uuid"),
                    "runtime_mode": runtime_mode or record.get("runtime_mode"),
                    "hw_id": hw_id or record.get("hw_id"),
                    "hostname": hostname or record.get("hostname"),
                    "role_hint": _normalize_string(request.role_hint) or record.get("role_hint"),
                    "repo_url": _normalize_string(request.repo_url) or record.get("repo_url"),
                    "branch": _normalize_string(request.branch) or record.get("branch"),
                    "commit": _normalize_string(request.commit) or record.get("commit"),
                    "bootstrap_version": _normalize_string(request.bootstrap_version) or record.get("bootstrap_version"),
                    "bootstrap_status": _normalize_string(request.bootstrap_status) or record.get("bootstrap_status"),
                    "network_mode": _normalize_string(request.network_mode) or record.get("network_mode"),
                    "primary_control_ip": (
                        _normalize_ip(request.primary_control_ip)
                        if previous_state not in _RESOLVED_STATES else None
                    ) or record.get("primary_control_ip"),
                    "mavlink_routing_mode": _normalize_string(request.mavlink_routing_mode) or record.get("mavlink_routing_mode"),
                    "mavlink_input_type": _normalize_string(request.mavlink_input_type) or record.get("mavlink_input_type"),
                    "mavlink_input_device": _normalize_string(request.mavlink_input_device) or record.get("mavlink_input_device"),
                    "first_seen": min(record["first_seen"], now_ms),
                    "last_seen": now_ms,
                    "last_announce": now_ms,
                }
            )
            if record.get("primary_control_ip"):
                ip_addresses = list(record.get("ip_addresses") or [])
                if record["primary_control_ip"] not in ip_addresses:
                    ip_addresses.append(record["primary_control_ip"])
                record["ip_addresses"] = ip_addresses

            refreshed = self._refresh_candidate_state_locked(record, fleet_index=self._configured_maps(config_entries), now_ms=_now_ms())
            self._store_candidate_locked(refreshed)
            self._persist_state_locked()
            self._append_event_locked("candidate.announced", candidate_key, refreshed.model_dump(mode="json"))
            if refreshed.registration_state.value != previous_state:
                self._append_event_locked(
                    "candidate.state_changed",
                    candidate_key,
                    {
                        "previous_state": previous_state,
                        "new_state": refreshed.registration_state.value,
                        "conflict_reasons": refreshed.conflict_reasons,
                    },
                )
            return refreshed

    def _require_candidate_locked(self, candidate_id: str) -> dict[str, Any]:
        normalized_candidate_id = _normalize_string(candidate_id)
        raw_record = self._candidates.get(normalized_candidate_id or "")
        if raw_record is None:
            raise FleetCandidateNotFoundError(f"Candidate {candidate_id} not found")
        return dict(raw_record)

    def accept_candidate(
        self,
        candidate_id: str,
        request: FleetCandidateAcceptRequest,
        *,
        load_config,
        save_config,
        validate_and_process_config,
        actor=None,
    ) -> tuple[FleetCandidateRecord, list[str]]:
        candidate, warnings, _ = self.submit_decision(
            candidate_id, request, load_config=load_config, save_config=save_config,
            validate_and_process_config=validate_and_process_config, actor=actor,
        )
        return candidate, warnings

    def _plan_accept_locked(self, record, request, config_entries, validate_and_process_config):
        candidate_hw_id = _normalize_hw_id_int(record.get("hw_id"))

        if any(_normalize_string(entry.get("hw_id")) == str(candidate_hw_id) for entry in config_entries):
            raise FleetCandidateConflictError(f"hw_id {candidate_hw_id} is already enrolled in fleet config")

        candidate_ip = self._resolve_candidate_address_locked(record, request.ip, request.endpoint_review, config_entries)
        if not candidate_ip:
            raise FleetCandidateValidationError("Accepted candidate requires a control-plane IP")

        new_entry = {
            "hw_id": candidate_hw_id,
            "pos_id": int(request.pos_id),
            "ip": candidate_ip,
            "serial_port": request.serial_port,
            "baudrate": int(request.baudrate),
        }
        if request.mavlink_port is not None:
            new_entry["mavlink_port"] = int(request.mavlink_port)
        if request.color:
            new_entry["color"] = request.color
        if request.callsign:
            new_entry["callsign"] = request.callsign
        if request.notes:
            new_entry["notes"] = request.notes

        report = validate_and_process_config([*config_entries, new_entry])
        summary = report.get("summary", {})
        if int(summary.get("duplicate_hw_ids_count", 0) or 0) > 0:
            raise FleetCandidateConflictError("Candidate acceptance would create duplicate hw_id entries")
        if int(summary.get("duplicates_count", 0) or 0) > 0:
            raise FleetCandidateConflictError("Candidate acceptance would create duplicate pos_id assignments")

        record["registration_state"] = FleetCandidateState.ACCEPTED.value
        record["resolution"] = "accepted_as_new"
        record["replacement_target_hw_id"] = None
        record["replacement_target_pos_id"] = str(request.pos_id)
        record["primary_control_ip"] = candidate_ip
        record["conflict_reasons"] = []
        if request.notes:
            record["notes"] = request.notes
        refreshed = self._refresh_candidate_state_locked(
            record, fleet_index=self._configured_maps(report["updated_config"]), now_ms=_now_ms(),
        )
        warnings = []
        missing_trajectories = summary.get("missing_trajectories_count", 0) or 0
        role_swaps = summary.get("role_swaps_count", 0) or 0
        if missing_trajectories:
            warnings.append(f"{missing_trajectories} trajectory file warning(s) remain after acceptance")
        if role_swaps:
            warnings.append(f"{role_swaps} role-swap warning(s) remain after acceptance")
        return refreshed, warnings, report["updated_config"]

    def replace_candidate(
        self,
        candidate_id: str,
        request: FleetCandidateReplaceRequest,
        *,
        load_config,
        save_config,
        load_swarm,
        save_swarm,
        validate_and_process_config,
        reviewed_project_scope=None,
        actor=None,
    ) -> tuple[FleetCandidateRecord, list[str]]:
        with self._reconciled():
            store = self._station_store
            with store.transaction() if store is not None else nullcontext():
                previous = self._require_candidate_locked(candidate_id)
                if store is None:
                    fleet = list(load_config())
                else:
                    receipt_id = "replace:" + previous["candidate_id"]
                    receipt = store.read_receipt(receipt_id)
                    if receipt is not None:
                        if receipt["request"] != request.model_dump(mode="json"):
                            raise FleetCandidateConflictError("A different replacement was already saved for this candidate")
                        return FleetCandidateRecord.model_validate(receipt["event"]["payload"]), receipt["warnings"]
                    fleet = store.read("fleet")
                    load_swarm = partial(store.read, "swarm")
                self._require_current_candidate(previous)
                fleet, swarm, candidate, warnings = self._plan_replacement_locked(
                    dict(previous), request, fleet, load_swarm, validate_and_process_config,
                )
                payload = candidate.model_dump(mode="json")
                if store is None:
                    save_config(fleet)
                    save_swarm(swarm)
                    self._store_candidate_locked(candidate)
                    self._persist_state_locked()
                    self._append_event_locked("candidate.replaced", candidate.candidate_id, payload, actor=actor)
                else:
                    store.write("fleet", fleet)
                    store.write("swarm", swarm)
                    scope = (reviewed_project_scope(FleetCandidateRecord.model_validate(previous))
                             if reviewed_project_scope is not None else None)
                    self._stage_decision_locked(receipt_id, "candidate.replaced", previous, candidate, request, warnings,
                                                event_details={"actor": actor, **({"project_scope": scope} if scope is not None else {})})
            if store is not None:
                from formation_watch import notify_formation_saved
                notify_formation_saved()
                self._deliver_receipts_locked()
            return candidate, warnings

    def _plan_replacement_locked(self, record, request, config_entries, load_swarm, validate_and_process_config):
        candidate_hw_id = _normalize_hw_id_int(record.get("hw_id"))
        target_hw_id = int(request.target_hw_id)

        if candidate_hw_id == target_hw_id:
            raise FleetCandidateValidationError("Replacement candidate already uses the target hw_id")

        target_index = next(
            (idx for idx, entry in enumerate(config_entries) if _normalize_string(entry.get("hw_id")) == str(target_hw_id)),
            None,
        )
        if target_index is None:
            raise FleetCandidateNotFoundError(f"Fleet member hw_id {target_hw_id} not found")
        if any(
            idx != target_index and _normalize_string(entry.get("hw_id")) == str(candidate_hw_id)
            for idx, entry in enumerate(config_entries)
        ):
            raise FleetCandidateConflictError(f"Candidate hw_id {candidate_hw_id} already exists in fleet config")

        target_entry = dict(config_entries[target_index])
        updated_entry = dict(target_entry)
        updated_entry["hw_id"] = candidate_hw_id
        updated_entry["ip"] = self._resolve_candidate_address_locked(
            record, request.ip, request.endpoint_review, config_entries,
            existing_hw_id=target_hw_id, fallback=target_entry.get("ip"),
        )
        if not updated_entry["ip"]:
            raise FleetCandidateValidationError("Replacement candidate requires a control-plane IP")
        if request.mavlink_port is not None:
            updated_entry["mavlink_port"] = int(request.mavlink_port)
        if request.serial_port is not None:
            updated_entry["serial_port"] = request.serial_port
        if request.baudrate is not None:
            updated_entry["baudrate"] = int(request.baudrate)
        if request.notes is not None:
            updated_entry["notes"] = request.notes

        proposed_config = list(config_entries)
        proposed_config[target_index] = updated_entry
        report = validate_and_process_config(proposed_config)
        summary = report.get("summary", {})
        if int(summary.get("duplicate_hw_ids_count", 0) or 0) > 0:
            raise FleetCandidateConflictError("Replacement would create duplicate hw_id entries")
        if int(summary.get("duplicates_count", 0) or 0) > 0:
            raise FleetCandidateConflictError("Replacement would create duplicate pos_id assignments")

        old_hw_id_str = str(target_hw_id)
        new_hw_id_str = str(candidate_hw_id)
        swarm_entries = list(load_swarm())
        if any(_normalize_string(entry.get("hw_id")) == new_hw_id_str for entry in swarm_entries):
            raise FleetCandidateConflictError(
                f"Candidate hw_id {candidate_hw_id} already exists in swarm assignments"
            )
        updated_swarm: list[dict[str, Any]] = []
        for assignment in swarm_entries:
            updated_assignment = dict(assignment)
            if _normalize_string(updated_assignment.get("hw_id")) == old_hw_id_str:
                updated_assignment["hw_id"] = candidate_hw_id
            if _normalize_string(updated_assignment.get("follow")) == old_hw_id_str:
                updated_assignment["follow"] = candidate_hw_id
            updated_swarm.append(updated_assignment)

        record["registration_state"] = FleetCandidateState.ACCEPTED.value
        record["resolution"] = "replaced_existing"
        record["replacement_target_hw_id"] = old_hw_id_str
        record["replacement_target_pos_id"] = _normalize_string(target_entry.get("pos_id"))
        record["primary_control_ip"] = _normalize_ip(updated_entry.get("ip")) or record.get("primary_control_ip")
        record["conflict_reasons"] = []
        if request.notes:
            record["notes"] = request.notes

        refreshed = self._refresh_candidate_state_locked(record, fleet_index=self._configured_maps(report["updated_config"]), now_ms=_now_ms())

        warnings = []
        if not swarm_entries:
            warnings.append("No swarm assignments existed to rewrite for the replacement")
        missing_trajectories = summary.get("missing_trajectories_count", 0) or 0
        if missing_trajectories:
            warnings.append(f"{missing_trajectories} trajectory file warning(s) remain after replacement")

        return report["updated_config"], updated_swarm, refreshed, warnings

    def recover_candidate(
        self,
        candidate_id: str,
        request: FleetCandidateRecoverRequest,
        *,
        load_config,
        save_config,
        validate_and_process_config,
        actor=None,
    ) -> tuple[FleetCandidateRecord, list[str]]:
        candidate, warnings, _ = self.submit_decision(
            candidate_id, request, load_config=load_config, save_config=save_config,
            validate_and_process_config=validate_and_process_config, actor=actor,
        )
        return candidate, warnings

    def _plan_recover_locked(self, record, request, config_entries, validate_and_process_config):
        candidate_hw_id = _normalize_hw_id_int(record.get("hw_id"))

        target_index = next(
            (idx for idx, entry in enumerate(config_entries) if _normalize_string(entry.get("hw_id")) == str(candidate_hw_id)),
            None,
        )
        if target_index is None:
            raise FleetCandidateNotFoundError(
                f"Fleet member hw_id {candidate_hw_id} not found for recovery"
            )

        target_entry = dict(config_entries[target_index])
        updated_entry = dict(target_entry)
        resolved_ip = self._resolve_candidate_address_locked(
            record, request.ip, request.endpoint_review, config_entries, existing_hw_id=candidate_hw_id,
        )
        if resolved_ip:
            updated_entry["ip"] = resolved_ip
        if request.mavlink_port is not None:
            updated_entry["mavlink_port"] = int(request.mavlink_port)
        if request.serial_port is not None:
            updated_entry["serial_port"] = request.serial_port
        if request.baudrate is not None:
            updated_entry["baudrate"] = int(request.baudrate)
        if request.notes is not None:
            updated_entry["notes"] = request.notes

        proposed_config = list(config_entries)
        proposed_config[target_index] = updated_entry
        report = validate_and_process_config(proposed_config)
        summary = report.get("summary", {})
        if int(summary.get("duplicate_hw_ids_count", 0) or 0) > 0:
            raise FleetCandidateConflictError("Recovery would create duplicate hw_id entries")
        if int(summary.get("duplicates_count", 0) or 0) > 0:
            raise FleetCandidateConflictError("Recovery would create duplicate pos_id assignments")

        record["registration_state"] = FleetCandidateState.ACCEPTED.value
        record["resolution"] = "recovered_existing"
        record["replacement_target_hw_id"] = str(candidate_hw_id)
        record["replacement_target_pos_id"] = _normalize_string(target_entry.get("pos_id"))
        record["primary_control_ip"] = _normalize_ip(updated_entry.get("ip")) or record.get("primary_control_ip")
        record["conflict_reasons"] = []
        if request.notes:
            record["notes"] = request.notes

        refreshed = self._refresh_candidate_state_locked(
            record, fleet_index=self._configured_maps(report["updated_config"]), now_ms=_now_ms(),
        )
        warnings = []
        missing_trajectories = summary.get("missing_trajectories_count", 0) or 0
        role_swaps = summary.get("role_swaps_count", 0) or 0
        if missing_trajectories:
            warnings.append(f"{missing_trajectories} trajectory file warning(s) remain after recovery")
        if role_swaps:
            warnings.append(f"{role_swaps} role-swap warning(s) remain after recovery")
        return refreshed, warnings, report["updated_config"]

    def update_candidate_state(
        self,
        candidate_id: str,
        *,
        new_state: FleetCandidateState,
        load_config,
        reason: Optional[str] = None,
        actor=None,
    ) -> FleetCandidateRecord:
        with self._reconciled():
            record = self._require_candidate_locked(candidate_id)
            self._require_current_candidate(record)
            record["registration_state"] = new_state.value
            record["conflict_reasons"] = []
            if reason:
                record["notes"] = reason
            refreshed = self._refresh_candidate_state_locked(record, fleet_index=self._configured_maps(load_config()), now_ms=_now_ms())
            self._store_candidate_locked(refreshed)
            self._persist_state_locked()
            self._append_event_locked(
                f"candidate.{new_state.value}",
                refreshed.candidate_id,
                {"notes": refreshed.notes, "registration_state": refreshed.registration_state.value}, actor=actor,
            )
            return refreshed
