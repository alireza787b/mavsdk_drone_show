"""HTTPS client for the fixed, read-only PixEagle camera context."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from ipaddress import ip_address
import logging
import socket
import ssl
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field, UUID4

from pixeagle_pairing import CAMERA_SIGN_IN
from src.network_address import host_address
from src.project_data.active_station import decode_json
from pixeagle_preview_frames import CameraJPEGConfig, MAX_JPEG_BYTES


_CONTEXT_PATH = "/pixeagle-api/api/v1/integration/context"
_CLIENT_CONFIG_PATH = "/pixeagle-api/api/v1/streams/client-config"
_JPEG_SOCKET_PATH = "/pixeagle-api/ws/video_feed"
_RTC_SOCKET_PATH = "/pixeagle-api/ws/webrtc_signaling"
_MAX_CONTEXT_BYTES = 16_384
_TIMEOUT = 5.0
_CAPABILITY = "camera.preview.v1"


class PixEagleUnavailable(ValueError):
    """The reviewed camera endpoint could not be verified."""


class PixEagleNoFrames(PixEagleUnavailable):
    """Verified PixEagle has no live source available."""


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
    """Verify the published origin and check its optional browser sign-in support."""
    tls = _verified_tls(ssl_context)
    try:
        async with asyncio.timeout(_TIMEOUT):
            address = await endpoint.resolve()
            _, stream = await asyncio.open_connection(address, endpoint.port, ssl=tls, server_hostname=endpoint.host)
            stream.close()
            await stream.wait_closed()
    except (TimeoutError, OSError):
        raise PixEagleUnavailable("Could not verify the PixEagle HTTPS service") from None
    return await camera_supports_sign_in(endpoint, ssl_context=tls, address=address)


async def camera_supports_sign_in(endpoint, *, ssl_context=None, address=None):
    tls = _verified_tls(ssl_context)
    try:
        async with asyncio.timeout(2):
            address = address or await endpoint.resolve()
            address_url = httpx.URL(scheme="https", host=address, port=endpoint.port, path=CAMERA_SIGN_IN)
            async with httpx.AsyncClient(verify=tls, timeout=2, trust_env=False, follow_redirects=False) as client:
                result = await client.request("HEAD", address_url, headers={"Host": endpoint.authority},
                                              extensions={"sni_hostname": endpoint.host})
        return result.status_code == 204 and result.headers.get("X-PixEagle-Sign-In") == "1"
    except (TimeoutError, OSError, httpx.HTTPError):
        return False


async def _read_json(endpoint, path, *, bearer, ssl_context, rtc=False):
    tls = _verified_tls(ssl_context)
    try:
        async with asyncio.timeout(_TIMEOUT):
            address = await endpoint.resolve()
            client_url = httpx.URL(scheme="https", host=address, port=endpoint.port, path=path)
            async with httpx.AsyncClient(
                verify=tls, timeout=_TIMEOUT, trust_env=False, follow_redirects=False,
            ) as client:
                headers = {
                    "Host": endpoint.authority, "Authorization": f"Bearer {bearer}",
                    "Accept": "application/json", "Accept-Encoding": "identity",
                }
                if rtc:
                    headers["X-PixEagle-Preview-RTC"] = "1"
                if path == _CLIENT_CONFIG_PATH:
                    headers["X-PixEagle-Preview-Source"] = "1"
                async with client.stream(
                    "GET", client_url, headers=headers, extensions={"sni_hostname": endpoint.host},
                ) as response:
                    if path == _CLIENT_CONFIG_PATH and response.status_code == 409:
                        raise PixEagleNoFrames("No live camera source is available")
                    if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
                        raise PixEagleUnavailable("PixEagle did not accept the preview credential")
                    payload = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(payload) + len(chunk) > _MAX_CONTEXT_BYTES:
                            raise PixEagleUnavailable("PixEagle context exceeds the response limit")
                        payload.extend(chunk)
            return decode_json(payload.decode("utf-8"))
    except PixEagleUnavailable:
        raise
    except (TimeoutError, OSError, httpx.HTTPError, ValueError, RecursionError):
        raise PixEagleUnavailable("Could not verify the PixEagle HTTPS service") from None


async def read_camera_context(endpoint: CameraEndpoint, *, instance_id: UUID, bearer: str,
                              ssl_context: ssl.SSLContext | None = None) -> CameraContext:
    """Dial a reviewed IP, verify the approved hostname and read one bounded response."""
    data = await _read_json(endpoint, _CONTEXT_PATH, bearer=bearer, ssl_context=ssl_context)
    try:
        context = CameraContext.model_validate(data)
    except ValueError:
        raise PixEagleUnavailable("PixEagle context did not match its contract") from None
    if context.instance_id != instance_id or context.capability != _CAPABILITY:
        raise PixEagleUnavailable("PixEagle identity or preview capability changed. Review the device.")
    return context


async def read_camera_jpeg_config(endpoint, *, instance_id, bearer, ssl_context=None, rtc=False):
    data = await _read_json(endpoint, _CLIENT_CONFIG_PATH, bearer=bearer, ssl_context=ssl_context, rtc=rtc)
    try:
        config = CameraJPEGConfig.model_validate(data)
    except ValueError:
        raise PixEagleUnavailable("PixEagle video identity could not be verified") from None
    if config.instance_id != instance_id:
        raise PixEagleUnavailable("PixEagle instance changed")
    return config


@asynccontextmanager
async def camera_preview_socket(endpoint, *, bearer, origin, ssl_context=None, rtc=False):
    """Use a preconnected socket so no redirect can carry the preview credential."""
    from websockets.asyncio.client import connect

    tls = _verified_tls(ssl_context)
    async with asyncio.timeout(_TIMEOUT):
        address = await endpoint.resolve()
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        connection = socket.socket(family, socket.SOCK_STREAM)
        connection.setblocking(False)
        try:
            await asyncio.get_running_loop().sock_connect(connection, (address, endpoint.port))
        except BaseException:
            connection.close()
            raise

    logger = logging.Logger("pixeagle-preview")
    logger.disabled = True
    path = _RTC_SOCKET_PATH if rtc else _JPEG_SOCKET_PATH
    try:
        async with AsyncExitStack() as stack:
            try:
                upstream = await stack.enter_async_context(connect(
                    f"wss://{endpoint.authority}{path}",
                    sock=connection, ssl=tls, server_hostname=endpoint.host, proxy=None,
                    origin=origin, additional_headers={"Authorization": f"Bearer {bearer}"},
                    compression=None, open_timeout=_TIMEOUT, ping_interval=5, ping_timeout=5,
                    close_timeout=1, max_size=32_768 if rtc else MAX_JPEG_BYTES, max_queue=1, logger=logger,
                ))
            except ValueError:
                raise PixEagleUnavailable("Camera socket did not match the reviewed endpoint") from None
            yield upstream
    finally:
        connection.close()
