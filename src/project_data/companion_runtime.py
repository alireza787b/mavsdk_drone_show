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

_UNOBSERVED = object()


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
        self._startup_failure = None
        self.handover_start = False
        self.native_shutdown_verified = False
        self._native_lifecycle = {'state': 'awaiting_configuration'}
        self.drones = {}
        self._inputs = (paths, dict(identity), process_boot_id)
        self._pull = None
        self.heartbeat = None
        self._poll_task = None
        self._announcement = ManagedSITLAnnounce.from_environment(identity)

    async def __aenter__(self):
        with self._lock:
            if self._entered or self._closed:
                raise RuntimeError("Managed runtime cannot be reentered")
            self._entered = True
        try:
            paths, identity, process_boot_id = self._inputs
            self._pull = await CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=process_boot_id)
            self.native_admission.stop = self._stop
            if self._stop is not None and self._stop.is_set():
                return self
            self.heartbeat = HeartbeatSender(identity=self._pull.identity.model_dump())
            self.heartbeat.set_native_lifecycle(self._native_lifecycle)
            self.heartbeat.start()
        except BaseException:
            await self.aclose()
            raise
        return self

    @property
    def native_admission(self):
        return self._pull.admission

    def pending_candidate(self):
        """Read the selected context for preflight; the scheduler must recheck it at claim."""
        with self._lock:
            admission = self.native_admission
            with admission.lock:
                running = admission.running
                if (running is None or admission.fenced or admission._selected is None
                        or admission._selected[1] == running.native_context.digest):
                    return None
            self._require_active()
            context = self._pull.selected_context()
            if (context is not None and self._startup_failure is not None
                    and context.digest == self._startup_failure["digest"]
                    and self._startup_failure.get("handover")):
                return None
            with self.native_admission.lock:
                if self.native_admission.matches_candidate_locked(self._configuration, context):
                    return context
        return None

    def preflight_handover(self, candidate):
        return self._pull.preflight_handover(candidate)

    def record_handover(self, candidate):
        return self._pull.record_handover(candidate)

    def report_pending_handover(self, candidate, reason):
        with self._lock:
            if self._native_lifecycle["state"] != "active":
                return
            desired = self._native_lifecycle["desired"]
            if (desired["revision"], desired["digest"]) == (candidate.revision, candidate.digest):
                snapshot = {**self._native_lifecycle, "pending_reason": reason}
                if snapshot != self._native_lifecycle:
                    self._native_lifecycle = snapshot
                    self.heartbeat.set_native_lifecycle(snapshot)

    def choose_handover_boot(self, attempt_id):
        """Only the matching exec gets one attempt at the selected revision."""
        with self._lock:
            attempt = self._pull.incomplete_handover()
            if attempt_id is not None:
                selected = self._pull.selected_context()
                if (attempt is None or attempt["receipt_id"] != attempt_id or selected is None
                        or (selected.revision, selected.digest) != (attempt["revision"], attempt["digest"])):
                    raise ValueError("Inherited handover does not match the durable selected revision")
                self._configuration = DroneConfig(self.drones, hw_id=selected.hw_id, native_context=selected)
                self.handover_start = True
                return attempt["boot_id"]
            elif attempt is not None:
                working = self._pull.last_working_context()
                if working is None or working.digest == attempt["digest"]:
                    raise ValueError("Incomplete activation has no verified recovery configuration")
                self._configuration = DroneConfig(self.drones, hw_id=working.hw_id, native_context=working)
                self._startup_failure = {
                    "revision": attempt["revision"], "digest": attempt["digest"],
                    "reason": "Previous configuration activation did not complete", "handover": True,
                }

    def _require_active(self):
        if not self._entered or self._closed:
            raise RuntimeError("Managed runtime is not active")
        self._pull.status()  # Also fences a replaced store/process owner.

    async def refresh(self):
        with self._lock:
            self._require_active()
        await self._pull.refresh()
        self._updated.set()
        with self._lock:
            status = self.status()
            if self._native_configuration is not None and self._native_lifecycle["state"] == "active":
                desired = status["selected"]
                if self._native_lifecycle.get("desired") != desired:
                    snapshot = {**self._native_lifecycle, "desired": desired}
                    snapshot.pop("pending_reason", None)
                    self._native_lifecycle = snapshot
                    self.heartbeat.set_native_lifecycle(snapshot)
                    status["native_lifecycle"] = dict(snapshot)
            return status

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

    def recover_occupied_port(self, config, port):
        """Try the verified prior start before any native work is admitted."""
        with self._lock:
            self._require_active()
            if self._configuration is not config or self._native_configuration is not None:
                raise RuntimeError("Configuration recovery must precede native startup")
            failed = config.native_context
            working = self._pull.last_working_context()
            if working is None or working.fleet_entry(working.hw_id)["mavlink_port"] == port:
                return None
            self._configuration = DroneConfig(self.drones, hw_id=working.hw_id, native_context=working)
            self._startup_failure = {
                "revision": failed.revision, "digest": failed.digest,
                "reason": f"UDP port {port} is already in use",
            }
            return self._configuration

    def native_started(self, config, *, udp_binding=None, origin_readback=_UNOBSERVED):
        """Publish the selected configuration only after native startup succeeds."""
        with self._lock:
            self._require_active()
            if self._configuration is None:
                raise RuntimeError("Native startup requires a constructed configuration")
            if config is not self._configuration:
                raise ValueError("Native startup configuration is different from the selected configuration")
            if self._native_configuration is None:
                context = config.native_context
                own = context.fleet_entry(context.hw_id)
                if (config.pos_id != own["pos_id"] or config.config != own
                        or config.swarm != context.swarm_entry(context.hw_id)):
                    raise ValueError("Selected configuration differs from native fleet or swarm readback")
                if udp_binding is not None and udp_binding != ("0.0.0.0", own["mavlink_port"]):
                    raise ValueError("Selected port differs from native UDP readback")
                consumers = ["fleet", "swarm"]
                if origin_readback is not _UNOBSERVED:
                    origin = context.payload["origin"]
                    expected = {key: origin[key] for key in ("lat", "lon")} if origin else None
                    if origin_readback != expected:
                        raise ValueError("Selected origin differs from native API readback")
                    if origin_readback is not None:
                        consumers.append("api-origin")
                if udp_binding is not None:
                    consumers.append("udp")
                running = self._pull.record_running(context, verified_consumers=consumers)
                snapshot = {'state': 'active', 'generation': self._inputs[2],
                            'running': running, 'desired': self._pull.status()["selected"],
                            'verified_consumers': consumers}
                if self._startup_failure is not None:
                    snapshot["failed_start"] = dict(self._startup_failure)
                if udp_binding is not None:
                    snapshot["udp_binding"] = {"host": udp_binding[0], "port": udp_binding[1]}
                self.heartbeat.install_configuration(config, lifecycle=snapshot)
                self._native_lifecycle = snapshot
                self._native_configuration = config
                with self.native_admission.lock:
                    self.native_admission.running = config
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
            with self.native_admission.lock:
                self.native_admission.running = None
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
                    constructed["digest"] != selected["digest"])}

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
            if self._pull is not None:
                with self.native_admission.lock:
                    self.native_admission.running = None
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
