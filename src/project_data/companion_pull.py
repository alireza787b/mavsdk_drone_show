"""One native lifecycle owner's bounded pull of reviewed station data.

No daemon, retry loop, software update or mission activation lives here. The
caller owns the async network loop and passes immutable inputs to consumers.
Local status/readback never takes the network lock. Close this owner on its loop.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
import os
import sqlite3
import ssl
import threading
import tempfile
from pathlib import Path
from uuid import UUID

import httpx
from pydantic import ConfigDict

from src.enrollment_endpoints import EndpointIdentity
from src.settings.identity import require_installed_identity
from src.gcs_auth_client import gcs_api_url, gcs_auth_headers
from .active_station import decode_json
from .assets import AssetStore, AssetCorruptionError
from .contracts import MAX_PAYLOAD_BYTES, RevisionConflict, canonical_bytes, identifier
from .native_admission import NativeWorkAdmission
from .native_context import SelectedNativeContext
from .node_cache import FleetPlanProjection, NodeConfigCache, PairingMismatch, require_empty_unpaired_assets
from .pull_owner_lock import inherited_pull_owner_fd, open_pull_owner


FETCH_BODY_TIMEOUT_SEC = 8.0
FETCH_OBJECT_TIMEOUT_SEC = 120.0


@dataclass(frozen=True)
class _ReceivedConfiguration:
    projection: FleetPlanProjection
    intent_id: str
    tag: str | None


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
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            try:
                instance = task.result()
            except Exception:
                pass
            else:
                closing = asyncio.create_task(instance.aclose())
                while not closing.done():
                    try:
                        await asyncio.shield(closing)
                    except asyncio.CancelledError:
                        continue
                closing.result()
            raise

    def __init__(self, paths, *, identity: dict, process_boot_id: str):
        self._lock = threading.RLock()
        self._cache = None
        self._client = None
        self._closed = False
        self._owner_fd = inherited_pull_owner_fd(consume=True)
        try:
            self._identity = _InstalledIdentity.model_validate({
                "node_uuid": identity.get("node_uuid"), "hw_id": str(identity.get("hw_id")),
                "runtime_mode": identity.get("runtime_mode")})
            identifier(self.identity.node_uuid)
            self._require_installed_identity()
            if paths.mode != self.identity.runtime_mode:
                raise PairingMismatch("Installed runtime mode differs from the configuration storage mode")
            self.paths, self.process_boot_id = paths, identifier(process_boot_id)
            self.admission = NativeWorkAdmission(self.process_boot_id)
            self.url = gcs_api_url("/api/v1/fleet/configuration")
            self.object_url = self.url + '/object'
            self._pull_lock = asyncio.Lock()
            self._pid = os.getpid()
            self._conditional = None
            self._desired = None
            self._interrupted = threading.Event()
            self._state = "awaiting_assignment"
            directory = paths.mode_root / "node"
            if directory.resolve() != directory:
                raise ValueError("Native configuration storage cannot follow symlinks")
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock_path = directory / "pull-owner.lock"
            try:
                self._owner_fd, self._owner_identity = open_pull_owner(lock_path, inherited_fd=self._owner_fd)
            except BlockingIOError:
                raise RuntimeError("Another native configuration owner is already running") from None
            self._cache = NodeConfigCache.open_installed(paths, device_uuid=self.identity.node_uuid,
                hw_id=int(self.identity.hw_id), runtime_mode=self.identity.runtime_mode, boot_id=self.process_boot_id)
            if self._cache is None:
                require_empty_unpaired_assets(paths)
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
                    if self._owner_fd is not None:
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

    def preflight_handover(self, candidate):
        with self._lock:
            self._require_owner()
            cache = self._cache
        selected = cache.verify_selected_assets() if cache is not None else None
        with self._lock:
            self._require_owner()
            if selected is None or (selected.revision, selected.digest) != (candidate.revision, candidate.digest):
                return None
            return os.dup(self._owner_fd)

    def record_handover(self, candidate):
        with self._lock:
            self._require_owner()
            return self._cache.record_handover(candidate.revision, candidate.digest)

    def incomplete_handover(self):
        with self._lock:
            self._require_owner()
            return self._cache.incomplete_handover() if self._cache is not None else None

    def status(self):
        with self._lock:
            self._require_owner()
            native = self._cache.status() if self._cache is not None else {
                "selected": None, "last_working": None, "consumers": {}}
            return {"state": self._state, "node_uuid": self.identity.node_uuid,
                    "hw_id": self.identity.hw_id, "runtime_mode": self.identity.runtime_mode,
                    "process_boot_id": self.process_boot_id, "selected": native["selected"],
                    "desired": deepcopy(self._desired),
                    "scope": ({key: native[key] for key in ("deployment_id", "project_id", "incarnation")}
                              if self._cache is not None else None),
                    "last_working": native["last_working"], "consumers": native["consumers"]}

    def record_running(self, context, *, verified_consumers=(), previous_formation=None):
        with self._lock:
            self._require_owner()
            if self._cache is None:
                raise ValueError("Native start requires a verified cache")
            receipt = self._cache.record_running(context.revision, context.digest, boot_id=context.process_boot_id,
                                                 verified_consumers=verified_consumers,
                                                 previous_formation=previous_formation)
            return {key: receipt[key] for key in ("revision", "digest", "boot_id")}

    def last_working_context(self):
        with self._lock:
            self._require_owner()
            projection = self._cache.load_last_working() if self._cache is not None else None
            if projection is None:
                return None
            return SelectedNativeContext.from_projection(projection, process_boot_id=self.process_boot_id,
                hw_id=int(self.identity.hw_id), mode=self.identity.runtime_mode)

    def _conditional_tag(self):
        current = self.selected_context()
        if not current or not self._conditional or (current.revision, current.digest) != self._conditional[1:]:
            self._conditional = None
        return self._conditional[0] if self._conditional else None

    def _require_transfer(self):
        self._require_owner()
        if self._interrupted.is_set():
            raise InterruptedError('Native configuration transfer was interrupted')

    async def _storage(self, operation, *args, **kwargs):
        """Finish canceled file work before closing handles or releasing this owner."""
        task = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            self._interrupted.set()
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not task.cancelled():
                task.exception()
            raise

    def _verify_selected(self):
        self._require_transfer()
        selected = self._cache.verify_selected_assets() if self._cache is not None else None
        self._require_transfer()
        return selected

    def _existing_object(self, descriptor):
        self._require_transfer()
        if self._cache is None:
            return False
        try:
            self._cache.assets.verify(descriptor.sha256, expected_size=descriptor.size_bytes)
            return True
        except FileNotFoundError:
            return False

    @staticmethod
    def _http_state(status):
        return {404: 'awaiting_assignment', 401: 'access_denied', 403: 'access_denied',
                409: 'review_required'}.get(status,
                    'station_unavailable' if status >= 500 else 'invalid_response')

    async def _receive(self, response):
        if response.status_code == 304:
            tag = self._conditional_tag()
            return "unchanged" if tag and response.headers.get("ETag") == tag else "invalid_response"
        if response.status_code != 200:
            return self._http_state(response.status_code)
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
        return _ReceivedConfiguration(projection, value['intent_id'],
            expected_tag if response.headers.get('ETag') else None)

    async def _download_objects(self, received, pending, directory):
        manifest = received.projection.mission_assets
        done = set()
        for descriptor in manifest.assets.values() if manifest else ():
            if descriptor.sha256 in done:
                continue
            done.add(descriptor.sha256)
            if await self._storage(self._existing_object, descriptor):
                continue
            self._require_transfer()
            headers = gcs_auth_headers({'Accept-Encoding': 'identity'})
            params = {**self.identity.model_dump(), 'intent_id': received.intent_id, 'sha256': descriptor.sha256}
            path = Path(directory) / descriptor.sha256
            async with asyncio.timeout(FETCH_OBJECT_TIMEOUT_SEC):
                async with self._client.stream('GET', self.object_url, params=params, headers=headers) as response:
                    if response.status_code != 200:
                        return self._http_state(response.status_code)
                    if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                        return 'invalid_response'
                    length = response.headers.get('Content-Length')
                    if length is not None and length != str(descriptor.size_bytes):
                        return 'invalid_response'
                    size = 0
                    with path.open('xb') as stream:
                        async for chunk in response.aiter_raw(chunk_size=1024 * 1024):
                            self._require_transfer()
                            size += len(chunk)
                            if size > descriptor.size_bytes:
                                return 'invalid_response'
                            await self._storage(stream.write, chunk)
                    if size != descriptor.size_bytes:
                        return 'invalid_response'
            try:
                with path.open('rb') as stream:
                    await self._storage(pending.put, stream, max_bytes=descriptor.size_bytes,
                                        expected_sha256=descriptor.sha256)
            except AssetCorruptionError:
                return 'invalid_response'
            path.unlink()
        return None

    async def _apply_received(self, received):
        projection = received.projection
        with self._lock:
            self._require_transfer()
            if (projection.device_uuid, projection.hw_id, projection.runtime_mode) != (
                    self.identity.node_uuid, int(self.identity.hw_id), self.identity.runtime_mode):
                return 'review_required'
            if self._cache is not None:
                try:
                    self._cache._check_scope(projection.model_dump())
                except PairingMismatch:
                    return 'review_required'
                current = self._cache.load_selected()
                if current is not None and projection.revision < current.revision:
                    return 'review_required'
        with tempfile.TemporaryDirectory(dir=self.paths.mode_root / 'node', prefix='.mission-') as directory:
            pending = await self._storage(AssetStore, Path(directory) / 'assets')
            self._state = 'receiving_assets'
            failure = await self._download_objects(received, pending, directory)
            if failure is not None:
                return failure
            return await self._storage(self._install, projection, received.tag, pending)

    def _install(self, projection, tag, pending):
        self._require_transfer()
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
            manifest = projection.mission_assets
            for descriptor in manifest.assets.values() if manifest else ():
                self._require_transfer()
                if not self._existing_object(descriptor):
                    with pending.open(descriptor.sha256, expected_size=descriptor.size_bytes) as stream:
                        self._cache.assets.put(stream, max_bytes=descriptor.size_bytes,
                                               expected_sha256=descriptor.sha256)
            self._cache.stage(projection, require_current=self._require_transfer)
            self._cache.select(projection.revision, projection.digest,
                               expected_selected_revision=before.revision if before else None,
                               require_current=self._require_transfer)
        except (PairingMismatch, RevisionConflict):
            return "review_required"
        self._conditional = (tag, projection.revision, projection.digest) if tag else None
        return "unchanged" if before is not None and before == projection else "selected"

    async def refresh(self, *, expected_intent_id=None):
        """Register a fetch before selection, optionally requiring a reviewed intent."""
        if not self.admission.begin():
            return self.status()
        result = None
        try:
            result = await self._refresh(expected_intent_id=expected_intent_id)
            return result
        finally:
            self.admission.finish_pull(result)

    def _advertised(self, projection):
        if (projection.device_uuid, projection.hw_id, projection.runtime_mode) != (
                self.identity.node_uuid, int(self.identity.hw_id), self.identity.runtime_mode):
            return None
        return {"revision": projection.revision, "digest": projection.digest,
                "scope": {key: getattr(projection, key) for key in ("deployment_id", "project_id", "incarnation")}}

    async def _refresh(self, *, expected_intent_id=None):
        async with self._pull_lock:
            with self._lock:
                self._require_owner()
                self._interrupted = threading.Event()
                tag = self._conditional_tag()
                if expected_intent_id is not None and tag != f'"configuration:{expected_intent_id}"':
                    self._conditional = None
                    tag = None
                headers = gcs_auth_headers({"Accept-Encoding": "identity",
                    **({"If-None-Match": tag} if tag else {})})
                self._state = "receiving"
            advertised = None
            try:
                async with asyncio.timeout(FETCH_BODY_TIMEOUT_SEC):
                    async with self._client.stream("GET", self.url, params=self.identity.model_dump(), headers=headers) as response:
                        state = await self._receive(response)
                if isinstance(state, _ReceivedConfiguration):
                    advertised = self._advertised(state.projection)
                    if expected_intent_id is not None and state.intent_id != expected_intent_id:
                        state = 'review_required'
                    else:
                        state = await self._apply_received(state)
                elif state == 'unchanged':
                    verified = await self._storage(self._verify_selected)
                    with self._lock:
                        if not self._conditional_tag() or verified is None or (
                                verified.revision, verified.digest) != self._conditional[1:]:
                            state = 'invalid_response'
                        else:
                            advertised = self._advertised(verified)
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
                self._desired = advertised
                return self.status()
