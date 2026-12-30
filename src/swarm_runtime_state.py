import json
import math
import os
import struct
import time
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from typing import Any, Dict, Optional

from mds_logging import get_logger


logger = get_logger("swarm_runtime_state")

_ENV_PATH = "MDS_SWARM_RUNTIME_ASSIGNMENT_PATH"
_DEFAULT_FILENAME = "smart_swarm_assignment.json"
_OFFSET_FIELDS = ("offset_x", "offset_y", "offset_z")


class InvalidSwarmOffset(ValueError):
    """One follower offset is unusable and must not replace a valid assignment."""

    def __init__(self, field: str, raw: Any):
        self.field = field
        self.raw = raw
        super().__init__(f"Invalid Smart Swarm offset {field}={raw!r}")


def _finite_swarm_offsets(source: Dict[str, Any]) -> Dict[str, float]:
    """Preserve the legacy zero default for omitted or empty components."""
    offsets = {}
    for field in _OFFSET_FIELDS:
        raw = source.get(field)
        if raw is None or raw == "":
            offsets[field] = 0.0
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError) as exc:
            raise InvalidSwarmOffset(field, raw) from exc
        if isinstance(raw, bool) or not math.isfinite(value):
            raise InvalidSwarmOffset(field, raw)
        offsets[field] = value
    return offsets


def get_runtime_assignment_path() -> Path:
    override = os.getenv(_ENV_PATH)
    if override:
        return Path(override)

    project_root = Path(__file__).resolve().parent.parent
    return project_root / "logs" / "runtime" / _DEFAULT_FILENAME


def build_runtime_swarm_assignment(
    hw_id: Any,
    assignment: Optional[Dict[str, Any]],
    *,
    force_follow: Optional[Any] = None,
    session_id: Optional[str] = None,
    active: Optional[bool] = None,
) -> Dict[str, Any]:
    """Canonicalize a live Smart Swarm assignment for cross-process consumers."""

    source = assignment or {}
    follow_value = force_follow if force_follow is not None else source.get("follow", 0)

    payload = {
        "hw_id": int(hw_id),
        "follow": int(follow_value or 0),
        **_finite_swarm_offsets(source),
        "frame": str(source.get("frame", "body") or "body").lower(),
    }
    if session_id or active is not None:
        payload.update({"schema_version": 2, "session_id": str(session_id or source.get("session_id") or "").strip() or None,
                       "active": bool(active)})
    return payload


def write_runtime_swarm_assignment(assignment: Optional[Dict[str, Any]]) -> None:
    """Persist the latest live Smart Swarm assignment for local cross-process readers."""
    path = get_runtime_assignment_path()
    path.parent.mkdir(parents=True, exist_ok=True)

    payload = {"assignment": assignment or {}, "owner_pid": os.getpid(),
               "updated_monotonic": time.monotonic()}

    with NamedTemporaryFile("w", dir=path.parent, prefix=path.name, suffix=".tmp", delete=False) as handle:
        json.dump(payload, handle)
        handle.flush()
        os.fsync(handle.fileno())
        temp_path = Path(handle.name)

    temp_path.replace(path)


def clear_runtime_swarm_assignment(*, session_id: Optional[str] = None, phase: Optional[str] = None,
                                   detail: Optional[str] = None) -> bool:
    """Mark the runtime assignment inactive without deleting diagnostics.

    Readers can distinguish a saved topology from a live process after a
    restart or external pilot takeover.  A session guard prevents an older
    process from clearing a newer assignment during concurrent recovery.
    """
    current = read_runtime_swarm_assignment()
    if not current:
        return False
    if session_id and str(current.get("session_id") or "") != str(session_id):
        return False
    current = dict(current)
    current["active"] = False
    if phase is not None:
        current["phase"] = phase
    if detail is not None:
        current['detail'] = detail[:500]
    current["ended_at_ms"] = int(time.time() * 1000)
    write_runtime_swarm_assignment(current)
    return True


def read_runtime_swarm_assignment(*, active_only: bool = False) -> Optional[Dict[str, Any]]:
    """Read the latest persisted live Smart Swarm assignment, if present."""
    path = get_runtime_assignment_path()
    if not path.exists():
        return None

    try:
        payload = json.loads(path.read_text())
    except Exception as exc:
        logger.debug("Failed to read runtime swarm assignment from %s: %s", path, exc)
        return None

    assignment = payload.get("assignment") if isinstance(payload, dict) else None
    if not isinstance(assignment, dict) or not assignment:
        return None
    if active_only:
        if assignment.get("active") is not True:
            return None
        try:
            age = time.monotonic() - float(payload["updated_monotonic"])
            if not 0 <= age <= 10.0:
                return None
            os.kill(int(payload["owner_pid"]), 0)
        except (KeyError, TypeError, ValueError, OSError):
            return None
    return assignment

