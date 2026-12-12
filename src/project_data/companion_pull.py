"""One native lifecycle owner's bounded pull of reviewed station data.

No daemon, retry loop, software update or mission activation lives here. The
caller owns the async network loop and passes immutable inputs to consumers.
Local status/readback never takes the network lock. Close this owner on its loop.
"""
from __future__ import annotations

import asyncio
import fcntl
import os
import sqlite3
import ssl
import threading
from uuid import UUID

import httpx
from pydantic import ConfigDict

from src.enrollment_endpoints import EndpointIdentity
from src.settings.identity import require_installed_identity
from src.gcs_auth_client import gcs_api_url, gcs_auth_headers
from .active_station import decode_json
from .contracts import MAX_PAYLOAD_BYTES, RevisionConflict, canonical_bytes, identifier
from .native_context import SelectedNativeContext
from .node_cache import FleetPlanProjection, NodeConfigCache, PairingMismatch
from .storage_identity import FileIdentity


FETCH_BODY_TIMEOUT_SEC = 8.0


class _InstalledIdentity(EndpointIdentity):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CompanionConfigurationPull:
    @classmethod
    async def create(cls, paths, *, identity, process_boot_id):
        """Reopen/verify potentially large assets off the caller's asyncio loop."""
        task = asyncio.create_task(asyncio.to_thread(cls, paths, identity=identity, process_boot_id=process_boot_id))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # A canceled to_thread await cannot abandon an acquired file lock.
            try:
                instance = await task
            except Exception:
                pass
            else:
                await instance.aclose()
            raise

    def __init__(self, paths, *, identity: dict, process_boot_id: str):
        self._identity = _InstalledIdentity.model_validate({
            "node_uuid": identity.get("node_uuid"), "hw_id": str(identity.get("hw_id")),
            "runtime_mode": identity.get("runtime_mode")})
        identifier(self.identity.node_uuid)
        self._require_installed_identity()
        if paths.mode != self.identity.runtime_mode:
            raise PairingMismatch("Installed runtime mode differs from the configuration storage mode")
        self.paths, self.process_boot_id = paths, identifier(process_boot_id)
        self.url = gcs_api_url("/api/v1/fleet/configuration")
        self._lock = threading.RLock()
        self._pull_lock = asyncio.Lock()
        self._pid = os.getpid()
        self._cache = None
        self._client = None
        self._closed = False
        self._conditional = None
        self._state = "awaiting_assignment"
        directory = paths.mode_root / "node"
        if directory.resolve() != directory:
            raise ValueError("Native configuration storage cannot follow symlinks")
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = directory / "pull-owner.lock"
        self._owner_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            self._owner_identity = FileIdentity.capture(lock_path, descriptor=self._owner_fd)
            try:
                fcntl.flock(self._owner_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Another native configuration owner is already running") from None
            self._cache = NodeConfigCache.open_installed(paths, device_uuid=self.identity.node_uuid,
                hw_id=int(self.identity.hw_id), runtime_mode=self.identity.runtime_mode, boot_id=self.process_boot_id)
            if self._cache is None and (paths.assets.exists() or paths.assets.is_symlink()):
                # Empty bootstrap directories are not an installed pairing;
                # received objects without their ledger require explicit restore.
                if (paths.assets.resolve() != paths.assets or not paths.assets.is_dir() or any(
                        child.name not in {"objects", ".staging"} or child.is_symlink()
                        or not child.is_dir() or any(child.iterdir()) for child in paths.assets.iterdir())):
                    raise FileNotFoundError("Native artifacts exist without their configuration ledger; restore the installed data")
            if self._cache is not None and self._cache.load_selected() is not None:
                self._state = "offline_cache"
            ca = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("CURL_CA_BUNDLE")
            verify = ssl.create_default_context(cafile=ca) if ca else True
            self._client = httpx.AsyncClient(verify=verify, follow_redirects=False,
                timeout=httpx.Timeout(5.0, connect=3.0), limits=httpx.Limits(max_connections=1, max_keepalive_connections=1))
        except BaseException:
            self._close_storage()
            raise

    @property
    def identity(self):
        return self._identity

    def _require_installed_identity(self):
        try:
            require_installed_identity(self.identity)
        except ValueError:
            raise PairingMismatch("Installed companion identity or mode changed") from None

    async def __aenter__(self):
        self._require_owner()
        return self

    async def __aexit__(self, *_):
        await self.aclose()

    def _close_storage(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                try:
                    if self._cache is not None:
                        self._cache.close()
                finally:
                    os.close(self._owner_fd)

    async def aclose(self):
        async with self._pull_lock:
            try:
                if self._client is not None:
                    await self._client.aclose()
            finally:
                self._close_storage()

    def _require_owner(self):
        if self._closed:
            raise RuntimeError("Native configuration owner is closed")
        if self._pid != os.getpid():
            raise RuntimeError("Native configuration owner belongs to another process")
        self._require_installed_identity()
        self._owner_identity.require_descriptor(self._owner_fd)
        self._owner_identity.require_current()

    def selected_context(self):
        with self._lock:
            self._require_owner()
            selected = self._cache.load_selected() if self._cache is not None else None
            return SelectedNativeContext.from_projection(selected, process_boot_id=self.process_boot_id,
                hw_id=int(self.identity.hw_id), mode=self.identity.runtime_mode) if selected else None

    def status(self):
        with self._lock:
            self._require_owner()
            native = self._cache.status() if self._cache is not None else {"selected": None, "consumers": {}}
            return {"state": self._state, "node_uuid": self.identity.node_uuid,
                    "hw_id": self.identity.hw_id, "runtime_mode": self.identity.runtime_mode,
                    "process_boot_id": self.process_boot_id, "selected": native["selected"],
                    "consumers": native["consumers"]}

    def _conditional_tag(self):
        current = self.selected_context()
        if not current or not self._conditional or (current.revision, current.digest) != self._conditional[1:]:
            self._conditional = None
        return self._conditional[0] if self._conditional else None

    async def _receive(self, response):
        if response.status_code == 304:
            tag = self._conditional_tag()
            return "unchanged" if tag and response.headers.get("ETag") == tag else "invalid_response"
        if response.status_code != 200:
            return {404: "awaiting_assignment", 401: "access_denied", 403: "access_denied",
                    409: "review_required"}.get(response.status_code,
                        "station_unavailable" if response.status_code >= 500 else "invalid_response")
        if response.headers.get("Content-Encoding", "identity").lower() != "identity":
            return "invalid_response"
        body = bytearray()
        async for chunk in response.aiter_raw():
            if len(body) + len(chunk) > MAX_PAYLOAD_BYTES:
                return "invalid_response"
            body.extend(chunk)
        try:
            value = decode_json(body)
            if (not isinstance(value, dict) or set(value) != {"intent_id", "projection", "operational_adoption"}
                    or value["operational_adoption"] is not False
                    or type(value["intent_id"]) is not str or str(UUID(value["intent_id"])) != value["intent_id"]):
                return "invalid_response"
            projection = FleetPlanProjection.model_validate(value["projection"])
            canonical_bytes(value)
        except (ValueError, UnicodeError, RecursionError, TypeError):
            return "invalid_response"
        expected_tag = f'"configuration:{value["intent_id"]}"'
        if response.headers.get("ETag") not in (None, expected_tag):
            return "invalid_response"
        # Object streaming and station package generation binding are the next
        # integration. Never create a first pairing for an incomplete bundle.
        if projection.mission_assets is not None and projection.mission_assets.assets:
            return "review_required"
        with self._lock:
            self._require_owner()
            return self._install(projection, expected_tag if response.headers.get("ETag") else None)

    def _install(self, projection, tag):
        if (projection.device_uuid, projection.hw_id, projection.runtime_mode) != (
                self.identity.node_uuid, int(self.identity.hw_id), self.identity.runtime_mode):
            return "review_required"
        if self._cache is None:
            if (self.paths.mode_root / "node/config-cache.sqlite3").exists():
                raise RuntimeError("Native configuration binding changed before first publication")
            self._cache = NodeConfigCache(self.paths, **{key: getattr(projection, key) for key in (
                "deployment_id", "project_id", "device_uuid", "incarnation", "hw_id", "runtime_mode")},
                boot_id=self.process_boot_id)
        before = self._cache.load_selected()
        if before is not None and projection.revision < before.revision:
            return "review_required"
        try:
            self._cache.stage(projection)
            self._cache.select(projection.revision, projection.digest,
                               expected_selected_revision=before.revision if before else None)
        except (PairingMismatch, RevisionConflict):
            return "review_required"
        self._conditional = (tag, projection.revision, projection.digest) if tag else None
        return "unchanged" if before is not None and before == projection else "selected"

    async def refresh(self):
        """One cancellable fetch. Local storage failures propagate, never self-repair."""
        async with self._pull_lock:
            with self._lock:
                self._require_owner()
                tag = self._conditional_tag()
                headers = gcs_auth_headers({"Accept-Encoding": "identity",
                    **({"If-None-Match": tag} if tag else {})})
                self._state = "receiving"
            try:
                async with asyncio.timeout(FETCH_BODY_TIMEOUT_SEC):
                    async with self._client.stream("GET", self.url, params=self.identity.model_dump(), headers=headers) as response:
                        state = await self._receive(response)
            except (httpx.HTTPError, TimeoutError):
                state = "station_unavailable"
            except asyncio.CancelledError:
                self._state = "interrupted"
                raise
            except (OSError, sqlite3.Error, ValueError, RuntimeError):
                self._state = "storage_error"
                raise
            with self._lock:
                self._require_owner()
                self._state = state
                return self.status()
