"""Verified local transport for the PixEagle camera pairing exchange."""

from __future__ import annotations

from contextlib import contextmanager
import errno
import json
import math
import os
from pathlib import Path
import re
import select
import socket
import struct
import subprocess
import sys
import time

_SOCKET_ADDRESS = "\0mds-pixeagle-camera-v1"
_FRAME_BYTES = 4096
_MAX_JSON_DEPTH = 16
_EXCHANGE_SECONDS = 5.0
_FRAME_SIZE = struct.Struct("!I")
_PEER_CREDENTIALS = struct.Struct("=iII")
# Linux UAPI since 6.5. Older supported kernels can pin the checked PID.
_SO_PEERPIDFD = getattr(socket, "SO_PEERPIDFD", 77)
_UNIT_PROPERTIES = (
    "Id", "LoadState", "ActiveState", "SubState", "User",
    "MainPID", "ControlGroup", "InvocationID",
)
_INVOCATION = re.compile(r"[0-9a-f]{32}")


class CameraLocalError(RuntimeError):
    """The local camera pairing exchange could not be verified."""


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Local camera pairing timed out")
    return remaining


def _bounded_command(args, deadline):
    return subprocess.run(
        args, check=True, capture_output=True, text=True, env={"LC_ALL": "C"},
        timeout=_remaining(deadline),
    ).stdout


def _unit_snapshot(unit, deadline):
    text = _bounded_command(
        ["/usr/bin/systemctl", "--system", "--no-pager", "--all", "show",
         f"--property={','.join(_UNIT_PROPERTIES)}", "--", unit],
        deadline,
    )
    props = dict(line.split("=", 1) for line in text.splitlines())
    state = tuple(props.get(name) for name in ("Id", "LoadState", "ActiveState", "SubState"))
    invocation = props.get("InvocationID", "")
    group = props.get("ControlGroup", "")
    user = props.get("User", "")
    main_pid = int(props.get("MainPID", "0"))
    if (state != (unit, "loaded", "active", "running")
            or not _INVOCATION.fullmatch(invocation) or int(invocation, 16) == 0
            or not group.startswith("/") or group.rsplit("/", 1)[-1] != unit
            or any(part in {"", ".", ".."} for part in group.split("/")[1:])
            or main_pid <= 0 or not user or user.startswith("-")):
        raise CameraLocalError("The camera pairing peer service is unavailable")
    if user.isascii() and user.isdecimal():
        uid = int(user)
    else:
        account = _bounded_command(["/usr/bin/getent", "passwd", user], deadline).split(":")
        uid = int(account[2]) if len(account) == 7 and account[0] == user else 0
    if uid <= 0:
        raise CameraLocalError("The camera pairing peer must run as an installed service user")
    return uid, main_pid, group, invocation


def _pin_peer(sock, pid):
    try:
        return sock.getsockopt(socket.SOL_SOCKET, _SO_PEERPIDFD)
    except OSError as exc:
        if exc.errno != errno.ENOPROTOOPT:
            raise
        return os.pidfd_open(pid)


@contextmanager
def _peer_identity(sock):
    pid, uid, _ = _PEER_CREDENTIALS.unpack(
        sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _PEER_CREDENTIALS.size),
    )
    if pid <= 0 or uid == 0:
        raise CameraLocalError("Unexpected local camera pairing peer")
    descriptor = _pin_peer(sock, pid)
    try:
        poller = select.poll()
        poller.register(descriptor, select.POLLIN)
        yield pid, uid, poller
    finally:
        os.close(descriptor)


def _check_peer(peer, deadline, *, expected=None):
    pid, uid, poller = peer
    if poller.poll(0):
        raise CameraLocalError("The camera pairing peer process exited")
    snapshot = _unit_snapshot(_PEER_UNIT, deadline)
    service_uid, main_pid, group, _ = snapshot
    if (uid != service_uid or (_MAIN_PID_ONLY and pid != main_pid)
            or (expected is not None and snapshot != expected)
            or Path(f"/proc/{pid}/cgroup").read_text(encoding="ascii").strip() != f"0::{group}"
            or poller.poll(0)):
        raise CameraLocalError("Unexpected local camera pairing peer")
    return snapshot


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in local camera pairing message")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("Invalid number in local camera pairing message")


def _number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Invalid number in local camera pairing message")
    return number


def _validate_json(value, depth=0):
    if depth > _MAX_JSON_DEPTH:
        raise ValueError("Local camera pairing message is nested too deeply")
    if isinstance(value, dict):
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("Local camera pairing keys must be strings")
            key.encode("utf-8")
            _validate_json(item, depth + 1)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _validate_json(item, depth + 1)
    elif isinstance(value, str):
        value.encode("utf-8")


def _frame(value):
    if not isinstance(value, dict):
        raise ValueError("Local camera pairing requires a JSON object")
    _validate_json(value)
    body = json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(body) > _FRAME_BYTES:
        raise ValueError("Local camera pairing message is too large")
    return _FRAME_SIZE.pack(len(body)) + body


def _length(header):
    size, = _FRAME_SIZE.unpack(header)
    if not 1 <= size <= _FRAME_BYTES:
        raise ValueError("Invalid local camera pairing message length")
    return size


def decode_message(body):
    value = json.loads(
        body.decode("utf-8"), object_pairs_hook=_unique_pairs,
        parse_constant=_reject_constant, parse_float=_number,
    )
    if not isinstance(value, dict):
        raise ValueError("Local camera pairing requires a JSON object")
    _validate_json(value)
    return value


def _require_linux():
    if not sys.platform.startswith("linux") or not hasattr(socket, "SO_PEERCRED") or not hasattr(os, "pidfd_open"):
        raise CameraLocalError("Local camera pairing requires Linux service identity verification")

_PEER_UNIT = "pixeagle.service"
_MAIN_PID_ONLY = False

def _read_exact(sock, size, deadline):
    result = bytearray()
    while len(result) < size:
        sock.settimeout(_remaining(deadline))
        chunk = sock.recv(size - len(result))
        if not chunk:
            raise CameraLocalError("Incomplete local camera pairing message")
        result.extend(chunk)
    return result


def exchange(request: dict, *, deadline: float | None = None) -> dict:
    """Exchange one camera pairing message with the running PixEagle service."""
    _require_linux()
    own_deadline = time.monotonic() + _EXCHANGE_SECONDS
    deadline = own_deadline if deadline is None else min(own_deadline, deadline)
    try:
        outgoing = _frame(request)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer_socket:
            peer_socket.settimeout(_remaining(deadline))
            peer_socket.connect(_SOCKET_ADDRESS)
            with _peer_identity(peer_socket) as peer:
                initial = _check_peer(peer, deadline)
                peer_socket.settimeout(_remaining(deadline))
                peer_socket.sendall(outgoing)
                peer_socket.shutdown(socket.SHUT_WR)
                size = _length(_read_exact(peer_socket, _FRAME_SIZE.size, deadline))
                result = decode_message(_read_exact(peer_socket, size, deadline))
                peer_socket.settimeout(_remaining(deadline))
                if peer_socket.recv(1):
                    raise CameraLocalError("Unexpected data following local camera pairing response")
                _check_peer(peer, deadline, expected=initial)
                return result
    except (OSError, ValueError, RecursionError, struct.error, subprocess.SubprocessError):
        raise CameraLocalError("Could not verify the local PixEagle pairing exchange") from None
