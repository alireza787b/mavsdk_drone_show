"""Activate an idle formation or transfer the installation lock across a verified exec."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
import time

from mds_logging import get_logger
from .native_context import SelectedNativeContext
from .pull_owner_lock import INHERITED_PULL_OWNER_FD_ENV, inherited_pull_owner_fd
from .companion_software_sync import SoftwareCandidate, apply_software, grounded_for_update


_ATTEMPT = "_MDS_HANDOVER_RECEIPT"
logger = get_logger("companion")


def receive_handover():
    """Consume the exact private launcher receipt before starting native consumers."""
    value = os.environ.pop(_ATTEMPT, None)
    if value is None:
        return None
    if not value.isascii() or not value.isdecimal() or len(value) > 18 or int(value) < 1:
        raise ValueError("Invalid inherited companion receipt")
    if inherited_pull_owner_fd() is None:
        raise ValueError("Missing inherited companion installation lock")
    return int(value)


class IdleHandover:
    def __init__(self):
        self.candidate = None
        self.lock_fd = None
        self.receipt_id = None
        self._next_check = 0

    async def consider(self, runtime, scheduler, stop):
        """Preflight without the command locks, then fence on the scheduler loop."""
        now = time.monotonic()
        if self.candidate is not None or stop.is_set() or now < self._next_check:
            return
        self._next_check = now + 1
        if scheduler.controller_spawn_attempted and (scheduler.running_processes
                or not grounded_for_update(scheduler.drone_config, time.time_ns() // 1_000_000)):
            return
        candidate = runtime.pending_candidate()
        if candidate is None:
            return
        formation = (isinstance(candidate, SelectedNativeContext)
                     and candidate.formation_change_from(scheduler.drone_config.native_context))
        if formation and not grounded_for_update(scheduler.drone_config, time.time_ns() // 1_000_000):
            return
        if not formation and scheduler.controller_spawn_attempted:
            return
        if isinstance(candidate, SoftwareCandidate):
            self._next_check = now + 30
        lock_fd = await asyncio.to_thread(runtime.preflight_handover, candidate)
        if lock_fd is None:
            return
        try:
            if formation:
                if not await scheduler.try_fence_idle_commands(stop, candidate=candidate, formation_only=True):
                    return
                try:
                    await asyncio.shield(asyncio.to_thread(
                        runtime.activate_idle_formation, scheduler._api_server, stop, candidate))
                except Exception:
                    logger.exception("Could not verify idle formation revision %s", candidate.revision)
                    self._next_check = time.monotonic() + 5
                return
            if not await scheduler.try_fence_idle_commands(stop, candidate=candidate):
                return
            self.candidate, self.lock_fd = candidate, lock_fd
            lock_fd = None
            stop.set()
        finally:
            if lock_fd is not None:
                os.close(lock_fd)

    def exec(self, *, recover=False):
        from .companion_settings import exec_environment
        launcher = Path(__file__).resolve().parents[2] / "tools/run_companion.py"
        env = exec_environment()
        if isinstance(self.candidate, SoftwareCandidate) and not recover:
            apply_software(self.candidate, env)
        env[INHERITED_PULL_OWNER_FD_ENV] = str(self.lock_fd)
        if not recover and self.receipt_id is not None:
            env[_ATTEMPT] = str(self.receipt_id)
        try:
            os.set_inheritable(self.lock_fd, True)
            os.execve(sys.executable, [sys.executable, str(launcher)], env)
        finally:
            os.set_inheritable(self.lock_fd, False)

    def close(self):
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None
