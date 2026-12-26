"""Return the leader to launch while followers track, then land the selected group.

The operation journal records progress and command keys. Only the existing
command tracker submits aircraft work, authenticates reports and owns retries.
"""

from __future__ import annotations

import asyncio
import copy
import json
import math
import time
import uuid
from pathlib import Path

from command_submission import submit_tracked_command
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from schemas import SubmitCommandRequest
from sequential_return_service import command_failure_reason
from swarm_return_plan import (
    ObservationGap,
    build_plan,
    check_station_airborne,
    fleet_snapshot,
    follower_override,
    leader_motion,
    observation_gaps,
    observed_follower_owner,
    position,
    require_observations,
)
from telemetry_observation_order import observation_age_ms
from swarm_return_scope import observed_control_commands, unresolved_swarm_targets

from mds_logging import get_logger
from src.command_contract import normalize_explicit_target_hw_ids
from src.enums import Mission
from src.smart_swarm_contract import topology_revision
from src.swarm_return_guard import mode_name, speed

logger = get_logger("swarm_return")
ACTIVE = {"returning", "approaching", "landing", "fallback"}
POLL_SEC = 0.25


class SwarmReturnPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_drone_ids: list[str] = Field(min_length=2, max_length=4)


class SwarmReturnRequest(SwarmReturnPreview):
    plan_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: str = Field(min_length=1, max_length=200)


def now_ms():
    return int(time.time() * 1000)


async def wait_for_observation(gap, deadline):
    """Delayed packets cannot extend this wait or an enclosing watchdog."""
    deadline = min(deadline, gap.deadline)
    remaining = deadline - time.monotonic()
    if remaining > 0:
        await asyncio.sleep(min(POLL_SEC, remaining))
    if time.monotonic() >= deadline:
        raise ValueError(str(gap))
    return deadline


def public_plan(plan):
    return {key: plan[key] for key in (
        "target_drone_ids", "leader_hw_id", "cluster_id", "revision", "destination",
        "leader_destination", "phases", "plan_id", "speed_m_s", "radius_m",
        "clearance_m", "max_duration_sec", "omitted_follower_ids", "advisories",
    )}


