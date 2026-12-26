"""Offer one verified camera preview to a current station browser session."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
import os
import ssl

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from api_routes.pixeagle import active_camera
from pixeagle_pairing import CameraPreviewGrant, CameraScope, https_origin
from pixeagle_preview_frames import JPEGFrames, PreviewProtocolError
from pixeagle_signaling import CameraRTCFallback, CameraRTCUnavailable, CameraSignaling
from pixeagle_transport import (
    CameraEndpoint, PixEagleNoFrames, PixEagleUnavailable, camera_preview_socket, read_camera_jpeg_config,
)
from src.security.auth import SESSION_COOKIE_NAME, build_auth_service


_LOG = logging.getLogger(__name__)
_CHECK_SECONDS = 0.5
_BROWSER_START_SECONDS = 3.0
_WRITE_SECONDS = 1.0


class PreviewEnded(ValueError):
    """The browser or paired camera authorization is no longer current."""


@dataclass(frozen=True)
class PreviewAuthorization:
    scope: CameraScope
    endpoint: CameraEndpoint
    grant: CameraPreviewGrant
    user: str
    account_id: str
    session_id: str


def _authorize(deps, socket, hw_id):
    auth = build_auth_service()
    if (socket.url.scheme != "wss" or socket.query_params or socket.headers.get("authorization")
            or not auth.settings.dashboard_auth_enabled or not auth.settings.secure_cookies
            or not auth.settings.csrf_enabled):
        raise PreviewEnded("A secure station session is required")
    origin = f"https://{socket.url.netloc}"
    https_origin(origin)
    if socket.headers.get("origin") != origin:
        raise PreviewEnded("Browser origin is not approved")
    context = auth.verify_session(socket.cookies.get(SESSION_COOKIE_NAME), require_storage=True)
    if not context or not context.get("account_id") or context["user"]["force_password_change"]:
        raise PreviewEnded("A current station session is required")
    scope, grant, endpoint = active_camera(deps, auth, hw_id, origin)
    return PreviewAuthorization(scope, endpoint, grant, context["username"], context["account_id"], context["sid"])


async def _check_current(deps, socket, hw_id, expected):
    try:
        current = await run_in_threadpool(_authorize, deps, socket, hw_id)
    except (HTTPException, OSError, ValueError):
        raise PreviewEnded("Camera access ended") from None
    if current != expected:
        raise PreviewEnded("Camera access changed")


async def _watch_access(deps, socket, hw_id, authorization):
    while True:
        await asyncio.sleep(_CHECK_SECONDS)
        await _check_current(deps, socket, hw_id, authorization)


async def _receive_browser(socket, upstream, parse):
    async with asyncio.timeout(_BROWSER_START_SECONDS):
        first = parse(await _browser_text(socket))
        await upstream.send(json.dumps(first))
    while True:
        data = parse(await _browser_text(socket))
        async with asyncio.timeout(_WRITE_SECONDS):
            await upstream.send(json.dumps(data))


async def _send_frames(socket, upstream, frames):
    await socket.send_json({"type": "camera-bound", **frames.identity})
    while True:
        async with asyncio.timeout(4):
            message = await upstream.recv()
            picture = await upstream.recv()
        data = frames.camera_frame(message, picture)
        if data is not None:
            async with asyncio.timeout(_WRITE_SECONDS):
                await socket.send_json(data)
                await socket.send_bytes(picture)


async def _browser_text(socket):
    message = await socket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message["code"])
    return message.get("text")


async def _relay(socket, upstream, config, check_access):
    frames = JPEGFrames(config)
    await _run_relay(check_access, _receive_browser(socket, upstream, frames.browser_message),
                     _send_frames(socket, upstream, frames))


async def _send_signaling(socket, upstream, signaling):
    while True:
        try:
            message = await upstream.recv()
        except ConnectionClosed as exc:
            if exc.rcvd is not None and exc.rcvd.code == 1013:
                raise CameraRTCUnavailable("PixEagle could not provide direct delivery") from None
            raise
        data = signaling.camera(message)
        if data is not None:
            async with asyncio.timeout(_WRITE_SECONDS):
                await socket.send_json(data)


async def _run_relay(*workers):
    tasks = [asyncio.create_task(worker) for worker in workers]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            if task in done:
                task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def create_pixeagle_preview_router(deps):
    router = APIRouter()
    sessions = set()

    async def watch_camera(socket, hw_id, *, rtc):
        try:
            authorization = await run_in_threadpool(_authorize, deps, socket, hw_id)
        except (HTTPException, OSError, ValueError):
            await socket.close(code=1008, reason="Camera access requires review")
            return

        grant = authorization.grant
        ca = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")
        if authorization.session_id in sessions:
            await socket.close(code=1013, reason="This browser has an open camera")
            return
        sessions.add(authorization.session_id)
        try:
            await socket.accept()
            tls = ssl.create_default_context(cafile=ca) if ca else None
            config = await read_camera_jpeg_config(
                authorization.endpoint, instance_id=grant.instance_id, bearer=grant.secret, ssl_context=tls, rtc=rtc,
            )
            if rtc:
                await _check_current(deps, socket, hw_id, authorization)
                await socket.send_json({"type": "camera-bound", **config.frame_identity(), "rtc_codecs": config.rtc_codecs})
                if not config.rtc_codecs:
                    raise CameraRTCUnavailable("Direct delivery is unavailable on this camera")
            async with camera_preview_socket(authorization.endpoint, bearer=grant.secret,
                                             origin=grant.origin, ssl_context=tls, rtc=rtc) as upstream:
                await _check_current(deps, socket, hw_id, authorization)
                _LOG.info("Camera preview opened for H%s by %s", hw_id, authorization.user)
                try:
                    if rtc:
                        signaling = CameraSignaling(config, authorization.endpoint.addresses)
                        await _run_relay(_watch_access(deps, socket, hw_id, authorization),
                                         _send_signaling(socket, upstream, signaling),
                                         _receive_browser(socket, upstream, signaling.browser))
                    else:
                        await _relay(socket, upstream, config, _watch_access(deps, socket, hw_id, authorization))
                finally:
                    _LOG.info("Camera preview closed for H%s by %s", hw_id, authorization.user)
        except WebSocketDisconnect:
            return
        except CameraRTCUnavailable as unavailable:
            browser_switch = isinstance(unavailable, CameraRTCFallback)
            try:
                await _check_current(deps, socket, hw_id, authorization)
                if browser_switch:
                    current_source = await read_camera_jpeg_config(
                        authorization.endpoint, instance_id=grant.instance_id, bearer=grant.secret, ssl_context=tls,
                    )
                    if current_source.frame_identity() != config.frame_identity():
                        raise PreviewEnded("Camera source changed")
                    await _check_current(deps, socket, hw_id, authorization)
            except (PreviewEnded, PixEagleUnavailable):
                closure = (1008, "Camera access changed")
            else:
                closure = (1013, "Switch to adaptive JPEG" if browser_switch else "Direct camera delivery unavailable")
        except PixEagleNoFrames:
            closure = (1013, "Camera has no live source")
        except (PixEagleUnavailable, PreviewEnded, PreviewProtocolError, ssl.SSLError):
            closure = (1008, "Camera access or source changed")
        except (ConnectionClosed, InvalidStatus) as exc:
            denied = (rtc or (isinstance(exc, ConnectionClosed) and exc.rcvd is not None and exc.rcvd.code == 1008)
                      or (isinstance(exc, InvalidStatus) and exc.response.status_code in {401, 403}))
            closure = (1008 if denied else 1013, "Camera connection ended")
        except (TimeoutError, OSError, WebSocketException):
            closure = (1008 if rtc else 1013, "Camera connection was interrupted")
        else:
            return
        finally:
            sessions.discard(authorization.session_id)
        await _close(socket, *closure)

    @router.websocket("/ws/camera/{hw_id}")
    async def watch_jpeg(socket: WebSocket, hw_id: int):
        await watch_camera(socket, hw_id, rtc=False)

    @router.websocket("/ws/camera/{hw_id}/rtc")
    async def watch_rtc(socket: WebSocket, hw_id: int):
        await watch_camera(socket, hw_id, rtc=True)

    return router


async def _close(socket, code, reason):
    try:
        async with asyncio.timeout(_WRITE_SECONDS):
            await socket.close(code=code, reason=reason)
    except (TimeoutError, RuntimeError, WebSocketDisconnect):
        pass
