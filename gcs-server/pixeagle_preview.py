"""Relay one adaptive camera stream to one current station browser session."""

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

from api_routes.pixeagle import _preferences, _scope, _store, _target
from pixeagle_pairing import CameraPreviewGrant, CameraScope, https_origin
from pixeagle_preview_frames import JPEGFrames, PreviewProtocolError
from pixeagle_transport import CameraEndpoint, PixEagleNoFrames, PixEagleUnavailable, camera_jpeg_socket, read_camera_jpeg_config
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
    with _scope(deps, hw_id, origin) as (scope, service, _, configured):
        _, _, preference = _preferences(service, scope)
        if not preference or not preference["enabled"]:
            raise PreviewEnded("The current project has no approved camera")
        grant = _store(auth).preview(scope, https_port=preference.get("https_port"))
        if grant is None:
            raise PreviewEnded("Camera access requires review")
        endpoint = _target(deps, hw_id, scope, configured, grant.origin)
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


async def _receive_browser(socket, upstream, frames):
    async with asyncio.timeout(_BROWSER_START_SECONDS):
        first = frames.browser_message(await _browser_text(socket))
        await upstream.send(json.dumps(first))
    while True:
        data = frames.browser_message(await _browser_text(socket))
        async with asyncio.timeout(_WRITE_SECONDS):
            await upstream.send(json.dumps(data))


async def _send_frames(socket, upstream, frames):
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
    await socket.send_json({"type": "camera-bound", **frames.identity})
    tasks = (
        asyncio.create_task(_receive_browser(socket, upstream, frames)),
        asyncio.create_task(_send_frames(socket, upstream, frames)),
        asyncio.create_task(check_access),
    )
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def create_pixeagle_preview_router(deps):
    router = APIRouter()
    sessions = set()

    @router.websocket("/ws/camera/{hw_id}")
    async def watch_camera(socket: WebSocket, hw_id: int):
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
                authorization.endpoint, instance_id=grant.instance_id, bearer=grant.secret, ssl_context=tls,
            )
            async with camera_jpeg_socket(authorization.endpoint, bearer=grant.secret,
                                          origin=grant.origin, ssl_context=tls) as upstream:
                await _check_current(deps, socket, hw_id, authorization)
                _LOG.info("Camera preview opened for H%s by %s", hw_id, authorization.user)
                try:
                    await _relay(socket, upstream, config, _watch_access(deps, socket, hw_id, authorization))
                finally:
                    _LOG.info("Camera preview closed for H%s by %s", hw_id, authorization.user)
        except WebSocketDisconnect:
            return
        except PixEagleNoFrames:
            await _close(socket, 1013, "Camera has no live source")
        except (PixEagleUnavailable, PreviewEnded, PreviewProtocolError, ssl.SSLError):
            await _close(socket, 1008, "Camera access or source changed")
        except (ConnectionClosed, InvalidStatus) as exc:
            denied = ((isinstance(exc, ConnectionClosed) and exc.rcvd is not None and exc.rcvd.code == 1008)
                      or (isinstance(exc, InvalidStatus) and exc.response.status_code in {401, 403}))
            await _close(socket, 1008 if denied else 1013, "Camera connection ended")
        except (TimeoutError, OSError, WebSocketException):
            await _close(socket, 1013, "Camera connection was interrupted")
        finally:
            sessions.discard(authorization.session_id)

    return router


async def _close(socket, code, reason):
    try:
        async with asyncio.timeout(_WRITE_SECONDS):
            await socket.close(code=code, reason=reason)
    except (TimeoutError, RuntimeError, WebSocketDisconnect):
        pass
