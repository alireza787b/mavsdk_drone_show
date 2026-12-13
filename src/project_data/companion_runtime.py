"""One managed startup lifecycle for presence and selected configuration.

The caller supplies its existing asyncio loop and polling cadence. Storage
selection does not replace running consumers. Full service activation belongs
to the coordinator once remaining executor/assets acceptance is complete.
"""
from __future__ import annotations

import asyncio
import math
import threading

from src.drone_config import DroneConfig
from src.heartbeat_sender import HeartbeatSender
from .companion_announce import ManagedSITLAnnounce
from .companion_pull import CompanionConfigurationPull


class CompanionRuntime:
    def __init__(self, paths, *, identity, process_boot_id, stop=None, command_history=None):
        self.paths = paths
        self.command_history = command_history
        self._lock = threading.RLock()
        self._close_lock = asyncio.Lock()
        self._close_task = None
        self._updated = asyncio.Event()
        self._stop = stop
        self._entered = False
        self._closed = False
        self._configuration = None
        self._native_configuration = None
        self.native_shutdown_verified = False
        self._native_lifecycle = {'state': 'awaiting_configuration'}
        self.drones = {}
        self._inputs = (paths, dict(identity), process_boot_id)
        self._pull = None
        self.heartbeat = None
        self._poll_task = None
        self._announcement = ManagedSITLAnnounce.from_environment(identity)
        self._handover_probe = None
        self._handover_request = None
        self._handover_requested = False

    async def __aenter__(self):
        with self._lock:
            if self._entered or self._closed:
                raise RuntimeError("Managed runtime cannot be reentered")
            self._entered = True
        try:
            paths, identity, process_boot_id = self._inputs
            self._pull = await CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=process_boot_id)
            if self._stop is not None and self._stop.is_set():
                return self
            self.heartbeat = HeartbeatSender(identity=self._pull.identity.model_dump())
            self.heartbeat.set_native_lifecycle(self._native_lifecycle)
            self.heartbeat.start()
        except BaseException:
            await self.aclose()
            raise
        return self

    def _require_active(self):
        if not self._entered or self._closed:
            raise RuntimeError("Managed runtime is not active")
        self._pull.status()  # Also fences a replaced store/process owner.

    async def refresh(self):
        with self._lock:
            self._require_active()
        await self._pull.refresh()
        self._updated.set()
        return self.status()

    async def wait_configuration(self):
        """Use cached inputs first, then wait on the existing poll owner's updates."""
        while True:
            config = self.configuration()
            if config is not None:
                return config
            await self._updated.wait()
            self._updated.clear()

    def configuration(self):
        """Construct once from a verified selection; no operational-ready claim."""
        with self._lock:
            self._require_active()
            if self._configuration is not None:
                return self._configuration
            context = self._pull.selected_context()
            if context is None:
                return None
            config = DroneConfig(self.drones, hw_id=context.hw_id, native_context=context)
            self._configuration = config
            return config

    def native_started(self, config):
        """Publish the selected configuration only after native startup succeeds."""
        with self._lock:
            self._require_active()
            if self._configuration is None:
                raise RuntimeError("Native startup requires a constructed configuration")
            if config is not self._configuration:
                raise ValueError("Native startup configuration is different from the selected configuration")
            if self._native_configuration is None:
                snapshot = {'state': 'active', 'generation': self._inputs[2]}
                self.heartbeat.install_configuration(config, lifecycle=snapshot)
                self._native_lifecycle = snapshot
                self._native_configuration = config
            elif self._native_configuration is not config:
                raise ValueError("Native startup was already bound to another configuration")
            return config

    def set_native_lifecycle(self, state, *, generation=None, reason=None):
        if state not in {'awaiting_configuration', 'starting', 'active', 'draining', 'recovery_required', 'stopped'}:
            raise ValueError('Unknown native lifecycle state')
        with self._lock:
            snapshot = {'state': state}
            if generation is not None:
                snapshot['generation'] = str(generation)[:64]
            if reason is not None:
                snapshot['reason'] = str(reason)[:160]
            self._native_lifecycle = snapshot
            if self.heartbeat is not None:
                self.heartbeat.set_native_lifecycle(snapshot)

    def native_drained(self, config, *, spawned_children):
        """Only a completed no-child teardown currently proves complete coverage."""
        with self._lock:
            if config is not self._configuration or self._native_configuration is not None:
                raise ValueError('Native resources have not withdrawn their configuration')
            self.native_shutdown_verified = not spawned_children

    def native_stopped(self, config):
        """Return to installed-identity presence before native resources drain."""
        with self._lock:
            if config is not self._configuration:
                raise ValueError("Native stop configuration is different from the constructed configuration")
            snapshot = {'state': 'draining', 'generation': self._inputs[2]}
            self.heartbeat.clear_configuration(config, lifecycle=snapshot)
            self._native_lifecycle = snapshot
            self._native_configuration = None

    def status(self):
        with self._lock:
            self._require_active()
            result = self._pull.status()
            context = self._configuration.native_context if self._configuration is not None else None
            native = self._native_configuration.native_context if self._native_configuration is not None else None
            constructed = {"revision": context.revision, "digest": context.digest} if context else None
            selected = result['selected']
            return {**result, "constructed": constructed, 'native_lifecycle': dict(self._native_lifecycle),
                    **({'announcement': self._announcement.status} if self._announcement is not None else {}),
                    "native_started": bool(native), "pending_activation": bool(constructed and selected and
                    (constructed['revision'], constructed['digest']) != (selected['revision'], selected['digest']))}

    def set_handover_boundary(self, *, probe, request):
        """Install the coordinator's real idle/admission boundary."""
        if not callable(probe) or not callable(request):
            raise TypeError('Handover boundary requires callable probe and request')
        with self._lock:
            self._handover_probe, self._handover_request = probe, request

    def consume_handover_request(self):
        with self._lock:
            requested = self._handover_requested
            self._handover_requested = False
            return requested

    def reset_after_handover(self):
        """Drop only a verified no-child native facade before the next claim."""
        with self._lock:
            if not self.native_shutdown_verified or self._native_configuration is not None:
                raise RuntimeError('Native handover requires a verified drained configuration')
            self._configuration = None
            self.native_shutdown_verified = False
            self._handover_requested = False
            self._native_lifecycle = {'state': 'awaiting_configuration'}
            if self.heartbeat is not None:
                self.heartbeat.set_native_lifecycle(self._native_lifecycle)

    async def poll(self, stop: asyncio.Event, *, interval: float):
        if isinstance(interval, bool) or not isinstance(interval, (int, float)) or not math.isfinite(interval) or interval <= 0:
            raise ValueError("Polling interval must be finite and positive")
        with self._lock:
            self._require_active()
            if self._poll_task is not None:
                raise RuntimeError("Managed runtime already has a polling task")
            self._poll_task = asyncio.current_task()
        try:
            while not stop.is_set():
                with self._lock:
                    self._require_active()
                if self._announcement is not None:
                    await self._announcement.attempt()
                if stop.is_set():
                    break
                await self.refresh()
                with self._lock:
                    pending = self._handover_probe is not None and self.status()['pending_activation']
                    safe = pending and bool(self._handover_probe())
                    if safe and not self._handover_requested:
                        self._handover_requested = True
                        self._handover_request()
                try:
                    await asyncio.wait_for(stop.wait(), timeout=interval)
                except TimeoutError:
                    pass
        finally:
            with self._lock:
                self._poll_task = None

    async def aclose(self):
        caller = asyncio.current_task()
        async with self._close_lock:
            if self._close_task is None:
                self._close_task = asyncio.create_task(self._close(caller))
            closing = self._close_task
        try:
            await asyncio.shield(closing)
        except asyncio.CancelledError:
            while not closing.done():
                try:
                    await asyncio.shield(closing)
                except asyncio.CancelledError:
                    continue
            closing.result()
            raise

    async def _close(self, caller):
        with self._lock:
            self._closed = True
            self._updated.set()
        try:
            task = self._poll_task
            if task is not None and task is not caller:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        finally:
            try:
                if self.heartbeat is not None:
                    await asyncio.to_thread(self.heartbeat.stop, wait=True)
            finally:
                if self._pull is not None:
                    await self._pull.aclose()

    async def __aexit__(self, *_):
        await self.aclose()
