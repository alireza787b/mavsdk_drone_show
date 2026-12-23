"""Managed timing bounds for read-only native formation capture."""
from dataclasses import dataclass

from src.settings.env_registry import shipped_setting


@dataclass(frozen=True)
class CaptureTiming:
    acquisition_sec: float
    max_source_age_ms: float
    max_skew_ms: float

    @classmethod
    def from_params(cls, params):
        def seconds(name):
            value = getattr(params, name, None)
            return float(shipped_setting(f'MDS_{name}').default if value is None else value)

        return cls(seconds('SWARM_CAPTURE_ACQUISITION_TIMEOUT_SEC'),
                   seconds('SWARM_CAPTURE_MAX_SOURCE_AGE_SEC') * 1000,
                   seconds('SWARM_CAPTURE_MAX_SKEW_SEC') * 1000)
