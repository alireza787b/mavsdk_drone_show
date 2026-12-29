"""Forward a station-requested camera pairing operation on the enrolled companion."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import os
from pathlib import Path
import ssl
import stat
import threading
import time
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from src.enrollment_endpoints import EndpointIdentity
from src.gcs_auth_client import gcs_api_url, read_gcs_api_token
from src.pixeagle_local import CameraLocalError, decode_message, exchange
from src.project_data.station_files import open_directory
from src.settings.identity import require_installed_identity

_RECEIVER_PATH = "/api/v1/fleet/camera/receiver"
_PIXEAGLE_SETUP = Path("/etc/pixeagle")
_INSTALLER_UID = 0
_SETUP_LIMIT = 4096
_MAX_WORK_BYTES = 4608
_WORK_SECONDS = 12.0
_OPERATIONS = frozenset({"describe", "stage", "receipt", "confirm", "revoke"})


def _protected_record(directory, name):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as record:
        info = os.fstat(record.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != _INSTALLER_UID
                or info.st_mode & 0o022 or not 1 <= info.st_size <= _SETUP_LIMIT):
            raise ValueError("The camera setup record is not trusted")
        body = record.read(_SETUP_LIMIT + 1)
        if len(body) != info.st_size:
            raise ValueError("The camera setup record changed during read")
        return decode_message(body)


def _camera_instance():
    try:
        with open_directory(_PIXEAGLE_SETUP) as directory:
            info = os.fstat(directory)
            if info.st_uid != _INSTALLER_UID or info.st_mode & 0o022:
                return None
            role = _protected_record(directory, "aircraft-role.json")
            if role != {"version": 1, "role": "camera_only"} or type(role["version"]) is not int:
                return None
            record = _protected_record(directory, "instance-id.json")
            instance = record.get("instance_id")
            if (not isinstance(instance, str) or record != {"version": 1, "instance_id": instance}
                    or type(record["version"]) is not int):
                return None
            value = UUID(instance)
            if value.version == 4 and str(value) == instance:
                return instance
    except (OSError, ValueError, RecursionError):
        return None
    return None


def _https_origin(url):
    value = urlsplit(url)
    if value.scheme != "https" or not value.hostname or value.username is not None or value.password is not None:
        return None
    return value.hostname, value.port or 443


def _require_work_binding(offer, request):
    operation = request["operation"]
    if operation not in {"stage", "revoke"}:
        return
    proposal = request.get("proposal") if operation == "stage" else request
    binding = proposal.get("binding") if isinstance(proposal, dict) else None
    if not isinstance(binding, dict):
        raise ValueError("Missing local camera work binding")
    station = binding.get("station_origin")
    if not isinstance(station, str):
        raise ValueError("Invalid local camera work station")
    parsed = urlsplit(station)
    if (station != f"https://{parsed.netloc}" or _https_origin(station) != _https_origin(offer.url)
            or binding.get("node_uuid") != offer.identity.node_uuid
            or type(binding.get("hw_id")) is not int or str(binding["hw_id"]) != offer.identity.hw_id
            or binding.get("runtime_mode") != offer.identity.runtime_mode
            or binding.get("instance_id") != offer.instance):
        raise ValueError("Camera work belongs to another station, aircraft or camera")


@dataclass(frozen=True)
class _Offer:
    identity: EndpointIdentity
    url: str
    instance: str
    authorization: str = field(repr=False)


class CameraPairingNode:
    """One bounded worker started only by the authenticated heartbeat receipt."""

    def __init__(self, stop_event):
        self._stop = stop_event
        self._lock = threading.Lock()
        self._worker = None

    def prepare(self, *, heartbeat_url, report, authorization):
        if (self._stop.is_set() or report is None or not authorization
                or not authorization.startswith("Bearer ") or not authorization.removeprefix("Bearer ").strip()):
            return None
        try:
            origin = _https_origin(heartbeat_url)
            if not origin:
                return None
            url = gcs_api_url(_RECEIVER_PATH)
            if _https_origin(url) != origin:
                return None
            instance = _camera_instance()
            if instance is None:
                return None
            identity = EndpointIdentity.model_validate({
                name: report[name] for name in ("node_uuid", "hw_id", "runtime_mode")
            })
            if UUID(identity.node_uuid).int == 0:
                return None
        except (KeyError, OSError, ValueError):
            return None
        return _Offer(identity=identity, url=url, instance=instance, authorization=authorization)

    def schedule(self, offer):
        with self._lock:
            if self._stop.is_set() or (self._worker is not None and self._worker.is_alive()):
                return
            self._worker = threading.Thread(
                target=self._run, args=(offer,), name="camera-pairing", daemon=True,
            )
            self._worker.start()

    def settled(self, *, wait=False):
        with self._lock:
            worker = self._worker
        if worker is None:
            return True
        if wait and worker.is_alive():
            worker.join()
        return not worker.is_alive()

    def _current(self, offer):
        if self._stop.is_set() or _camera_instance() != offer.instance:
            return False
        if offer.url != gcs_api_url(_RECEIVER_PATH):
            return False
        token = read_gcs_api_token()
        if not token or f"Bearer {token}" != offer.authorization:
            return False
        require_installed_identity(offer.identity)
        return True

    def _run(self, offer):
        try:
            asyncio.run(self._process(offer))
        except (OSError, ValueError, RecursionError, httpx.HTTPError):
            # The station presents the result or timeout. HTTP bodies and
            # credentials are deliberately absent from companion diagnostics.
            return

    async def _process(self, offer):
        deadline = time.monotonic() + _WORK_SECONDS
        async with asyncio.timeout(_WORK_SECONDS):
            if not self._current(offer):
                return
            ca = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")
            tls = ssl.create_default_context(cafile=ca)
            headers = {"Authorization": offer.authorization, "Accept-Encoding": "identity"}
            query = offer.identity.model_dump()
            async with httpx.AsyncClient(
                verify=tls, trust_env=False, follow_redirects=False, timeout=httpx.Timeout(4.0, connect=3.0),
            ) as client:
                work = await _pending_work(client, offer.url, headers=headers, query=query)
                if work is None or not self._current(offer):
                    return
                work_id, request = work
                try:
                    _require_work_binding(offer, request)
                    result = exchange(request, deadline=deadline)
                except (CameraLocalError, ValueError):
                    result = {"error": "camera_unavailable"}
                if not self._current(offer):
                    return
                async with client.stream(
                    "POST", offer.url, params=query, headers=headers,
                    json={"work_id": work_id, "result": result},
                ) as response:
                    response.raise_for_status()


async def _pending_work(client, url, *, headers, query):
    async with client.stream("GET", url, headers=headers, params=query) as response:
        if response.status_code == 204:
            return None
        if response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity":
            raise ValueError("Invalid pending camera pairing response")
        body = bytearray()
        async for part in response.aiter_raw():
            if len(body) + len(part) > _MAX_WORK_BYTES:
                raise ValueError("Pending camera pairing response is too large")
            body.extend(part)
    payload = decode_message(body)
    if set(payload) != {"work_id", "request"}:
        raise ValueError("Invalid pending camera pairing envelope")
    work_id, request = payload["work_id"], payload["request"]
    parsed_id = UUID(work_id) if isinstance(work_id, str) else None
    if parsed_id is None or str(parsed_id) != work_id or parsed_id.int == 0:
        raise ValueError("Invalid camera pairing work ID")
    if (not isinstance(request, dict) or type(request.get("version")) is not int
            or request["version"] != 1 or not isinstance(request.get("operation"), str)
            or request["operation"] not in _OPERATIONS):
        raise ValueError("Unsupported local camera pairing request")
    return work_id, request
