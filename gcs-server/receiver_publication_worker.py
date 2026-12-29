"""One event-driven GCS owner prepares accepted receivers without aircraft I/O."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from copy import deepcopy
import time

from fleet_candidates import FleetCandidateConflictError
from receiver_publication import current_publication
from src.project_data.contracts import RevisionConflict
from src.security.auth import build_auth_service, _token_record_is_active

logger = logging.getLogger(__name__)


def authorize_receiver(candidate, *, authenticated):
    if not authenticated:
        return
    tokens = build_auth_service().store.list_tokens()
    if not any(token["id"] == candidate.machine_token_id and "drone" in token["scopes"]
               and _token_record_is_active(token, now_epoch=int(time.time())) for token in tokens):
        raise FleetCandidateConflictError("Receiver API credential needs review")


def reconcile_receivers(deps, *, authenticated, assignments=None):
    if getattr(deps, "active_station_store", lambda: None)() is None:
        return {}
    candidates = deps.fleet_candidate_registry.list_candidates(
        load_config=deps.load_config, include_inactive=True, runtime_mode=deps.project_mode)

    results = {}
    for candidate in candidates:
        if candidate.registration_state != "accepted":
            continue
        hw_id = str(candidate.hw_id)
        try:
            delivery = current_publication(deps, hw_id, authenticated=authenticated, authorize=lambda receiver: authorize_receiver(receiver, authenticated=authenticated))
        except (RevisionConflict, FleetCandidateConflictError, LookupError):
            results[hw_id] = "review_required"
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            results[hw_id] = "unavailable"
        else:
            results[hw_id] = "available"
            if assignments is not None:
                assignments[hw_id] = {
                    "projection": delivery["projection"], "node_uuid": candidate.node_uuid,
                    "hw_id": hw_id, "runtime_mode": candidate.runtime_mode,
                    "machine_token_id": candidate.machine_token_id if authenticated else None,
                }
    return results


class ReceiverPublicationWorker:
    def __init__(self, deps, *, authenticated):
        self._deps, self._authenticated = deps, authenticated
        self._loop = None
        self._wake = None
        self._task = None
        self._closed = False
        self._snapshot_lock = threading.Lock()
        self._epoch = 0
        self._assignment_epoch = -1
        self._assignments = {}
        self._snapshot_at = 0.0
        self._status = {"state": "stopped", "completed": 0, "receivers": {}}

    def status(self):
        result = self._status
        return {**result, "receivers": dict(result["receivers"])}

    def snapshot(self):
        """One read-only in-memory assignment view for a whole heartbeat publication."""
        with self._snapshot_lock:
            valid = (not self._closed and self._status['state'] in {'waiting', 'publishing'}
                     and self._assignment_epoch == self._epoch
                     and time.monotonic() - self._snapshot_at <= 30)
            return {"current": valid, "receivers": dict(self._status["receivers"]),
                    "assignments": deepcopy(self._assignments) if valid else {}}

    async def start(self):
        if self._closed or self._task is not None:
            raise RuntimeError("Configuration publisher cannot be restarted")
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._run())
        self.notify()

    def notify(self):
        # A writer can run outside the event loop: invalidate before scheduling
        # the wake, so an old matching heartbeat cannot stay green after its edit.
        with self._snapshot_lock:
            self._epoch += 1
        if self._loop is not None and not self._closed:
            self._loop.call_soon_threadsafe(self._wake.set)

    async def _run(self):
        try:
            while not self._closed:
                self._status = {**self._status, "state": "waiting"}
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=15)
                except TimeoutError:
                    pass
                self._wake.clear()
                if self._closed:
                    break
                self._status = {**self._status, "state": "publishing"}
                with self._snapshot_lock:
                    epoch = self._epoch
                assignments = {}
                job = asyncio.create_task(asyncio.to_thread(
                    reconcile_receivers, self._deps, authenticated=self._authenticated,
                    assignments=assignments))
                try:
                    result = await asyncio.shield(job)
                except asyncio.CancelledError:
                    await job
                    raise
                if result != self._status["receivers"]:
                    logger.info("Receiver configuration publication: %s available, %s need review, %s unavailable",
                        sum(state == "available" for state in result.values()),
                        sum(state == "review_required" for state in result.values()),
                        sum(state == "unavailable" for state in result.values()))
                with self._snapshot_lock:
                    if epoch == self._epoch:
                        self._assignments = assignments
                        self._assignment_epoch = epoch
                        self._snapshot_at = time.monotonic()
                    self._status = {"state": "waiting", "completed": self._status["completed"] + 1,
                                    "receivers": result}
        except Exception:
            self._status = {**self._status, "state": "failed"}
            logger.exception("Configuration publication worker failed")
            raise
        finally:
            if self._status["state"] != "failed":
                self._status = {**self._status, "state": "stopped"}

    async def close(self):
        self._closed = True
        if self._task is not None:
            self._wake.set()
            try:
                await asyncio.shield(self._task)
            except asyncio.CancelledError:
                await self._task
                raise


def notify_configuration_saved(deps):
    worker = getattr(deps, "configuration_publication", None)
    if worker is not None:
        worker.notify()
