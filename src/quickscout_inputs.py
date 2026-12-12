"""Read the exact command-installed QuickScout file through a private exec descriptor.

This binds command input, not a saved project asset or authority to resume a mission.
"""
from dataclasses import dataclass
import fcntl
import hashlib
import os
from pathlib import Path
import stat
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from src.enums import Mission
from src.project_data.active_station import decode_json
from src.project_data.assets import DEFAULT_MAX_BYTES
from src.project_data.child_context_transport import resolve_paired_mission_context
from src.project_data.contracts import canonical_bytes, digest
from src.project_data.mission_input_transport import require_mission_identity

QUICKSCOUT_INPUT_ENV = 'MDS_QUICKSCOUT_INPUT_FD'
_MAX_METADATA_BYTES = 8192


class CommandInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)
    fd: int = Field(ge=3, le=2**31 - 1)
    sha256: str
    size_bytes: int = Field(gt=0, le=DEFAULT_MAX_BYTES)
    command_id: str | None
    mission_id: str
    return_behavior: Literal['return_home', 'land_current', 'hold_position']
    node_uuid: str
    hw_id: int = Field(gt=0)
    mode: Literal['real', 'sitl']

    @field_validator('sha256')
    @classmethod
    def valid_digest(cls, value):
        return digest(value)


@dataclass
class PreparedQuickScoutInput:
    stream: object
    metadata: CommandInput

    def encode(self):
        result = canonical_bytes(self.metadata.model_dump()).decode()
        if len(result.encode()) > _MAX_METADATA_BYTES:
            raise ValueError('QuickScout command metadata exceeds its supported size')
        return result

    def close(self):
        self.stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def prepare_quickscout_input(config, command_id):
    context = config.native_context
    require_mission_identity(context)
    if config.mission != Mission.QUICKSCOUT.value or config.hw_id != context.hw_id:
        raise ValueError('QuickScout input differs from the accepted local mission')
    path = Path(config.quickscout_waypoints_file).absolute()
    if path.resolve() != path or '..' in path.parts:
        raise ValueError('QuickScout command input cannot redirect through symlinks')
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    if descriptor < 3:
        try:
            replacement = fcntl.fcntl(descriptor, fcntl.F_DUPFD_CLOEXEC, 3)
        finally:
            os.close(descriptor)
        descriptor = replacement
    try:
        stream = os.fdopen(descriptor, 'rb')
    except BaseException:
        os.close(descriptor)
        raise
    try:
        metadata = CommandInput(fd=descriptor, sha256=config.quickscout_waypoints_sha256,
            size_bytes=config.quickscout_waypoints_size, command_id=command_id,
            mission_id=config.quickscout_mission_id, return_behavior=config.quickscout_return_behavior,
            node_uuid=context._projection.device_uuid, hw_id=context.hw_id, mode=context.mode)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != metadata.size_bytes):
            raise ValueError('QuickScout input differs from its accepted installation')
        require_mission_identity(context)
        return PreparedQuickScoutInput(stream, metadata)
    except BaseException:
        stream.close()
        raise


def discard_quickscout_input(*, environ=None):
    try:
        consume_quickscout_input(None, None, environ=environ)
    except (ValueError, OSError):
        pass


def resolve_quickscout_context(*, environ=None):
    return resolve_paired_mission_context(QUICKSCOUT_INPUT_ENV, discard_quickscout_input, environ=environ)


def consume_quickscout_input(context, args, *, environ=None):
    environment = os.environ if environ is None else environ
    raw = environment.pop(QUICKSCOUT_INPUT_ENV, None)
    descriptor = None
    try:
        if not isinstance(raw, str) or len(raw.encode()) > _MAX_METADATA_BYTES:
            raise ValueError('Expected supervised QuickScout command input')
        decoded = decode_json(raw)
        if isinstance(decoded, dict) and type(decoded.get('fd')) is int and 3 <= decoded['fd'] <= 2**31 - 1:
            descriptor = decoded['fd']
        metadata = CommandInput.model_validate(decoded)
        require_mission_identity(context)
        if (metadata.node_uuid, metadata.hw_id, metadata.mode, str(metadata.hw_id), metadata.command_id,
                metadata.mission_id, metadata.return_behavior) != (
                context._projection.device_uuid, context.hw_id, context.mode, str(args.hw_id),
                getattr(args, 'command_id', None), args.mission_id, args.return_behavior):
            raise ValueError('QuickScout input differs from the accepted command or installed identity')
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_size != metadata.size_bytes
                or os.lseek(descriptor, 0, os.SEEK_CUR) != 0
                or fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY):
            raise ValueError('Expected the readonly accepted QuickScout input')
        chunks, size, checksum = [], 0, hashlib.sha256()
        with os.fdopen(descriptor, 'rb', closefd=False) as stream:
            while chunk := stream.read(min(1024 * 1024, metadata.size_bytes + 1 - size)):
                size += len(chunk)
                if size > metadata.size_bytes:
                    raise ValueError('QuickScout input grew during verification')
                checksum.update(chunk)
                chunks.append(chunk)
        after = os.fstat(descriptor)
        if (size != metadata.size_bytes or checksum.hexdigest() != metadata.sha256
                or (before.st_mtime_ns, before.st_ctime_ns, before.st_size) != (
                    after.st_mtime_ns, after.st_ctime_ns, after.st_size)):
            raise ValueError('QuickScout input differs from its accepted bytes')
        points = decode_json(b''.join(chunks))
        if not isinstance(points, list) or not points or any(not isinstance(point, dict) for point in points):
            raise ValueError('QuickScout command has no valid waypoint array')
        require_mission_identity(context)
        return points
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
