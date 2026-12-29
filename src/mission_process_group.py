"""Signal only the recorded mission session's marked processes on Linux."""

import os
from pathlib import Path
from select import poll, POLLIN
import signal
import time


MISSION_PROCESS_ENV = "MDS_MISSION_PROCESS_MARKER"
_STOP_TIMEOUT_MS = 100


def _in_session(pid, session):
    return os.getsid(pid) == session and os.getpgid(pid) == session


def _process_exited(process):
    status = (process / "stat").read_text().rsplit(")", 1)[1].split()[0]
    return status in {"Z", "X"}


def _signal_marked_process(process, session, expected):
    """Return a pidfd for a signalled process, or None if it already exited."""
    pid = int(process.name)
    if not _in_session(pid, session):
        return None
    pidfd = os.pidfd_open(pid)
    try:
        if not _in_session(pid, session) or _process_exited(process):
            return None
        if expected not in (process / "environ").read_bytes().split(b"\0"):
            if _process_exited(process):
                return None
            raise PermissionError("Process does not have the recorded mission marker")
        signal.pidfd_send_signal(pidfd, signal.SIGKILL)
        signalled = pidfd
        pidfd = None
        return signalled
    finally:
        if pidfd is not None:
            os.close(pidfd)


def _stop_processes(processes, session, expected, deadline):
    waiting = set()
    poller = poll()
    confirmed = True
    try:
        for process in processes:
            try:
                pidfd = _signal_marked_process(process, session, expected)
            except (ProcessLookupError, FileNotFoundError):
                continue
            except PermissionError:
                confirmed = False
                continue
            if pidfd is not None:
                waiting.add(pidfd)
                poller.register(pidfd, POLLIN)
        signalled = bool(waiting)
        while waiting:
            remaining_ms = max(0, int((deadline - time.monotonic()) * 1000))
            if not (exits := poller.poll(remaining_ms)):
                return False, signalled
            for pidfd, _ in exits:
                poller.unregister(pidfd)
                waiting.remove(pidfd)
                os.close(pidfd)
        return confirmed, signalled
    finally:
        for pidfd in waiting:
            os.close(pidfd)


def stop_marked_mission_group(session, marker):
    """Use pidfds so a reused process or session number cannot transfer custody."""
    if not marker:
        return False
    expected = f"{MISSION_PROCESS_ENV}={marker}".encode()
    proc = Path("/proc")
    leader = proc / str(session)
    deadline = time.monotonic() + _STOP_TIMEOUT_MS / 1000
    # Stop the controller before listing its helpers, so it cannot launch one
    # after the scan. The pidfd wait needs neither output draining nor reaping.
    confirmed, _ = _stop_processes((leader,), session, expected, deadline)
    if not confirmed:
        return False
    while True:
        helpers = (process for process in proc.iterdir() if process.name.isdecimal() and process != leader)
        confirmed, signalled = _stop_processes(helpers, session, expected, deadline)
        if not confirmed or not signalled:
            return confirmed
        if time.monotonic() >= deadline:
            return False