class SwarmReturnService:
    def __init__(self, deps):
        self.deps = deps
        self.params = deps.Params
        self.path = Path(deps.Params.GCS_COMMAND_STATE_DIR) / "swarm-return.json"
        self.jobs = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.task = None
        self.reviews = {}
        self.lock = asyncio.Lock()
        for job in self.jobs.values():
            if job["state"] in ACTIVE:
                self._stop(job, "interrupted", "Station restarted. Verify issued commands.")

    def _update(self, job, **fields):
        job.update(fields, updated_at_ms=now_ms())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.jobs, allow_nan=False))
        temp.replace(self.path)

    def latest(self):
        return copy.deepcopy(next(reversed(self.jobs.values()), None))

    def lookup(self, key):
        for job in self.jobs.values():
            if job["idempotency_key"] == key:
                return copy.deepcopy(job)
        raise HTTPException(404, "Swarm Return request not found")

    def get(self, return_id):
        if return_id not in self.jobs:
            raise HTTPException(404, "Swarm Return not found")
        return copy.deepcopy(self.jobs[return_id])

    async def observe(self, job):
        """Resolve lost receipts by tracker key. Never redispatch on lookup."""
        if job is not None and job["commands"]:
            tracker = self.deps.get_command_tracker()
            # A partial Land can still report after other members received RTL.
            for step in job["commands"]:
                if not step["command_id"]:
                    status, _ = await tracker.get_recovery_progress(
                        None, idempotency_key=step["idempotency_key"]
                    )
                    if not status:
                        continue
                    step["command_id"] = status["command_id"]
                if step["mission_type"] == Mission.LAND.value:
                    await self._landing_reports(job, step)
                elif step["mission_type"] == Mission.RETURN_RTL.value:
                    await self._observe_fallback(job, step)
        if job and job["state"] in {"stopped", "cancelled", "interrupted"}:
            rows = fleet_snapshot(self.deps)
            for hw, status in job["aircraft_states"].items():
                row = rows.get(hw, {})
                if (
                    status == "landed"
                    or status.startswith("rtl_")
                    or not 0
                    <= observation_age_ms(row, "heartbeat_timestamp_ms")
                    <= self.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000
                ):
                    continue
                mode = mode_name(row)
                if mode == "HOLD" and row.get("is_armed") is True:
                    job["aircraft_states"][hw] = "holding"
                elif mode in {"RETURN", "POSITION", "MANUAL", "MISSION", "DESCEND"}:
                    job["aircraft_states"][hw] = "takeover"
                elif mode == "LAND" and row.get("is_armed") is True:
                    job["aircraft_states"][hw] = "landing"
        return job

    async def _plan(self, ids, *, review_id=None):
        try:
            normalize_explicit_target_hw_ids(ids)
            if any(not hw.isdecimal() or str(int(hw)) != hw or int(hw) < 1 for hw in ids):
                raise ValueError("Choose valid aircraft in To")
            deadline = math.inf
            while True:
                reviewed = self.reviews.get(review_id)
                if review_id is not None and reviewed is None:
                    raise ValueError("Return review expired. Review the current aircraft again.")
                try:
                    return await build_plan(
                        self.deps, ids, reviewed=reviewed[1] if reviewed else None
                    )
                except ObservationGap as gap:
                    deadline = await wait_for_observation(gap, deadline)
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            fields = (
                "telemetry_available", "is_armed", "landed_state", "system_status",
                "flight_mode", "smart_swarm_active", "follow_mode", "last_control_command_id",
                "global_position_valid", "global_position_timestamp_ms", "heartbeat_timestamp_ms",
                "attitude_timestamp_ms", "landed_state_timestamp_ms",
            )
            try:
                rows = fleet_snapshot(self.deps)
                evidence = {hw: {key: rows.get(hw, {}).get(key) for key in fields} for hw in ids}
            except (AttributeError, KeyError, TypeError, ValueError):
                # Malformed evidence must not hide the original admission failure.
                evidence = None
            logger.warning("Swarm Return plan rejected: %s", exc, extra={"mds_extra": {
                "event": "plan_rejected", "stage": "start" if review_id is not None else "preview",
                "target_drone_ids": ids, "reason": str(exc), "exception_type": type(exc).__name__,
                "observed_at_ms": now_ms(), "aircraft": evidence,
                "session_evidence": getattr(exc, 'evidence', None),
            }})
            raise HTTPException(409, str(exc)) from exc

    async def preview(self, ids):
        plan = await self._plan(ids)
        review = public_plan(plan)
        key = review["plan_id"] = uuid.uuid4().hex + uuid.uuid4().hex
        now = time.monotonic()
        self.reviews = {k: v for k, v in self.reviews.items() if v[0] > now}
        if len(self.reviews) >= 100:
            self.reviews.pop(next(iter(self.reviews)))
        self.reviews[key] = (now + self.params.PRECISION_MOVE_MAX_TIMEOUT_SEC, plan)
        return review

    def _prior_job(self, request):
        for job in self.jobs.values():
            if job["idempotency_key"] == request.idempotency_key:
                if job["plan_id"] != request.plan_id or job["target_drone_ids"] != request.target_drone_ids:
                    raise HTTPException(409, "Return request already belongs to a different plan")
                return copy.deepcopy(job)
        if any(job["state"] in ACTIVE for job in self.jobs.values()):
            raise HTTPException(409, "Swarm Return is already running")
        expires, reviewed = self.reviews.get(request.plan_id, (0, None))
        if expires <= time.monotonic():
            raise HTTPException(409, "Return review expired. Review the current aircraft again.")
        if reviewed["target_drone_ids"] != request.target_drone_ids:
            raise HTTPException(409, "Return selection changed. Review the current aircraft again.")
        return None

    async def start(self, request):
        prior = self._prior_job(request)
        if prior:
            return prior
        # A concurrent pilot command must be able to invalidate this review
        # while telemetry is unavailable. Recheck idempotency under the lock.
        _, reviewed = self.reviews[request.plan_id]
        plan = await self._plan(request.target_drone_ids, review_id=request.plan_id)
        if reviewed["plan_id"] != plan["plan_id"]:
            raise HTTPException(409, "Aircraft or approach changed. Review Swarm Return again.")
        async with self.lock:
            prior = self._prior_job(request)
            if prior:
                return prior
            plan["plan_id"] = request.plan_id
            self.reviews.pop(request.plan_id)
            job = dict(
                **public_plan(plan),
                return_id=str(uuid.uuid4()),
                idempotency_key=request.idempotency_key,
                state="returning",
                message="Returning the leader to launch",
                active_hw_id=plan["leader_hw_id"],
                aircraft_states={hw: "returning" if hw == plan["leader_hw_id"] else "following"
                                 for hw in request.target_drone_ids},
                commands=[],
                fallback_results={},
                landed_hw_ids=[],
                created_at_ms=now_ms(),
            )
            self.jobs[job["return_id"]] = job
            self._update(job)
            self.task = asyncio.create_task(self._run(job, plan), name="swarm-return-" + job["return_id"])
            return copy.deepcopy(job)

    def owns_current_task(self):
        return asyncio.current_task() is self.task

    def _stop(self, job, state, message):
        for hw, status in job["aircraft_states"].items():
            if status not in {"landed", "takeover", "landing"} and not status.startswith("rtl_"):
                job["aircraft_states"][hw] = "unconfirmed"
        self._update(job, state=state, message=message)
        logger.warning("Swarm Return %s %s: %s", job["return_id"], state, message)

    async def cancel(self, return_id):
        async with self.lock:
            self.get(return_id)
            job = self.jobs[return_id]
            if job["state"] in ACTIVE:
                self._stop(job, "cancelled", "Remaining steps cancelled. Issued commands continue.")
                self.task.cancel()
            return copy.deepcopy(job)

    async def supersede(self, targets):
        async with self.lock:
            for key, (_, reviewed) in list(self.reviews.items()):
                if set(targets).intersection(reviewed["target_drone_ids"]):
                    del self.reviews[key]
            for job in self.jobs.values():
                if job["state"] in ACTIVE and set(targets).intersection(job["target_drone_ids"]):
                    self._stop(job, "cancelled", "New command received. Check aircraft control.")
                    self.task.cancel()

    async def close(self):
        for job in self.jobs.values():
            if job["state"] in ACTIVE:
                self._stop(job, "interrupted", "Station stopped. Verify issued commands.")
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def _read(self, job, plan, *, command=None, rows=None):
        """Only the leader navigates. A gap on a follower never delays the leader."""
        hw = plan["leader_hw_id"]
        rows = fleet_snapshot(self.deps) if rows is None else rows
        for follower in plan["target_drone_ids"]:
            if follower == hw:
                continue
            follower_row = rows.get(follower, {})
            if follower_override(follower_row, follower, plan, self.params):
                job["aircraft_states"][follower] = "takeover"
                raise ValueError(f"H{follower} · flight control changed")
            if follower not in plan["sessions"]:
                owner = observed_follower_owner(follower_row, plan["follows"][follower], self.params)
                if owner:
                    plan["sessions"][follower] = owner
        row = rows.get(hw, {})
        require_observations(observation_gaps(rows, self.params, required=[hw]))
        launch = check_station_airborne(row, hw, plan["flight_ids"][hw], self.params)
        if launch != plan["launch"]:
            raise ValueError(f"H{hw} · launch record changed")
        owners, modes = {plan["owner"]}, {plan["mode"]}
        if command:
            owners.add(command["command_id"])
            modes.update({"OFFBOARD", "HOLD"})
        if (row.get("last_control_command_id") not in owners or mode_name(row) not in modes
                or row.get("smart_swarm_active") is not True or str(row.get("follow_mode")) != "0"):
            job["aircraft_states"][hw] = "takeover"
            raise ValueError(f"H{hw} · flight control changed")
        return row

    async def _settle(self, job, plan, *, arrival):
        """Use advancing leader observations; do not infer motion from polling time."""
        start = None
        deadline = time.monotonic() + self.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC
        gap_deadline = math.inf
        while time.monotonic() < deadline:
            try:
                row = self._read(job, plan)
            except ObservationGap as gap:
                start = None
                gap_deadline = await wait_for_observation(gap, min(deadline, gap_deadline))
                continue
            gap_deadline = math.inf
            if not arrival:
                return row
            if (speed(row) <= self.params.PRECISION_MOVE_SETTLE_SPEED_MPS
                    and math.hypot(*position(row, plan["origin"])) <= plan["radius_m"]):
                if start is None:
                    start = row["global_position_timestamp_ms"]
                elif (row["global_position_timestamp_ms"] - start
                      >= self.params.PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC * 1000):
                    return row
            else:
                start = None
            await asyncio.sleep(POLL_SEC)
        raise ValueError("Leader arrival unconfirmed" if arrival else "Leader position unconfirmed")

    async def _landing_reports(self, job, command):
        ids = command["target_drone_ids"]
        results = await self.deps.get_command_tracker().get_return_results(
            [{"hw_id": hw, "command_id": command["command_id"]} for hw in ids]
        )
        rows = fleet_snapshot(self.deps)
        for hw in ids:
            row = rows.get(hw, {})
            if results.get(hw) == "landed":
                job["aircraft_states"][hw] = "landed"
            elif (
                mode_name(row) == "LAND"
                and row.get("last_control_command_id") == command["command_id"]
                and row.get("is_armed") is True
                and 0
                <= observation_age_ms(row, "heartbeat_timestamp_ms")
                <= self.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000
            ):
                job["aircraft_states"][hw] = "landing"
        job["landed_hw_ids"] = [
            hw
            for hw in job["target_drone_ids"]
            if hw in job["landed_hw_ids"] or job["aircraft_states"][hw] == "landed"
        ]

    async def _wait(self, job, plan, command):
        tracker = self.deps.get_command_tracker()
        mission, ids = command["mission_type"], command["target_drone_ids"]
        deadline = time.monotonic() + self.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC
        timeout = None
        gap_deadline = math.inf
        while time.monotonic() < deadline:
            status, _ = await tracker.get_recovery_progress(command["command_id"])
            if not status:
                raise ValueError("Command receipt unavailable")
            if status.get("timeout_at") != timeout:
                timeout = status["timeout_at"]
                deadline = time.monotonic() + (timeout - now_ms()) / 1000
            done = status.get("status") == "completed"
            if mission == Mission.LAND.value:
                before = job["landed_hw_ids"]
                await self._landing_reports(job, command)
                if job["landed_hw_ids"] != before:
                    self._update(job)
            if (not done and status.get("phase") == "terminal") or any(
                status.get("acks", {}).get(k) for k in ("offline", "rejected", "errors")
            ):
                raise ValueError(command_failure_reason(status))
            if done and (
                not timeout
                or not status.get("completed_at")
                or status["completed_at"] > timeout
                or not all(status["executions"]["details"].get(hw, {}).get("success") is True for hw in ids)
            ):
                raise ValueError("Native command completion unconfirmed")
            if mission == Mission.LAND.value:
                if done:
                    if len(job["landed_hw_ids"]) != len(ids):
                        raise ValueError("Ground and disarm evidence incomplete")
                    return
            else:
                try:
                    row = self._read(job, plan, command=command)
                except ObservationGap as gap:
                    gap_deadline = await wait_for_observation(gap, min(deadline, gap_deadline))
                    continue
                gap_deadline = math.inf
                if (done and row.get("last_control_command_id") == command["command_id"]
                        and mode_name(row) == "HOLD"
                        and observation_age_ms(row, "heartbeat_timestamp_ms", since_ms=status["submitted_at"])
                        <= self.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000):
                    plan["owner"] = command["command_id"]
                    plan["mode"] = "HOLD"
                    return
            await asyncio.sleep(POLL_SEC)
        raise ValueError("Command confirmation timed out")

    @staticmethod
    def _remaining(plan):
        return plan["deadline"] - asyncio.get_running_loop().time()

    async def _confirmed_follower_holds(self, plan, rows):
        """A mode alone cannot distinguish the controller's Hold from a pilot override."""
        candidates = {hw for hw in plan["target_drone_ids"]
                      if hw != plan["leader_hw_id"] and mode_name(rows.get(hw, {})) == "HOLD"}
        if not candidates:
            return set()
        commands = await self.deps.get_command_tracker().get_control_relevant_commands(
            native_owner_ids={plan["sessions"][hw] for hw in candidates})
        held = set()
        max_age_ms = self.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000
        for command in commands:
            if command["mission_type"] != Mission.SMART_SWARM.value:
                continue
            snapshot = (command.get("params") or {}).get("smart_swarm") or {}
            reports = (command.get("swarm_runtime") or {}).get("nodes") or {}
            for hw in candidates.intersection(unresolved_swarm_targets(command)):
                row, report = rows[hw], reports.get(hw) or {}
                if (row.get("last_control_command_id") == command["command_id"] == plan["sessions"][hw]
                        and row.get("smart_swarm_active") is True and row.get("is_armed") is True
                        and row.get("telemetry_available") is not False
                        and 0 <= observation_age_ms(row, "heartbeat_timestamp_ms") <= max_age_ms
                        and report.get("phase") == "holding" and report.get("role") == "follower"
                        and str(row.get("follow_mode")) == str(report.get("follow")) == plan["follows"][hw]
                        and report.get("revision") == plan["revision"]
                        and (report.get("applied_revision") or snapshot.get("revision")) == plan["revision"]
                        and 0 <= now_ms() - (report.get("received_at_ms") or 0) <= max_age_ms):
                    held.add(hw)
        return held

    async def _issue(self, job, plan, *, move=None):
        remaining = self._remaining(plan)
        if remaining <= 0:
            raise TimeoutError("Return time budget exhausted")
        if topology_revision(self.deps.load_swarm() or []) != plan["revision"]:
            raise ValueError("Formation revision changed")
        leader = plan["leader_hw_id"]
        rows = fleet_snapshot(self.deps)
        row = self._read(job, plan, rows=rows)
        holds = set() if move else await self._confirmed_follower_holds(plan, rows)
        mission = Mission.PRECISION_MOVE if move else Mission.LAND
        ids = [leader] if move else plan["target_drone_ids"]
        expires = now_ms() + int(min(remaining, self.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC) * 1000)
        guards = {}
        for hw in ids:
            guard = dict(
                formation_phase="leader_home" if move else "land",
                flight_id=plan["flight_ids"].get(hw),
                expected_mode=plan["mode"] if hw == leader else ("HOLD" if hw in holds else "OFFBOARD"),
                expected_control_command_id=plan["owner"] if hw == leader else plan["sessions"][hw],
                expires_at_ms=expires,
            )
            if move:
                guard.update(latitude=row["position_lat"], longitude=row["position_long"], radius_m=plan["radius_m"])
            guards[hw] = guard
        key = f"swarm-return:{job['return_id']}:{len(job['commands'])}"
        command = dict(command_id=None, mission_type=mission.value, target_drone_ids=ids, idempotency_key=key)
        job["commands"].append(command)
        self._update(job)
        receipt = await submit_tracked_command(
            self.deps,
            SubmitCommandRequest(
                mission_type=mission.value,
                target_drone_ids=ids,
                idempotency_key=key,
                operator_label="Swarm Return",
                swarm_return_guards=guards,
                precision_move=move,
            ),
        )
        command["command_id"] = receipt.command_id
        self._update(job)
        await self._wait(job, plan, command)

    async def _execute(self, job, plan):
        row = await self._settle(job, plan, arrival=False)
        move = leader_motion(plan, row, self.params, self._remaining(plan))
        if move:
            await self._issue(job, plan, move=move)
        await self._settle(job, plan, arrival=True)
        # A missing follower position is harmless here. A missing command owner
        # cannot authorize an automated Land. Wait only for that identity.
        deadline = time.monotonic() + self.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC
        missing = set(plan["target_drone_ids"]) - plan["sessions"].keys()
        if missing:
            self._update(job, message="Checking follower control before landing")
            while missing:
                if time.monotonic() >= deadline:
                    labels = ", ".join("H" + hw for hw in sorted(missing))
                    raise ValueError(f"{labels} · landing control unconfirmed")
                await asyncio.sleep(POLL_SEC)
                self._read(job, plan)
                missing -= plan["sessions"].keys()
            await self._settle(job, plan, arrival=True)
        self._update(job, state="landing", active_hw_id=None, message="Landing in formation")
        await self._issue(job, plan)
        self._update(job, state="completed", message="All aircraft landed and disarmed")

    async def _run(self, job, plan):
        try:
            async with asyncio.timeout(plan["max_duration_sec"]) as operation:
                plan["deadline"] = operation.when()
                await self._execute(job, plan)
        except Exception as exc:
            logger.exception("Swarm Return step unconfirmed")
            reason = str(getattr(exc, "detail", exc)) or "Return time budget exhausted"
            try:
                async with asyncio.timeout(self.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC):
                    await self._fallback(job, plan, reason)
            except Exception:
                logger.exception("Swarm Return fallback unconfirmed")
            for hw, result in job["fallback_results"].items():
                if result == "requested":
                    job["fallback_results"][hw] = "unconfirmed"
                    job["aircraft_states"][hw] = "rtl_unconfirmed"
            self._stop(job, "stopped", reason)

    async def _fallback_guards(self, job, plan):
        """Same current custody proof before the first step and during execution."""
        tracker = self.deps.get_command_tracker()
        history = {}
        for step in job["commands"]:
            status, _ = await tracker.get_recovery_progress(
                step["command_id"], idempotency_key=step["idempotency_key"]
            )
            if status:
                history[status["command_id"]] = (step, status)
        rows = fleet_snapshot(self.deps)
        commands = await tracker.get_control_relevant_commands(
            native_owner_ids={row.get("last_control_command_id") for row in rows.values()})
        commands = observed_control_commands(commands, rows, self.params)
        guards = {}
        for hw in plan["target_drone_ids"]:
            job["fallback_results"][hw] = "skipped"
            if job["aircraft_states"][hw] in {"takeover", "landed"}:
                continue
            row = rows.get(hw, {})
            try:
                check_station_airborne(row, hw, plan["flight_ids"].get(hw), self.params)
            except (TypeError, ValueError):
                continue
            owner, mode = row.get("last_control_command_id"), mode_name(row)
            if mode not in {"HOLD", "OFFBOARD"}:
                continue
            if owner and owner == plan["sessions"].get(hw):
                if any(command["command_id"] == owner and
                       ((command.get("swarm_runtime") or {}).get("nodes") or {}).get(hw, {}).get("phase")
                       in {"takeover", "stopped", "failed", "review_required"} for command in commands):
                    continue
                if row.get("smart_swarm_active") is not True or (
                    mode != "OFFBOARD" and hw != plan["leader_hw_id"]
                ):
                    continue
            elif owner in history:
                step, status = history[owner]
                if hw not in step["target_drone_ids"] or step["mission_type"] == Mission.LAND.value:
                    continue
                confirmed = status.get("executions", {}).get("details", {}).get(hw, {}).get("success") is True
                if mode == "HOLD" and not confirmed:
                    continue
                if mode == "OFFBOARD" and not (
                    step["mission_type"] == Mission.PRECISION_MOVE.value
                    and hw in status.get("execution_starts", {})
                    and status.get("phase") != "terminal"
                ):
                    continue
            else:
                continue
            guards[hw] = dict(
                flight_id=plan["flight_ids"].get(hw),
                expected_control_command_id=owner,
                expected_mode=mode,
                expires_at_ms=now_ms() + int(self.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC * 1000),
                latitude=row["position_lat"],
                longitude=row["position_long"],
                radius_m=plan["radius_m"],
                fallback=True,
            )
        return guards

    async def _fallback(self, job, plan, reason):
        """One conditional RTL attempt. No retries, retargeting or inferred ownership."""
        guards = await self._fallback_guards(job, plan)
        if not guards:
            return
        ids = list(guards)
        key = f"swarm-return:{job['return_id']}:fallback"
        command = dict(
            command_id=None, mission_type=Mission.RETURN_RTL.value, target_drone_ids=ids, idempotency_key=key
        )
        job["commands"].append(command)
        for hw in ids:
            job["fallback_results"][hw] = "requested"
            job["aircraft_states"][hw] = "rtl_requested"
        self._update(job, state="fallback", active_hw_id=None, message=reason)
        receipt = await submit_tracked_command(
            self.deps,
            SubmitCommandRequest(
                mission_type=Mission.RETURN_RTL.value,
                target_drone_ids=ids,
                idempotency_key=key,
                operator_label="Swarm Return · fallback RTL",
                swarm_return_guards=guards,
            ),
        )
        command["command_id"] = receipt.command_id
        self._update(job)
        while True:
            await self._observe_fallback(job, command)
            self._update(job)
            if "requested" not in job["fallback_results"].values():
                return
            await asyncio.sleep(POLL_SEC)

    async def _observe_fallback(self, job, command):
        tracker = self.deps.get_command_tracker()
        status, _ = await tracker.get_recovery_progress(command["command_id"])
        if not status:
            return
        rows = fleet_snapshot(self.deps)
        entries = [dict(hw_id=hw, command_id=command["command_id"]) for hw in command["target_drone_ids"]]
        results = await tracker.get_return_results(entries)
        for hw in command["target_drone_ids"]:
            row = rows.get(hw, {})
            ack = status.get("acks", {}).get("details", {}).get(hw, {})
            if results.get(hw) == "landed":
                outcome = "landed"
                if hw not in job["landed_hw_ids"]:
                    job["landed_hw_ids"].append(hw)
            elif ack.get("category") == "rejected":
                outcome = "rejected"
            elif (
                status.get("submitted_at")
                and row.get("last_control_command_id") == command["command_id"]
                and mode_name(row) == "RETURN"
                and row.get("is_armed") is True
                and observation_age_ms(row, "heartbeat_timestamp_ms", since_ms=status["submitted_at"])
                <= self.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000
            ):
                outcome = "confirmed"
            elif status.get("phase") == "terminal" or ack.get("category") in {"offline", "error"}:
                outcome = "unconfirmed"
            else:
                continue
            job["fallback_results"][hw] = outcome
            job["aircraft_states"][hw] = "landed" if hw in job["landed_hw_ids"] else "rtl_" + outcome
