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
from typing import Literal

from command_submission import submit_tracked_command
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from schemas import SubmitCommandRequest
from sequential_return_service import command_failure_reason
from swarm_return_alignment import DriftWindow, clear_paths
from swarm_return_plan import (
    ObservationGap,
    ReturnProblem,
    SETTLE_SECONDS,
    SETTLE_WARNING_SECONDS,
    build_plan,
    check_station_airborne,
    fleet_snapshot,
    follower_override,
    leader_motion,
    observation_gaps,
    observed_follower_owner,
    position,
    require_observations,
    unguided_followers,
)
from telemetry_observation_order import observation_age_ms

from mds_logging import get_logger
from src.command_contract import normalize_explicit_target_hw_ids
from src.enums import Mission
from src.smart_swarm_contract import topology_revision
from src.swarm_return_guard import mode_name
from src.swarm_return_timing import landing_hint

logger = get_logger("swarm_return")
ACTIVE = {"rejoining", "returning", "approaching", "landing", "fallback"}
POLL_SEC = 0.25


class SwarmReturnTargets(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_drone_ids: list[str] = Field(min_length=2)


class SwarmReturnPreview(SwarmReturnTargets):
    layout: Literal["captured", "current"] | None = None
    landing_timing: Literal["independent", "best_effort"] = "independent"


class SwarmReturnRequest(SwarmReturnTargets):
    plan_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    idempotency_key: str = Field(min_length=1, max_length=200)


class ReturnConflict(HTTPException):
    """Preserve the text detail for installed dashboards, add typed recovery to the API."""

    def __init__(self, problem: ReturnProblem):
        super().__init__(409, str(problem))
        self.problem = problem


def now_ms():
    return int(time.time() * 1000)


async def wait_for_observation(gap, deadline):
    """Delayed packets cannot extend this wait or an enclosing watchdog."""
    deadline = min(deadline, gap.deadline)
    remaining = deadline - time.monotonic()
    if remaining > 0:
        await asyncio.sleep(min(POLL_SEC, remaining))
    if time.monotonic() >= deadline:
        raise gap
    return deadline


def public_plan(plan):
    return {key: plan[key] for key in (
        "target_drone_ids", "leader_hw_id", "cluster_id", "revision", "destination",
        "leader_destination", "phases", "plan_id", "speed_m_s", "radius_m",
        "clearance_m", "max_duration_sec", "recovery_sec", "omitted_follower_ids", "advisories",
        "layout", "captured_available", "slots", "flight_ids",
        "landing_timing", "land_lead_ms", "land_max_wait_ms",
    )}


class SwarmReturnService:
    def __init__(self, deps):
        self.deps = deps
        self.params = deps.Params
        self.path = Path(deps.Params.GCS_COMMAND_STATE_DIR) / "swarm-return.json"
        self.jobs = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.task = None
        self.reviews = {}
        self._active_plan = None
        self._land_now = asyncio.Event()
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
                    status in {"landed", "takeover"}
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
        if job and job["state"] in {"returning", "approaching", "rejoining"}:
            # A planned follower can be in protective Hold throughout the leader move.
            # Report current evidence without mutating the operation journal.
            states = job["aircraft_states"].copy()
            leader = job["leader_hw_id"]
            if job["state"] == "approaching":
                states[leader] = "approaching"
            if job["state"] == "rejoining":
                states[leader] = "approaching" if job.get("waiting_for_settle") else "holding"
            rows = fleet_snapshot(self.deps)
            for hw, status in states.items():
                if hw == leader or status != "following":
                    continue
                row = rows.get(hw, {})
                current = (row.get("telemetry_available") is not False and row.get("is_armed") is True
                           and 0 <= observation_age_ms(row, "heartbeat_timestamp_ms")
                           <= self.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000)
                if current and mode_name(row) == "HOLD":
                    states[hw] = "holding"
                elif (not current or mode_name(row) != "OFFBOARD" or row.get("smart_swarm_active") is not True
                      or hw in job.get("waiting_hw_ids", [])):
                    states[hw] = "unconfirmed"
            return {**job, "aircraft_states": states, "server_time_ms": now_ms()}
        return job

    async def _plan(self, ids, *, review_id=None, layout=None, landing_timing="independent"):
        try:
            normalize_explicit_target_hw_ids(ids)
            if any(not hw.isdecimal() or str(int(hw)) != hw or int(hw) < 1 for hw in ids):
                raise ReturnProblem("invalid_scope", "Choose valid aircraft in To")
            deadline = math.inf
            while True:
                reviewed = self.reviews.get(review_id)
                if review_id is not None and reviewed is None:
                    raise ReturnProblem("review_expired", "Return review expired. Review the current aircraft again.")
                try:
                    return await build_plan(
                        self.deps, ids, reviewed=reviewed[1] if reviewed else None, layout=layout,
                        landing_timing=landing_timing,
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
            problem = exc if isinstance(exc, ReturnProblem) else ReturnProblem(
                "evidence_unavailable", "Return data unavailable. Check aircraft status.")
            logger.warning("Swarm Return plan rejected: %s", exc, extra={"mds_extra": {
                "event": "plan_rejected", "stage": "start" if review_id is not None else "preview",
                "target_drone_ids": ids, "reason": str(problem), "reason_code": problem.code,
                "exception_type": type(exc).__name__,
                "observed_at_ms": now_ms(), "aircraft": evidence,
                "session_evidence": getattr(exc, 'evidence', None),
            }})
            raise ReturnConflict(problem) from exc

    async def preview(self, ids, *, layout=None, landing_timing="independent"):
        plan = await self._plan(ids, layout=layout, landing_timing=landing_timing)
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
                    raise ReturnConflict(ReturnProblem("request_conflict", "Return request already belongs to a different plan"))
                return copy.deepcopy(job)
        if any(job["state"] in ACTIVE for job in self.jobs.values()):
            raise ReturnConflict(ReturnProblem("return_active", "Swarm Return is already running"))
        expires, reviewed = self.reviews.get(request.plan_id, (0, None))
        if expires <= time.monotonic():
            raise ReturnConflict(ReturnProblem("review_expired", "Return review expired. Review the current aircraft again."))
        if reviewed["target_drone_ids"] != request.target_drone_ids:
            raise ReturnConflict(ReturnProblem("invalid_scope", "Return selection changed. Review the current aircraft again."))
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
            raise ReturnConflict(ReturnProblem("configuration_changed", "Aircraft or approach changed. Review Swarm Return again."))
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
                land_target_at_ms=None, landing_timing_results={},
                created_at_ms=now_ms(),
            )
            self._land_now.clear()
            plan["return_id"] = job["return_id"]
            plan["reviewed_sessions"] = reviewed["sessions"]
            self._active_plan = plan
            self.jobs[job["return_id"]] = job
            self._update(job)
            self.task = asyncio.create_task(self._run(job, plan), name="swarm-return-" + job["return_id"])
            return copy.deepcopy(job)

    async def land_now(self, return_id):
        """Wake the single Return task. Duplicate clicks never submit another Land."""
        async with self.lock:
            job = self.get(return_id)
            if job["state"] == "rejoining":
                self._land_now.set()
            elif job["state"] not in {"landing", "completed"}:
                raise HTTPException(409, "Return is no longer waiting for followers")
            return job

    def recovery_hint(self, report):
        """Only the same supervised follower may receive the reviewed terminal slot or Hold window."""
        plan = self._active_plan
        if not plan:
            return {}
        job = self.jobs[plan["return_id"]]
        hw = report.hw_id
        if (job["state"] not in {"returning", "approaching", "rejoining", "landing"}
                or report.role != "follower" or not report.runtime_id
                or plan["sessions"].get(hw) != report.command_id
                or plan["follows"].get(hw) != report.follow or plan["revision"] != report.revision):
            return {}
        if getattr(report, "applied_revision", None) not in (None, plan["revision"]):
            return {}
        # The authenticated tracker validates every runtime. Also pin it for the
        # whole Return, even if a report arrives after a process restart.
        children = plan.setdefault("recovery_children", {})
        if children.setdefault(hw, report.runtime_id) != report.runtime_id:
            return {}
        if job["state"] == "landing":
            # Never grant movement while the independent native commands are in transit.
            return {"return_landing_id": job["return_id"]}
        if self._land_now.is_set():
            return {}
        if report.phase != "holding":
            return self._alignment_hint(job, plan, report)
        remaining = max(0, plan.get("rejoin_until", 0) - time.monotonic())
        return {"return_id": job["return_id"], "return_rejoin_ms": int(remaining * 1000)}

    def _alignment_hint(self, job, plan, report):
        hw = report.hw_id
        if (job["state"] not in {"approaching", "rejoining"}
                or report.phase not in {"tracking", "acquiring", "settling"}
                or not plan["captured_available"] or getattr(report, "applied_revision", None) != plan["revision"]
                or plan["reviewed_sessions"].get(hw) != report.command_id
                or not plan["flight_ids"].get(hw)):
            return {}
        now = time.monotonic()
        remaining = min(plan["deadline"], plan.get("rejoin_until", math.inf)) - now
        rows = fleet_snapshot(self.deps)
        try:
            if remaining <= 0 or topology_revision(self.deps.load_swarm() or []) != plan["revision"]:
                return {}
            self._read(job, plan, rows=rows)
            if (observed_follower_owner(rows[hw], report.follow, self.params) != report.command_id
                    or not self._paths_clear(plan, rows)):
                return {}
        except (ValueError, KeyError, TypeError):
            return {}
        slot = next(slot for slot in plan["slots"] if slot["hw_id"] == hw)
        return dict(return_id=job["return_id"], return_slot=dict(
            hw_id=hw, flight_id=plan["flight_ids"][hw], revision=plan["revision"],
            runtime_id=report.runtime_id, sequence=report.sequence, follow=report.follow,
            latitude=slot["latitude"], longitude=slot["longitude"],
            valid_ms=int(1000 * min(remaining, self.params.SMART_SWARM_SOURCE_MAX_AGE_SEC)),
        ))

    def _paths_clear(self, plan, rows):
        ids = plan["target_drone_ids"]
        targets = {s["hw_id"]: (s["north_m"], s["east_m"]) for s in plan["slots"]}
        if len(targets) != len(ids):
            return False
        positions = {}
        for hw in ids:
            check_station_airborne(rows[hw], hw, plan["flight_ids"].get(hw), self.params)
            positions[hw] = position(rows[hw], plan["origin"])
        leader = plan["leader_hw_id"]
        # The leader already holds its actual position. It won't move to clear a path.
        targets.pop(leader)
        return (math.hypot(*positions[leader]) <= plan["radius_m"]
                and clear_paths(positions, targets, plan["clearance_m"]))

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
            if follower in plan["flight_ids"]:
                continue
            owner = observed_follower_owner(follower_row, plan["follows"][follower], self.params)
            if not owner or plan["sessions"].setdefault(follower, owner) != owner:
                continue
            flight = (follower_row.get("launch_reference") or {}).get("flight_id")
            if not isinstance(flight, str) or not flight:
                continue
            try:
                check_station_airborne(follower_row, follower, flight, self.params)
            except ValueError:
                continue
            # Narrow the Land guard once, without granting a new controller motion.
            plan["flight_ids"][follower] = flight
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
        """One shared dwell over advancing source samples, followed by one bounded recovery window."""
        leader = plan["leader_hw_id"]
        windows = {hw: DriftWindow() for hw in plan["target_drone_ids"]}
        warning_at = time.monotonic() + SETTLE_WARNING_SECONDS
        recovery = plan["recovery_sec"]
        deadline = (warning_at + recovery + POLL_SEC * 2 if arrival
                    else time.monotonic() + self.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC)
        gap_deadline = math.inf
        while time.monotonic() < deadline:
            try:
                rows = fleet_snapshot(self.deps)
                row = self._read(job, plan, rows=rows)
            except ObservationGap as gap:
                for window in windows.values():
                    window.samples.clear()
                gap_deadline = await wait_for_observation(gap, min(deadline, gap_deadline))
                continue
            gap_deadline = math.inf
            if not arrival:
                return row
            waiting = await self._waiting_followers(plan)
            reasons = self._motion_reasons(plan, rows, windows)
            for hw in waiting:
                if reasons.get(hw) != "telemetry":
                    reasons[hw] = "tracking"
            for hw in plan["unguided"]:
                if reasons.get(hw) in {"tracking", "outside_slot"}:
                    reasons[hw] = "guidance_unavailable"
            if not reasons:
                job["land_reason"] = "land_now" if self._land_now.is_set() else "settled"
                return row
            if reasons != job.get("waiting_reasons"):
                self._update(job, waiting_reasons=reasons)
            settled = leader not in reasons
            if ((settled and waiting) or time.monotonic() >= warning_at or "rejoin_until" in plan):
                if "rejoin_until" not in plan:
                    plan["rejoin_until"] = time.monotonic() + recovery
                    deadline = plan["rejoin_until"] + POLL_SEC * 2
                    self._update(job, state="rejoining", rejoin_until_ms=now_ms() + int(recovery * 1000),
                                 waiting_hw_ids=waiting, waiting_for_settle=not settled,
                                 message="Landing in place after recovery window")
                elif waiting != job["waiting_hw_ids"] or settled == job["waiting_for_settle"]:
                    self._update(job, waiting_hw_ids=waiting, waiting_for_settle=not settled)
                remaining = plan["rejoin_until"] - time.monotonic()
                if remaining <= 0 or self._land_now.is_set():
                    job["land_reason"] = "land_now" if self._land_now.is_set() else "deadline"
                    return row
                try:
                    await asyncio.wait_for(self._land_now.wait(), min(POLL_SEC, remaining))
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(POLL_SEC)
        raise ValueError("Leader position unconfirmed")

    def _motion_reasons(self, plan, rows, windows):
        reasons = {}
        leader = plan["leader_hw_id"]
        targets = {s["hw_id"]: (s["north_m"], s["east_m"]) for s in plan["slots"]}
        for hw, window in windows.items():
            row = rows.get(hw, {})
            reason = window.observe(row, SETTLE_SECONDS, self.params)
            if hw == leader or plan["captured_available"]:
                try:
                    check_station_airborne(row, hw, plan["flight_ids"].get(hw), self.params)
                    if math.dist(position(row, plan["origin"]), targets[hw]) > plan["radius_m"]:
                        reason = "outside_slot"
                except (ValueError, KeyError, TypeError):
                    reason = "telemetry"
                if reason in {"outside_slot", "telemetry"}:
                    window.samples.clear()
            if reason:
                reasons[hw] = reason
        if plan["captured_available"] and leader not in reasons and "telemetry" not in reasons.values():
            if not self._paths_clear(plan, rows):
                for hw in windows.keys() - {leader}:
                    reasons[hw] = "separation"
        return reasons

    async def _landing_reports(self, job, command):
        ids = command["target_drone_ids"]
        timings = {}
        results = await self.deps.get_command_tracker().get_return_results(
            [{"hw_id": hw, "command_id": command["command_id"]} for hw in ids],
            **({"timing_results": timings} if job.get("land_target_at_ms") else {}),
        )
        for hw, timing in timings.items():
            if (timing.get("target_at_ms") == job["land_target_at_ms"]
                    and timing.get("status") in ("on_time", "late", "independent")
                    and type(timing.get("invoked_at_ms")) is int):
                job["landing_timing_results"][hw] = timing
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
                grounded = (
                    row.get("landed_state") == 1
                    and observation_age_ms(row, "landed_state_timestamp_ms")
                    <= self.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000
                )
                job["aircraft_states"][hw] = "grounded" if grounded else "landing"
            elif job["aircraft_states"][hw] in {"landing", "grounded"}:
                job["aircraft_states"][hw] = "unconfirmed"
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
                # The command already has an identity. Retry observation only.
                await asyncio.sleep(POLL_SEC)
                continue
            if status.get("timeout_at") != timeout:
                timeout = status["timeout_at"]
                deadline = time.monotonic() + (timeout - now_ms()) / 1000
            done = status.get("status") == "completed"
            if mission == Mission.LAND.value:
                before = job["landed_hw_ids"]
                await self._landing_reports(job, command)
                if job["landed_hw_ids"] != before:
                    self._update(job)
            if (not done and status.get("phase") == "terminal") or (mission != Mission.LAND.value and any(
                status.get("acks", {}).get(k) for k in ("offline", "rejected", "errors")
            )):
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

    async def _issue(self, job, plan, *, move=None):
        remaining = self._remaining(plan)
        if remaining <= 0:
            raise TimeoutError("Return time budget exhausted")
        if topology_revision(self.deps.load_swarm() or []) != plan["revision"]:
            raise ValueError("Formation revision changed")
        leader = plan["leader_hw_id"]
        rows = fleet_snapshot(self.deps)
        row = self._read(job, plan, rows=rows)
        mission = Mission.PRECISION_MOVE if move else Mission.LAND
        ids = [leader] if move else [hw for hw in plan["target_drone_ids"] if hw in plan["sessions"]]
        expires = now_ms() + int(min(remaining, self.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC) * 1000)
        guards = {}
        for hw in ids:
            guard = dict(
                formation_phase="leader_home" if move else "land",
                flight_id=plan["flight_ids"].get(hw),
                expected_mode=plan["mode"] if hw == leader else "OFFBOARD",
                expected_control_command_id=plan["owner"] if hw == leader else plan["sessions"][hw],
                expires_at_ms=expires,
            )
            if move:
                guard.update(latitude=row["position_lat"], longitude=row["position_long"], radius_m=plan["radius_m"])
            guards[hw] = guard
        if not move:
            for hw in ids:
                job["aircraft_states"][hw] = "land_requested"
        if not move and job["landing_timing"] == "best_effort":
            hint, reason = landing_hint(
                job, rows, guards, now_ms(), source_max_age_sec=self.params.SMART_SWARM_SOURCE_MAX_AGE_SEC,
            )
            if hint is None:
                job["landing_timing_results"] = {
                    hw: dict(status="independent", reason=reason) for hw in ids
                }
            else:
                job["land_target_at_ms"] = hint.target_at_ms
                for guard in guards.values():
                    guard["land_timing"] = hint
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

    async def _waiting_followers(self, plan):
        followers = set(plan["target_drone_ids"]) - {plan["leader_hw_id"]}
        commands = await self.deps.get_command_tracker().get_control_relevant_commands(
            native_owner_ids=set(plan["sessions"].values()))
        plan["unguided"] = unguided_followers(plan, commands)
        reports = {c["command_id"]: (c.get("swarm_runtime") or {}).get("nodes", {}) for c in commands}
        rows = fleet_snapshot(self.deps)
        waiting = []
        for hw in sorted(followers, key=int):
            owner = plan["sessions"].get(hw)
            report = reports.get(owner, {}).get(hw) or {}
            if report.get("runtime_id"):
                plan.setdefault("recovery_children", {}).setdefault(hw, report["runtime_id"])
            row = rows.get(hw, {})
            if report.get("phase") == "takeover" or follower_override(row, hw, plan, self.params):
                raise ValueError(f"H{hw} · flight control changed")
            if (not owner or report.get("phase") != "tracking"
                    or str(report.get("follow")) != plan["follows"][hw]
                    or report.get("revision") != plan["revision"]
                    or report.get("applied_revision") not in {None, plan["revision"]}
                    or not 0 <= now_ms() - (report.get("received_at_ms") or 0) <= 5000
                    or observed_follower_owner(row, plan["follows"][hw], self.params) != owner):
                waiting.append(hw)
        return waiting

    async def _execute(self, job, plan):
        row = await self._settle(job, plan, arrival=False)
        move = leader_motion(plan, row, self.params, self._remaining(plan))
        if move:
            await self._issue(job, plan, move=move)
        self._update(job, state="approaching", arrival_at_ms=now_ms(), message="Settling over launch")
        await self._settle(job, plan, arrival=True)
        self._read(job, plan)
        missing = set(plan["target_drone_ids"]) - plan["sessions"].keys()
        for hw in missing:
            job["aircraft_states"][hw] = "unconfirmed"
        self._update(job, state="landing", active_hw_id=None, message="Landing in place",
                     land_requested_at_ms=now_ms(), waiting_reasons={}, waiting_hw_ids=[], waiting_for_settle=False)
        await self._issue(job, plan)
        if missing:
            raise ValueError("Landing unconfirmed · " + ", ".join(f"D{hw}" for hw in sorted(missing)))
        self._update(job, state="completed", message="All aircraft landed and disarmed")

    async def _run(self, job, plan):
        try:
            async with asyncio.timeout(plan["max_duration_sec"]) as operation:
                plan["deadline"] = operation.when()
                await self._execute(job, plan)
        except Exception as exc:
            logger.exception("Swarm Return step unconfirmed")
            reason = str(getattr(exc, "detail", exc)) or "Return time budget exhausted"
            self._stop(job, "stopped", reason)

    # Read historical receipts from older stations without issuing fallback RTL.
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
