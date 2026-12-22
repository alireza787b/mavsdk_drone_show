"""Same-session reacquisition after protective Hold; never edits formation roles."""
from __future__ import annotations

import math


class LeaderRecoveryWindow:
    def __init__(self, *, started_at: float, wait_sec: float, stable_sec: float,
                 keep_waiting: bool = False, auto_rejoin_deadline: float | None = None):
        if not all(math.isfinite(v) for v in (started_at, wait_sec, stable_sec)):
            raise ValueError("Leader recovery timing must be finite")
        if not 0 < stable_sec < wait_sec:
            raise ValueError("Leader recovery requires 0 < stable time < wait time")
        if auto_rejoin_deadline is not None and not math.isfinite(auto_rejoin_deadline):
            raise ValueError("Auto-rejoin deadline must be finite")
        self.keep_waiting = keep_waiting
        # The runtime freezes this deadline from the older original position /
        # heading source clock at loss. Fresh arrivals never extend permission.
        self.auto_rejoin_deadline = auto_rejoin_deadline
        self.bounded_rejoin = keep_waiting or auto_rejoin_deadline is not None
        self.first_sample = None
        self.last_sample = None
        self.deadline = auto_rejoin_deadline if auto_rejoin_deadline is not None else started_at + wait_sec
        if not math.isfinite(self.deadline):
            raise ValueError("Leader recovery deadline must be finite")
        self.stable_sec = stable_sec
        self.fresh_since = None
        self.terminal = None

    def observe(self, *, now: float, ready: bool, cancelled: bool = False, sample_time=None) -> str:
        # Pilot takeover wins even if fresh data arrives on the same iteration.
        if cancelled:
            self.terminal = "cancelled"
        if self.terminal:
            return self.terminal
        if not math.isfinite(now) or now >= self.deadline:
            self.terminal = "review_required" if self.bounded_rejoin else "expired"
        elif not ready or (self.bounded_rejoin and not self._usable_sample(sample_time, now)):
            self.fresh_since = None
            self.first_sample = None
            self.last_sample = None
        elif self.fresh_since is None:
            self.fresh_since = now
            self.first_sample = sample_time
            self.last_sample = sample_time
        elif (sample_time is not None and self.last_sample is not None
              and any(current < previous for current, previous in zip(sample_time, self.last_sample))):
            self.fresh_since = now
            self.first_sample = sample_time
            self.last_sample = sample_time
        elif (now - self.fresh_since >= self.stable_sec
              and (self.first_sample is None or sample_time is not None
                   and all(current > first for current, first in zip(sample_time, self.first_sample)))):
            self.terminal = "recovered"
        else:
            self.last_sample = sample_time
        return self.terminal or "waiting"

    @staticmethod
    def _usable_sample(sample_time, now):
        """Original component clocks are required for automatic rejoin."""
        return (isinstance(sample_time, (tuple, list)) and len(sample_time) == 2
                and all(isinstance(value, (int, float)) and math.isfinite(value)
                        and value > 0 for value in sample_time))
