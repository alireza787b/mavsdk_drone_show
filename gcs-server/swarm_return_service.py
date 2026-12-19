"""One reviewed group approach followed by separate native landings.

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

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from command_submission import submit_tracked_command
from mds_logging import get_logger
from schemas import SubmitCommandRequest
from sequential_return_service import command_failure_reason
from src.command_contract import normalize_explicit_target_hw_ids
from src.enums import Mission
from src.smart_swarm_contract import topology_revision
from src.swarm_return_guard import check_airborne, mode_name, speed
from swarm_return_plan import (
    build_plan,
    clear_leg,
    distance_to_leg,
    fleet_snapshot,
    other_aircraft,
    pick_order,
    plan_route,
    position,
    require_spacing,
    translated,
)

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


def public_plan(plan):
    return {
        key: plan[key]
        for key in (
            "target_drone_ids",
            "leader_hw_id",
            "cluster_id",
            "revision",
            "destination",
            "pads",
            "transfer_order",
            "phases",
            "plan_id",
            "speed_m_s",
            "radius_m",
            "clearance_m",
            "transit_radius_m",
            "leg_count",
        )
    }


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
                    <= now_ms() - (row.get("heartbeat_timestamp_ms") or 0)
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

    async def _plan(self, ids):
        try:
            normalize_explicit_target_hw_ids(ids)
            if any(not hw.isdecimal() or str(int(hw)) != hw or int(hw) < 1 for hw in ids):
                raise ValueError("Choose valid aircraft in To")
            return await build_plan(self.deps, ids)
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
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

    async def start(self, request):
        async with self.lock:
            for job in self.jobs.values():
                if job["idempotency_key"] == request.idempotency_key:
                    if (
                        job["plan_id"] != request.plan_id
                        or job["target_drone_ids"] != request.target_drone_ids
                    ):
                        raise HTTPException(409, "Return request already belongs to a different plan")
                    return copy.deepcopy(job)
            if any(job["state"] in ACTIVE for job in self.jobs.values()):
                raise HTTPException(409, "Swarm Return is already running")
            expires, reviewed = self.reviews.get(request.plan_id, (0, None))
            if expires <= time.monotonic():
                raise HTTPException(409, "Return review expired. Review the current aircraft again.")
            plan = await self._plan(request.target_drone_ids)
            if reviewed["plan_id"] != plan["plan_id"]:
                raise HTTPException(409, "Aircraft or approach changed. Review Swarm Return again.")
            plan["plan_id"] = request.plan_id
            self.reviews.pop(request.plan_id)
            job = dict(
                **public_plan(plan),
                return_id=str(uuid.uuid4()),
                idempotency_key=request.idempotency_key,
                state="returning",
                message="Confirming Hold for the return",
                active_hw_id=None,
                aircraft_states=dict.fromkeys(request.target_drone_ids, "following"),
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

    def _read(self, job, plan, *, command=None):
        rows = fleet_snapshot(self.deps)
        ids = plan["target_drone_ids"]
        outside = other_aircraft(rows, ids, plan["origin"], self.params)
        if outside.keys() != plan["outside"].keys() or any(
            math.dist(point, plan["outside"][hw]) > plan["radius_m"] for hw, point in outside.items()
        ):
            raise ValueError("Nearby aircraft changed. Check the return area.")
        points = outside.copy()
        for pad in plan["pads"]:
            hw = pad["hw_id"]
            row = rows.get(hw, {})
            ref = check_airborne(row, hw, pad["flight_id"], self.params)
            if any(ref.get(k) != v for k, v in pad.items() if k != "hw_id"):
                raise ValueError(f"H{hw} · launch record changed")
            points[hw] = position(row, plan["origin"])
            owners, modes = {plan["owners"][hw]}, {plan["modes"][hw]}
            if command and hw in command["target_drone_ids"]:
                owners.add(command["command_id"])
                modes.add("HOLD")
                if command["mission_type"] == Mission.PRECISION_MOVE.value:
                    modes.add("OFFBOARD")
            if row.get("last_control_command_id") not in owners or mode_name(row) not in modes:
                job["aircraft_states"][hw] = "takeover"
                raise ValueError(f"H{hw} · flight control changed")
            if (
                not row["position_alt"]
                > pad["altitude_msl_m"] + self.params.PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M
            ):
                raise ValueError(f"H{hw} · approach height unconfirmed")
        require_spacing(points, plan["clearance_m"])
        return rows, points

    async def _settle(self, job, plan, expected=None):
        anchor = expected
        start = None
        deadline = time.monotonic() + self.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC
        while time.monotonic() < deadline:
            rows, points = self._read(job, plan)
            tolerance = plan["transit_radius_m"] if job["state"] == "returning" else plan["radius_m"]
            if anchor is None:
                anchor = {hw: points[hw] for hw in plan["target_drone_ids"]}
            ready = all(
                math.dist(points[hw], target) <= tolerance
                and speed(rows[hw]) <= self.params.PRECISION_MOVE_SETTLE_SPEED_MPS
                and rows[hw].get("smart_swarm_active") is False
                for hw, target in anchor.items()
            )
            if not ready:
                start = None
                anchor = expected
            elif start is None:
                start = {hw: rows[hw]["global_position_timestamp_ms"] for hw in anchor}
            elif all(
                rows[hw]["global_position_timestamp_ms"] - start[hw]
                >= self.params.PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC * 1000
                for hw in anchor
            ):
                return rows
            await asyncio.sleep(POLL_SEC)
        raise ValueError("Stable aircraft positions were not confirmed. Check the approach.")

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
                <= now_ms() - (row.get("heartbeat_timestamp_ms") or 0)
                <= self.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000
            ):
                job["aircraft_states"][hw] = "landing"
        job["landed_hw_ids"] = [
            hw
            for hw in job["target_drone_ids"]
            if hw in job["landed_hw_ids"] or job["aircraft_states"][hw] == "landed"
        ]

    def _confirm_pads(self, plan, command, submitted_at):
        rows = fleet_snapshot(self.deps)
        for hw, spot in plan["locations"].items():
            row = rows.get(hw, {})
            if (
                row.get("global_position_valid") is not True
                or row.get("last_control_command_id") != command["command_id"]
                or row.get("is_armed") is not False
                or row.get("landed_state") != 1
                or any(
                    not submitted_at <= (row.get(field) or 0) <= now_ms()
                    for field in (
                        "global_position_timestamp_ms",
                        "heartbeat_timestamp_ms",
                        "landed_state_timestamp_ms",
                    )
                )
                or now_ms() - row["global_position_timestamp_ms"]
                > self.params.SMART_SWARM_SOURCE_MAX_AGE_SEC * 1000
            ):
                return False
            if math.dist(position(row, plan["origin"]), spot) > plan["radius_m"]:
                raise ValueError(f"H{hw} · landed outside the original launch spot")
        return True

    async def _wait(self, job, plan, command, points):
        tracker = self.deps.get_command_tracker()
        mission, ids = command["mission_type"], command["target_drone_ids"]
        deadline = time.monotonic() + self.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC
        timeout = None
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
                    if self._confirm_pads(plan, command, status["submitted_at"]):
                        return
            else:
                rows, live = self._read(job, plan, command=command)
                if mission == Mission.PRECISION_MOVE.value:
                    mover = ids[0]
                    for hw in plan["target_drone_ids"]:
                        transit = job["state"] == "returning"
                        target = (
                            plan["leg_end"][hw]
                            if transit
                            else (plan["locations"][hw] if hw == mover else points[hw])
                        )
                        start = plan["leg_start"][hw] if transit else points[hw]
                        allowance = plan["transit_radius_m"] if transit else plan["radius_m"]
                        if distance_to_leg(live[hw], start, target) > allowance:
                            raise ValueError(f"H{hw} · left the reviewed approach")
                if done and all(
                    rows[hw].get("last_control_command_id") == command["command_id"]
                    and mode_name(rows[hw]) == "HOLD"
                    and rows[hw]["heartbeat_timestamp_ms"] >= status["submitted_at"]
                    for hw in ids
                ):
                    for hw in ids:
                        plan["owners"][hw] = command["command_id"]
                        plan["modes"][hw] = "HOLD"
                    return
            await asyncio.sleep(POLL_SEC)
        raise ValueError("Command confirmation timed out")

    async def _issue(self, job, plan, mission, ids):
        remaining = plan["deadline"] - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Return time budget exhausted")
        if topology_revision(self.deps.load_swarm() or []) != plan["revision"]:
            raise ValueError("Formation revision changed")
        rows, points = self._read(job, plan)
        moving = mission == Mission.PRECISION_MOVE
        landing = mission == Mission.LAND
        params = self.params
        extra = {}
        if moving:
            hw = ids[0]
            target = plan["leg_end"][hw] if job["state"] == "returning" else plan["locations"][hw]
            if job["state"] == "approaching" and not clear_leg(
                hw, points, target, plan["clearance_m"] + plan["radius_m"]
            ):
                raise ValueError(f"H{hw} · transfer corridor occupied")
            extra["precision_move"] = dict(
                frame="launch",
                translation_m={},
                speed_m_s=plan["speed_m_s"],
                timeout_sec=params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC
                + math.dist(points[hw], target) / plan["speed_m_s"],
            )
        guards = {}
        for hw in ids:
            row = rows[hw]
            pad = next(p for p in job["pads"] if p["hw_id"] == hw)
            if landing and (
                math.dist(points[hw], plan["locations"][hw]) > plan["radius_m"]
                or row.get("smart_swarm_active") is not False
            ):
                raise ValueError(f"H{hw} · landing spot or control release unconfirmed")
            transit = moving and job["state"] == "returning"
            offset = (
                tuple(a - b for a, b in zip(plan["leg_end"][hw], plan["locations"][hw]))
                if transit
                else (0.0, 0.0)
            )
            guards[hw] = dict(
                flight_id=pad["flight_id"],
                expected_mode=plan["modes"][hw],
                expected_control_command_id=plan["owners"][hw],
                launch_north_m=offset[0],
                launch_east_m=offset[1],
                radius_m=plan["transit_radius_m"] if transit else plan["radius_m"],
                latitude=pad["latitude"] if landing else row["position_lat"],
                longitude=pad["longitude"] if landing else row["position_long"],
                initial_hold=mission == Mission.HOLD,
                expires_at_ms=now_ms()
                + int(min(remaining, params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC) * 1000),
            )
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
                **extra,
            ),
        )
        command["command_id"] = receipt.command_id
        self._update(job)
        await self._wait(job, plan, command, points)

    async def _execute(self, job, plan):
        leader, ids = plan["leader_hw_id"], plan["target_drone_ids"]
        await self._issue(job, plan, Mission.HOLD, ids)
        self._update(job, aircraft_states=dict.fromkeys(ids, "holding"))
        rows = await self._settle(job, plan)
        plan_route(plan, rows, self.params, plan["deadline"] - time.monotonic())
        self._update(job, leg_count=len(plan["legs"]), transfer_order=plan["transfer_order"])
        plan["leg_start"] = translated(plan["arrival"], plan["start"][leader])
        for index, offset in enumerate(plan["legs"], 1):
            plan["leg_end"] = translated(plan["arrival"], offset)
            self._update(
                job,
                leg_index=index,
                message="Returning in formation",
                aircraft_states=dict.fromkeys(ids, "returning"),
            )
            await self._issue(job, plan, Mission.PRECISION_MOVE, ids)
            await self._settle(job, plan, plan["leg_end"])
            plan["leg_start"] = plan["leg_end"]
        # A nominally aligned pad can still be outside tolerance after Hold.
        # Recheck the same straight transfers against actual waiting positions.
        _, points = self._read(job, plan)
        plan["transfer_order"] = pick_order(
            points, plan["locations"], plan["clearance_m"] + 2 * plan["radius_m"], plan["radius_m"]
        )
        self._update(
            job,
            state="approaching",
            transfer_order=plan["transfer_order"],
            active_hw_id=None,
            message="Checking original launch spots",
            aircraft_states=dict.fromkeys(ids, "holding"),
        )
        expected = {hw: points[hw] for hw in ids}
        for hw in plan["transfer_order"]:
            job["aircraft_states"][hw] = "approaching"
            self._update(job, active_hw_id=hw, message=f"H{hw} approaching its original launch spot")
            await self._issue(job, plan, Mission.PRECISION_MOVE, [hw])
            expected[hw] = plan["locations"][hw]
            job["aircraft_states"][hw] = "holding"
            await self._settle(job, plan, expected)
        await self._settle(job, plan, plan["locations"])
        self._update(
            job,
            state="landing",
            active_hw_id=None,
            message="Landing at original launch spots",
            aircraft_states=dict.fromkeys(ids, "holding"),
        )
        await self._issue(job, plan, Mission.LAND, ids)
        self._update(job, state="completed", message="All aircraft landed and disarmed")

    async def _run(self, job, plan):
        try:
            plan["deadline"] = time.monotonic() + self.params.PRECISION_MOVE_MAX_TIMEOUT_SEC
            async with asyncio.timeout(self.params.PRECISION_MOVE_MAX_TIMEOUT_SEC):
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

    async def _fallback(self, job, plan, reason):
        """One conditional RTL attempt. No retries, retargeting or inferred ownership."""
        tracker = self.deps.get_command_tracker()
        history = {}
        for step in job["commands"]:
            status, _ = await tracker.get_recovery_progress(
                step["command_id"], idempotency_key=step["idempotency_key"]
            )
            if status:
                history[status["command_id"]] = (step, status)
        rows = fleet_snapshot(self.deps)
        guards = {}
        for pad in job["pads"]:
            hw = pad["hw_id"]
            job["fallback_results"][hw] = "skipped"
            if job["aircraft_states"][hw] in {"takeover", "landed"}:
                continue
            row = rows.get(hw, {})
            try:
                check_airborne(row, hw, pad["flight_id"], self.params)
            except (TypeError, ValueError):
                continue
            owner, mode = row.get("last_control_command_id"), mode_name(row)
            if mode not in {"HOLD", "OFFBOARD"}:
                continue
            if owner == plan["sessions"][hw]:
                if row.get("smart_swarm_active") is not True or mode != "OFFBOARD":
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
                flight_id=pad["flight_id"],
                expected_control_command_id=owner,
                expected_mode=mode,
                expires_at_ms=now_ms() + int(self.params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC * 1000),
                latitude=row["position_lat"],
                longitude=row["position_long"],
                radius_m=plan["radius_m"],
                fallback=True,
            )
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
                and status["submitted_at"] <= row.get("heartbeat_timestamp_ms", 0) <= now_ms()
                and now_ms() - row["heartbeat_timestamp_ms"]
                <= self.params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000
            ):
                outcome = "confirmed"
            elif status.get("phase") == "terminal" or ack.get("category") in {"offline", "error"}:
                outcome = "unconfirmed"
            else:
                continue
            job["fallback_results"][hw] = outcome
            job["aircraft_states"][hw] = "landed" if hw in job["landed_hw_ids"] else "rtl_" + outcome