# One anonymous native command context per Smart Swarm child. Using pread/pwrite
# avoids sharing a seek position between coordinator and subprocess.
_REENTRY_DEADLINE = struct.Struct("!q")
_NO_SUPERSESSION = 2**63 - 1


def create_swarm_reentry_context():
    file = TemporaryFile(mode="w+b", buffering=0)
    try:
        if file.write(_REENTRY_DEADLINE.pack(_NO_SUPERSESSION)) != _REENTRY_DEADLINE.size:
            raise OSError("Short local re-entry context write")
    except BaseException:
        file.close()
        raise
    return file


def swarm_reentry_allowed(fd, *, now=None):
    try:
        (deadline,) = _REENTRY_DEADLINE.unpack(os.pread(fd, _REENTRY_DEADLINE.size, 0))
        return (time.time() if now is None else now) < deadline
    except (OSError, ValueError, struct.error):
        return False


def supersede_swarm_reentry(file, effective_at):
    # Once due, a later replacement cannot revive this old child's permission.
    if swarm_reentry_allowed(file.fileno()):
        deadline = _NO_SUPERSESSION if effective_at is None else max(0, min(_NO_SUPERSESSION, effective_at))
        data = _REENTRY_DEADLINE.pack(deadline)
        try:
            if os.pwrite(file.fileno(), data, 0) != len(data):
                raise OSError("Short local re-entry context write")
        except OSError:
            # Short/empty contexts are conservative at the reader. The new
            # command still follows its normal scheduling and custody transfer.
            os.ftruncate(file.fileno(), 0)


# The parent owns the deadline at offset 0. Only its Start child writes this
# second, fixed-size slot. One positional write publishes or revokes the proof.
_FOLLOWER_MODE = struct.Struct("!IQQd8s")


def publish_swarm_follower_mode(fd, *, hw_id, follow, mode, observed_at):
    """Publish the actual PX4 observation time, never the time of this write."""
    try:
        data = bytes(_FOLLOWER_MODE.size)
        if mode in ("HOLD", "OFFBOARD") and observed_at > 0:
            data = _FOLLOWER_MODE.pack(os.getpid(), int(hw_id), int(follow), observed_at, mode.encode("ascii"))
        if os.pwrite(fd, data, _REENTRY_DEADLINE.size) == len(data):
            return
    except (OSError, ValueError, TypeError, OverflowError, struct.error):
        pass
    # A short or invalid update must not leave the previous mode readable.
    try:
        os.ftruncate(fd, _REENTRY_DEADLINE.size)
    except (OSError, TypeError, ValueError, OverflowError):
        logger.warning("Follower ownership slot unavailable")


def owned_swarm_follower_mode(record, *, command_id, hw_id, follow):
    """Return only the current, still supervised Start child's settled mode."""
    from smart_swarm_src.control_authority import MODE_OBSERVATION_TIMEOUT_SEC
    from src.enums import Mission

    try:
        if (not command_id or record.command_id != command_id
                or record.mission_type != Mission.SMART_SWARM.value or record.superseded
                or record.control_release is not None or record.process.returncode is not None
                or record.swarm_reentry_context is None):
            return None
        fd = record.swarm_reentry_context.fileno()
        pid, hw, leader, observed_at, mode = _FOLLOWER_MODE.unpack(
            os.pread(fd, _FOLLOWER_MODE.size, _REENTRY_DEADLINE.size))
        if (pid == record.process.pid and hw > 0 and str(hw) == str(hw_id)
                and leader > 0 and leader != hw and str(leader) == str(follow)
                and observed_at > 0 and 0 <= time.monotonic() - observed_at <= MODE_OBSERVATION_TIMEOUT_SEC
                and swarm_reentry_allowed(fd)):
            return {b"HOLD": "HOLD", b"OFFBOARD": "OFFBOARD"}.get(mode.rstrip(b"\0"))
    except (AttributeError, OSError, TypeError, ValueError, OverflowError, struct.error):
        pass
    return None
