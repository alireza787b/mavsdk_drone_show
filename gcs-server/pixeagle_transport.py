"""HTTPS client for the fixed, read-only PixEagle camera context."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from ipaddress import ip_address
import socket
import ssl
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, UUID4

from src.network_address import host_address
from src.project_data.active_station import decode_json


_CONTEXT_PATH = "/pixeagle-api/api/v1/integration/context"
_MAX_CONTEXT_BYTES = 16_384
_TIMEOUT = 5.0
_CAPABILITY = "camera.preview.v1"


class PixEagleUnavailable(ValueError):
    """The reviewed camera endpoint could not be verified."""


@dataclass(frozen=True)
class CameraEndpoint:
    host: str
    port: int
    addresses: tuple[str, ...]

    def __post_init__(self):
        object.__setattr__(self, "host", host_address(self.host))
        if type(self.port) is not int or not 1 <= self.port <= 65535:
            raise ValueError("Invalid reviewed PixEagle HTTPS port")
        addresses = tuple(dict.fromkeys(str(ip_address(address)) for address in self.addresses))
        if not addresses:
            raise ValueError("PixEagle requires a reviewed companion address")
        object.__setattr__(self, "addresses", addresses)

    @property
    def authority(self):
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == 443 else f"{host}:{self.port}"

    async def resolve(self):
        results = await asyncio.get_running_loop().getaddrinfo(
            self.host, self.port, type=socket.SOCK_STREAM,
        )
        observed = {str(ip_address(result[4][0])) for result in results}
        if not observed or not observed.issubset(self.addresses):
            raise PixEagleUnavailable("PixEagle address changed. Review the device.")
        return next(address for address in self.addresses if address in observed)


class CameraContext(BaseModel):
    """Data visible to the video credential on the accompanied installation."""

    model_config = ConfigDict(extra="forbid")

    instance_id: UUID4
    runtime_id: UUID4
    capability: str = Field(max_length=32)


def _verified_tls(context):
    tls = context if context is not None else ssl.create_default_context()
    if not tls.check_hostname or tls.verify_mode != ssl.CERT_REQUIRED:
        raise ValueError("PixEagle requires certificate and hostname verification")
    return tls


async def verify_camera_endpoint(endpoint: CameraEndpoint, *, ssl_context: ssl.SSLContext | None = None):
    """Confirm the published origin before offering it as an administrator link."""
    tls = _verified_tls(ssl_context)
    try:
        async with asyncio.timeout(_TIMEOUT):
            address = await endpoint.resolve()
            _, stream = await asyncio.open_connection(address, endpoint.port, ssl=tls, server_hostname=endpoint.host)
            stream.close()
            await stream.wait_closed()
    except (TimeoutError, OSError):
        raise PixEagleUnavailable("Could not verify the PixEagle HTTPS service") from None


async def read_camera_context(endpoint: CameraEndpoint, *, instance_id: UUID, bearer: str,
                              ssl_context: ssl.SSLContext | None = None) -> CameraContext:
    """Dial a reviewed IP, verify the approved hostname and read one bounded response."""
    tls = _verified_tls(ssl_context)
    try:
        async with asyncio.timeout(_TIMEOUT):
            address = await endpoint.resolve()
            client_url = httpx.URL(scheme="https", host=address, port=endpoint.port, path=_CONTEXT_PATH)
            async with httpx.AsyncClient(
                verify=tls, timeout=_TIMEOUT, trust_env=False, follow_redirects=False,
            ) as client:
                headers = {
                    "Host": endpoint.authority, "Authorization": f"Bearer {bearer}",
                    "Accept": "application/json", "Accept-Encoding": "identity",
                }
                async with client.stream(
                    "GET", client_url, headers=headers, extensions={"sni_hostname": endpoint.host},
                ) as response:
                    if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                        raise PixEagleUnavailable("PixEagle did not accept the preview credential")
                    payload = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(payload) + len(chunk) > _MAX_CONTEXT_BYTES:
                            raise PixEagleUnavailable("PixEagle context exceeds the response limit")
                        payload.extend(chunk)
            context = CameraContext.model_validate(decode_json(payload.decode("utf-8")))
    except PixEagleUnavailable:
        raise
    except (TimeoutError, OSError, httpx.HTTPError, ValueError):
        raise PixEagleUnavailable("Could not verify the PixEagle HTTPS service") from None
    if context.instance_id != instance_id or context.capability != _CAPABILITY:
        raise PixEagleUnavailable("PixEagle identity or preview capability changed. Review the device.")
    return context
