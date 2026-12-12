"""Private single-use fleet input for supervised children, not command authority.

This reuses the established anonymous-file/pass_fds transport. Children never
open the node ledger or inherit its ownership, settings credentials or sockets.
"""
from __future__ import annotations

import fcntl
import os
import re
import stat
import tempfile
from pathlib import Path
from uuid import uuid4

from src.enrollment_endpoints import EndpointIdentity
from src.settings.identity import load_node_identity, resolve_hw_id
from src.settings.runtime import resolve_runtime_mode
from .contracts import MAX_PAYLOAD_BYTES
from .native_context import SelectedNativeContext

PROJECT_CONTEXT_FD_ENV = "MDS_PROJECT_DATA_CONTEXT_FD"
MAX_CONTEXT_BYTES = MAX_PAYLOAD_BYTES + 8192


def resolve_mission_context():
    """Supervised input wins; an independently invoked paired child reads one snapshot."""
    inherited = consume_child_context()
    if inherited is not None:
        return inherited
    from .standalone_inputs import load_standalone_inputs
    return load_standalone_inputs(Path(__file__).resolve().parents[2])


def resolve_paired_mission_context(input_name, discard_input, *, environ=None):
    """A supervised mission needs its projection and mission-specific input together."""
    environment = os.environ if environ is None else environ
    project = PROJECT_CONTEXT_FD_ENV in environment
    mission = input_name in environment
    if project or mission:
        try:
            context = consume_child_context(environ=environment)
            if not (project and mission):
                raise ValueError('Incomplete supervised mission descriptor handoff')
            return context, True
        except BaseException:
            discard_input(environ=environment)
            raise
    from .standalone_inputs import load_standalone_inputs
    return load_standalone_inputs(Path(__file__).resolve().parents[2]), False


def prepare_child_context(context):
    if not isinstance(context, SelectedNativeContext):
        raise ValueError("Expected selected native inputs")
    payload = context._projection_bytes
    stream = tempfile.TemporaryFile(mode="w+b")
    try:
        if stream.fileno() < 3:
            descriptor = fcntl.fcntl(stream.fileno(), fcntl.F_DUPFD_CLOEXEC, 3)
            try:
                replacement = os.fdopen(descriptor, "w+b")
            except BaseException:
                os.close(descriptor)
                raise
            stream.close()
            stream = replacement
        stream.write(payload)
        stream.flush()
        stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise


def consume_child_context(*, environ=None):
    environment = os.environ if environ is None else environ
    raw = environment.pop(PROJECT_CONTEXT_FD_ENV, None)
    if raw is None:
        return None
    if (not isinstance(raw, str) or re.fullmatch(r"[1-9][0-9]{0,9}", raw) is None
            or not 3 <= int(raw) <= 2**31 - 1):
        raise ValueError("Invalid inherited project context descriptor")
    descriptor = int(raw)
    try:
        metadata = os.fstat(descriptor)
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 0
                or metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o600
                or not 0 < metadata.st_size <= MAX_CONTEXT_BYTES
                or os.lseek(descriptor, 0, os.SEEK_CUR) != 0):
            raise ValueError("Invalid private context transport")
        payload = bytearray()
        while len(payload) <= MAX_CONTEXT_BYTES:
            chunk = os.read(descriptor, min(65536, MAX_CONTEXT_BYTES + 1 - len(payload)))
            if not chunk:
                break
            payload.extend(chunk)
        if len(payload) != metadata.st_size:
            raise ValueError("Incomplete private context")
        installed = load_node_identity() or {}
        identity = EndpointIdentity.model_validate({"node_uuid": installed.get("node_uuid"),
            "hw_id": str(installed.get("hw_id")), "runtime_mode": installed.get("runtime_mode")})
        hw_id = resolve_hw_id()
        mode = resolve_runtime_mode().mode
        context = SelectedNativeContext(str(uuid4()), hw_id, mode, bytes(payload))
        if (context._projection.device_uuid, context.hw_id, context.mode) != (
                identity.node_uuid, int(identity.hw_id), identity.runtime_mode):
            raise ValueError("Inherited context differs from installed identity")
        return context
    except (OSError, ValueError, TypeError, RecursionError):
        raise ValueError("Invalid inherited project context") from None
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass
