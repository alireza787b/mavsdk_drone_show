"""Read a provisioned companion's small identity response over an operator-reviewed address."""
import asyncio
from dataclasses import dataclass

import httpx

from src.drone_api_routes import DRONE_IDENTITY_ROUTE
from src.enrollment_endpoints import ServiceIdentity
from src.network_address import host_address


@dataclass(frozen=True)
class IdentityProbe:
    identity: ServiceIdentity | None = None
    unreachable: bool = False


async def probe_service_identity_result(address: str, port: int, *, timeout: float = 2.0) -> IdentityProbe:
    host = host_address(address)
    host = f'[{host}]' if ':' in host else host
    url = f"http://{host}:{port}{DRONE_IDENTITY_ROUTE}"

    async def read():
        # Connect expiry must be distinguished from an incomplete application
        # reply. Keep the connect timeout inside the absolute read budget.
        phase = httpx.Timeout(timeout, connect=timeout * 0.9)
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=phase) as client:
            async with client.stream("GET", url, headers={"Accept-Encoding": "identity", "Cache-Control": "no-cache"}) as response:
                if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                    return None
                body = bytearray()
                async for chunk in response.aiter_raw(chunk_size=2048):
                    if len(chunk) + len(body) > 2048:
                        return None
                    body.extend(chunk)
                return ServiceIdentity.model_validate_json(body)

    try:
        return IdentityProbe(await asyncio.wait_for(read(), timeout=timeout))
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return IdentityProbe(unreachable=True)
    except (TimeoutError, httpx.HTTPError, ValueError):
        return IdentityProbe()


async def probe_service_identity(address: str, port: int, *, timeout: float = 2.0) -> ServiceIdentity | None:
    return (await probe_service_identity_result(address, port, timeout=timeout)).identity
