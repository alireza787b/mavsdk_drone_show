"""Transfer a verified idle companion's installation lock and optional UDP bind."""
from __future__ import annotations

import asyncio
import errno
import os
from pathlib import Path
import socket
import sys
import time

from .pull_owner_lock import INHERITED_PULL_OWNER_FD_ENV, inherited_pull_owner_fd


_ATTEMPT = "_MDS_HANDOVER_RECEIPT"
_UDP = "_MDS_HANDOVER_UDP_FD"


def _read_number(key, *, consume=True):
    value = os.environ.pop(key, None) if consume else os.environ.get(key)
    if value is None:
        return None
    if not value.isascii() or not value.isdecimal() or len(value) > 18 or int(value) < 1:
        raise ValueError(f"Invalid inherited companion value: {key}")
    return int(value)


def seal_handover_udp():
    fd = _read_number(_UDP, consume=False)
    if fd is not None:
        if fd < 3 or fd == inherited_pull_owner_fd() or _read_number(_ATTEMPT, consume=False) is None:
            raise ValueError("Invalid inherited UDP descriptor")
        os.set_inheritable(fd, False)


def receive_handover():
    """Consume the private launcher options, before starting native consumers."""
    seal_handover_udp()
    attempt = _read_number(_ATTEMPT)
    fd = _read_number(_UDP)
    if attempt is not None and inherited_pull_owner_fd() is None:
        raise ValueError("Invalid inherited companion descriptors")
    if fd is None:
        return attempt, None
    return attempt, socket.socket(fileno=fd)


class IdleHandover:
    def __init__(self):
        self.candidate = None
        self.lock_fd = None
        self.udp = None
        self.receipt_id = None
        self._next_check = 0

    async def consider(self, runtime, scheduler, communicator, stop):
        """Preflight without the command locks, then fence on the scheduler loop."""
        now = time.monotonic()
        if self.candidate is not None or stop.is_set() or now < self._next_check:
            return
        self._next_check = now + 1
        if scheduler.controller_spawn_attempted:
            return
        candidate = runtime.pending_candidate()
        if candidate is None:
            return
        from src.drone_communicator import DroneCommunicator

        udp = None
        lock_fd = None
        try:
            lock_fd = await asyncio.to_thread(runtime.preflight_handover, candidate)
            if lock_fd is None:
                return
            if communicator.sock is not None:
                port = candidate.fleet_entry(candidate.hw_id)["mavlink_port"]
                try:
                    udp = (communicator.sock.dup() if communicator.sock.getsockname() == ("0.0.0.0", port)
                           else DroneCommunicator.bind_telemetry_port(port))
                except OSError as exc:
                    if exc.errno != errno.EADDRINUSE:
                        raise
                    runtime.report_pending_handover(candidate, f"UDP port {port} is already in use")
                    return
            if not await scheduler.try_fence_idle_commands(stop, candidate=candidate):
                return
            self.candidate, self.lock_fd, self.udp = candidate, lock_fd, udp
            lock_fd = udp = None
            stop.set()
        finally:
            if udp is not None:
                udp.close()
            if lock_fd is not None:
                os.close(lock_fd)

    def exec(self, *, recover=False):
        launcher = Path(__file__).resolve().parents[2] / "tools/run_companion.py"
        env = {**os.environ, INHERITED_PULL_OWNER_FD_ENV: str(self.lock_fd)}
        descriptors = [self.lock_fd]
        if not recover:
            env[_ATTEMPT] = str(self.receipt_id)
            if self.udp is not None:
                env[_UDP] = str(self.udp.fileno())
                descriptors.append(self.udp.fileno())
        try:
            for fd in descriptors:
                os.set_inheritable(fd, True)
            os.execve(sys.executable, [sys.executable, str(launcher)], env)
        finally:
            for fd in descriptors:
                os.set_inheritable(fd, False)

    def close(self):
        if self.udp is not None:
            self.udp.close()
            self.udp = None
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None
