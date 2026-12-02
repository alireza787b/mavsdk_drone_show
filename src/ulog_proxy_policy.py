"""Shared timeout policy for GCS-proxied onboard ULog operations."""

from __future__ import annotations

import math
import os


DEFAULT_DRONE_ULOG_PROXY_TIMEOUT_SECONDS = 30.0
DEFAULT_DRONE_ULOG_SUMMARY_TIMEOUT_SECONDS = 90.0


def _timeout_readback(key: str, default: float) -> tuple[float, str]:
    try:
        value = float(os.environ[key])
    except (KeyError, ValueError):
        return default, "default"
    if not math.isfinite(value) or value <= 0:
        return default, "default"
    return value, "process"


def drone_ulog_proxy_timeout_readback() -> tuple[float, str]:
    """The timeout actually used by inventory requests and its effective source."""
    return _timeout_readback("MDS_ULOG_PROXY_TIMEOUT_SEC", DEFAULT_DRONE_ULOG_PROXY_TIMEOUT_SECONDS)


def drone_ulog_proxy_timeout_seconds() -> float:
    return drone_ulog_proxy_timeout_readback()[0]


def drone_ulog_summary_timeout_seconds() -> float:
    """Return the bounded timeout for staged ULog summary parsing."""
    return _timeout_readback("MDS_ULOG_SUMMARY_TIMEOUT_SEC", DEFAULT_DRONE_ULOG_SUMMARY_TIMEOUT_SECONDS)[0]
