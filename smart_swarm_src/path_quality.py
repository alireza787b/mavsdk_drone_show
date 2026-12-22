"""Bounded application-level comparison for an approved peer path pair.

This module is deliberately transport-agnostic. It compares matching advancing
motion frames on one follower's monotonic clock; it never sends flight commands.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PathQualityPolicy:
    min_matches: int = 6
    min_incumbent_coverage: float = 0.75
    min_useful_advances: int = 6
    advantage_sec: float = 0.067
    advantage_share: float = 0.80


def motion_frame_key(sample: dict, *, use_local_ned: bool = False) -> tuple | None:
    """Return a stable key for one advancing position/heading frame."""
    if not isinstance(sample, dict):
        return None
    identity = (sample.get("process_boot_id"), sample.get("node_uuid"), sample.get("hw_id"))
    position = sample.get("local_position_timestamp_ms" if use_local_ned else "global_position_timestamp_ms")
    heading = sample.get("attitude_timestamp_ms")
    if not identity[0] or position is None or heading is None:
        return None
    return identity + ("local" if use_local_ned else "global", position)


def compare_paths(incumbent: dict[tuple, float], candidate: dict[tuple, float],
                  *, policy: PathQualityPolicy = PathQualityPolicy(), window: tuple[float, float] | None = None) -> dict:
    """Compare only matching frames and return an explainable qualification result."""
    common = set(incumbent).intersection(candidate)
    if not common:
        return {"qualified": False, "reason": "no_matched_advances", "matches": 0}
    pairs = [(incumbent[key], candidate[key]) for key in common]
    incumbent_count = len(incumbent)
    candidate_count = len(candidate)
    improvements = [old - new for old, new in pairs]
    useful = [value for value in improvements if value >= policy.advantage_sec]
    incumbent_gaps = _worst_gap(incumbent, window)
    candidate_gaps = _worst_gap(candidate, window)
    qualified = (
        len(common) >= policy.min_matches
        and len(common) / max(1, incumbent_count) >= policy.min_incumbent_coverage
        and candidate_count >= max(policy.min_useful_advances, incumbent_count)
        and len(useful) / len(common) >= policy.advantage_share
        and candidate_gaps <= incumbent_gaps + 1e-3
    )
    return {
        "qualified": qualified,
        "reason": "qualified" if qualified else "insufficient_sustained_improvement",
        "matches": len(common), "incumbent_advances": incumbent_count,
        "candidate_advances": candidate_count, "advantage_share": len(useful) / len(common),
        "incumbent_worst_gap_sec": incumbent_gaps, "candidate_worst_gap_sec": candidate_gaps,
    }


def _worst_gap(arrivals: dict[tuple, float], window=None) -> float:
    values = sorted(arrivals.values())
    if window is not None:
        start, end = window
        values = [start, *(value for value in values if start <= value <= end), end]
    if len(values) < 2:
        return float("inf")
    return max(b - a for a, b in zip(values, values[1:]))
