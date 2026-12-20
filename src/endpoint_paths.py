"""Per-consumer approved address choice; callers retain protocols and authority."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from src.enrollment_endpoints import ControlPolicy

TARGET_HEADERS = {'hw_id': 'X-MDS-Target-HW-ID', 'node_uuid': 'X-MDS-Target-UUID',
                  'runtime_mode': 'X-MDS-Target-Mode', 'process_boot_id': 'X-MDS-Target-Process'}
SERVICE_HEADERS = {'hw_id': 'X-MDS-Node-HW-ID', 'node_uuid': 'X-MDS-Node-UUID',
                   'runtime_mode': 'X-MDS-Node-Mode', 'process_boot_id': 'X-MDS-Node-Process'}


def identity_headers(identity, *, target=False):
    keys = TARGET_HEADERS if target else SERVICE_HEADERS
    return {header: str(getattr(identity, field)) for field, header in keys.items()}


def install_identity_guard(app, serving_identity):
    """Optional target fence before any native HTTP handler or command receipt."""
    from fastapi.responses import JSONResponse

    @app.middleware('http')
    async def guard(request, call_next):
        expected = {field: request.headers.get(header) for field, header in TARGET_HEADERS.items()}
        identity = serving_identity()
        if any(value is not None for value in expected.values()):
            if (identity is None or any(expected[field] != str(getattr(identity, field))
                    for field in ('hw_id', 'node_uuid', 'runtime_mode'))
                    or (expected['process_boot_id'] is not None
                        and expected['process_boot_id'] != identity.process_boot_id)):
                return JSONResponse({'detail': 'The serving aircraft identity changed; review its connection.'}, status_code=409)
        response = await call_next(request)
        current = serving_identity()
        if current is not None and current == identity:
            response.headers.update(identity_headers(current))
        return response


class EndpointUnavailable(ValueError):
    """No approved address supplied an admissible response within the caller's budget."""


class EndpointChanged(EndpointUnavailable):
    """The enrollment/approval used to start this observation is no longer current."""


def matches_payload(policy: ControlPolicy, payload: dict) -> bool:
    return (isinstance(payload, dict) and policy.matches_identity(
        hw_id=payload.get('hw_id'), node_uuid=payload.get('node_uuid'),
        runtime_mode=payload.get('runtime_mode'))
        and isinstance(payload.get('process_boot_id'), str) and bool(payload['process_boot_id']))


@dataclass
class EndpointPaths:
    policy: ControlPolicy
    active_address: str | None = None
    preferred_retry_at: float = 0.0

    def candidates(self, now: float | None = None) -> tuple[str, str]:
        now = time.monotonic() if now is None else now
        pair = (self.policy.primary_ip, self.policy.backup_ip)
        return pair[::-1] if now < self.preferred_retry_at else pair

    def accepted(self, address: str, now: float, *, recheck_after: float):
        if address not in (self.policy.primary_ip, self.policy.backup_ip):
            raise ValueError('Address is outside the approved connection')
        self.active_address = address
        if address == self.policy.primary_ip:
            self.preferred_retry_at = 0.0
        elif not self.preferred_retry_at:
            self.preferred_retry_at = now + recheck_after

    def failed(self, address: str, now: float, *, recheck_after: float):
        if address == self.policy.primary_ip:
            self.preferred_retry_at = now + recheck_after

    def observation(self, service: str) -> dict:
        return {'service': service, 'address': self.active_address,
                'path': ('preferred' if self.active_address == self.policy.primary_ip else 'backup')
                        if self.active_address else 'unknown',
                'revision': self.policy.revision}


async def verified_read(paths: EndpointPaths, read, *, deadline: float, current,
                        recheck_after: float):
    """Sequential read-only attempts share one deadline, never a new timeout per path.

    ``read(address, remaining)`` validates the native service's identity and
    payload before returning. Only explicitly classified failures may try the
    other address; authorization failures, cancellation and writes never retry.
    """
    choices = paths.candidates()
    last_error = None
    for index, address in enumerate(choices):
        if not current(paths.policy):
            raise EndpointChanged('Aircraft connection changed during the request')
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        budget = remaining / (len(choices) - index)
        try:
            result = await asyncio.wait_for(read(address, budget), budget)
        except (EndpointUnavailable, TimeoutError) as exc:
            last_error = exc
            paths.failed(address, time.monotonic(), recheck_after=recheck_after)
            continue
        if not current(paths.policy):
            raise EndpointChanged('Aircraft connection changed during the request')
        if time.monotonic() >= deadline:
            break
        paths.accepted(address, time.monotonic(), recheck_after=recheck_after)
        return address, result
    raise EndpointUnavailable('No approved address returned current aircraft data') from last_error
