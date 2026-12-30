"""Shared helpers for evaluating synchronized mission start timing."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import math
import time
from typing import Optional


class InvalidSynchronizedStartTime(ValueError):
    """An explicit start time was supplied and cannot be used as a schedule."""


@dataclass(frozen=True)
class SynchronizedStartDecision:
    effective_start_time: float
    wait_seconds: float
    late_by_seconds: float
    should_wait: bool
    should_abort: bool
    reason: str


def _is_immediate_start(requested_start_time: object) -> bool:
    """None, empty, zero, and a negative number mean start immediately.

    A non-finite value is an explicit malformed schedule, not an immediate start.
    """
    if requested_start_time in (None, "", 0, "0"):
        return True
    if isinstance(requested_start_time, bool):
        return False
    if isinstance(requested_start_time, (int, float)) and math.isfinite(requested_start_time):
        return requested_start_time <= 0
    return False


def resolve_requested_start_time(
    requested_start_time: Optional[float],
    *,
    logger: logging.Logger | None = None,
) -> Optional[float]:
    """Normalize external start-time input before mission startup work begins.

    Immediate-start inputs return ``None``. A malformed explicit timestamp raises
    :class:`InvalidSynchronizedStartTime` so the caller cannot treat it as launch now.
    """
    if _is_immediate_start(requested_start_time):
        if logger is not None:
            if requested_start_time in (None, "", 0, "0"):
                logger.info(
                    "No synchronized start time provided. Immediate launch will anchor at the local startup gate."
                )
            else:
                logger.info(
                    "Immediate synchronized launch requested. Start time will anchor at the local startup gate."
                )
        return None

    try:
        normalized = float(requested_start_time)
    except (TypeError, ValueError) as exc:
        if logger is not None:
            logger.error("Invalid synchronized start time provided. Refusing to launch.")
        raise InvalidSynchronizedStartTime(
            "Invalid synchronized start time provided. Refusing to launch."
        ) from exc

    if not math.isfinite(normalized):
        if logger is not None:
            logger.error("Non-finite synchronized start time provided. Refusing to launch.")
        raise InvalidSynchronizedStartTime(
            "Non-finite synchronized start time provided. Refusing to launch."
        )

    if logger is not None:
        logger.info("Synchronized start time provided: %s.", time.ctime(normalized))
    return normalized


def evaluate_synchronized_start(
    synchronized_start_time: Optional[float],
    *,
    late_tolerance_sec: float = 0.0,
    now: Optional[float] = None,
) -> SynchronizedStartDecision:
    """Resolve whether a synchronized mission should wait, proceed, or abort.

    `synchronized_start_time` is expected to be an epoch-second timestamp.
    A value of `None`, `0`, or a negative number means "start immediately".
    A non-finite or otherwise unusable explicit timestamp raises
    :class:`InvalidSynchronizedStartTime` and must not be treated as launch now.
    """
    try:
        resolved_now = float(time.time() if now is None else now)
    except (TypeError, ValueError):
        resolved_now = float(time.time())
    if not math.isfinite(resolved_now):
        resolved_now = float(time.time())

    try:
        tolerance = float(late_tolerance_sec)
    except (TypeError, ValueError):
        tolerance = 0.0
    if not math.isfinite(tolerance):
        tolerance = 0.0
    tolerance = max(0.0, tolerance)

    if synchronized_start_time is None:
        return SynchronizedStartDecision(
            effective_start_time=resolved_now,
            wait_seconds=0.0,
            late_by_seconds=0.0,
            should_wait=False,
            should_abort=False,
            reason="No start_time provided; using now.",
        )

    try:
        requested_start_time = float(synchronized_start_time)
    except (TypeError, ValueError) as exc:
        raise InvalidSynchronizedStartTime(
            "Invalid start_time provided. Refusing to launch."
        ) from exc

    if not math.isfinite(requested_start_time):
        raise InvalidSynchronizedStartTime(
            "Non-finite start_time provided. Refusing to launch."
        )

    if requested_start_time <= 0:
        return SynchronizedStartDecision(
            effective_start_time=resolved_now,
            wait_seconds=0.0,
            late_by_seconds=0.0,
            should_wait=False,
            should_abort=False,
            reason="Immediate execution requested.",
        )

    if requested_start_time > resolved_now:
        wait_seconds = requested_start_time - resolved_now
        return SynchronizedStartDecision(
            effective_start_time=requested_start_time,
            wait_seconds=wait_seconds,
            late_by_seconds=0.0,
            should_wait=True,
            should_abort=False,
            reason=f"Waiting {wait_seconds:.2f}s until synchronized start time.",
        )

    late_by_seconds = resolved_now - requested_start_time
    if late_by_seconds > tolerance:
        return SynchronizedStartDecision(
            effective_start_time=requested_start_time,
            wait_seconds=0.0,
            late_by_seconds=late_by_seconds,
            should_wait=False,
            should_abort=True,
            reason=(
                f"Start time was {late_by_seconds:.2f}s ago, exceeding the "
                f"{tolerance:.2f}s late-start tolerance."
            ),
        )

    return SynchronizedStartDecision(
        effective_start_time=requested_start_time,
        wait_seconds=0.0,
        late_by_seconds=late_by_seconds,
        should_wait=False,
        should_abort=False,
        reason=(
            f"Start time was {late_by_seconds:.2f}s ago; continuing within the "
            f"{tolerance:.2f}s late-start tolerance."
        ),
    )
