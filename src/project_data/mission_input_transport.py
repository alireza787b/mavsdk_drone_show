"""One verified readonly mission stream, passed beside the existing private context.

The descriptor carries bytes, not command authority. Its role and hash must
match the already admitted immutable context before a parser or SDK uses it.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import io
import os
from pathlib import Path
import stat
from typing import BinaryIO

from src.enrollment_endpoints import EndpointIdentity
from src.enums import Mission
from src.settings.identity import require_installed_identity
from .active_station import decode_json
from .assets import AssetStore
from .contracts import canonical_bytes
from .native_context import SelectedNativeContext
from .paths import ProjectPaths

MISSION_INPUT_FD_ENV = 'MDS_MISSION_INPUT_FD'


def discard_mission_descriptor(*, environ=None):
    """Close recognized inherited input even when its companion context is invalid."""
    try:
        consume_mission_input(None, '', environ=environ)
    except (ValueError, OSError):
        pass


def resolve_show_context(*, environ=None):
    from .child_context_transport import PROJECT_CONTEXT_FD_ENV, consume_child_context
    environment = os.environ if environ is None else environ
    project = PROJECT_CONTEXT_FD_ENV in environment
    mission = MISSION_INPUT_FD_ENV in environment
    if project or mission:
        try:
            context = consume_child_context(environ=environment)
            if not (project and mission):
                raise ValueError('Incomplete supervised mission descriptor handoff')
            return context, True
        except BaseException:
            discard_mission_descriptor(environ=environment)
            raise
    from .standalone_inputs import load_standalone_inputs
    return load_standalone_inputs(Path(__file__).resolve().parents[2]), False


def mission_asset_role(mission_type):
    roles = {Mission.DRONE_SHOW_FROM_CSV.value: 'standard_show', Mission.CUSTOM_CSV_DRONE_SHOW.value: 'custom_show',
             Mission.HOVER_TEST.value: 'hover', Mission.SWARM_TRAJECTORY.value: 'swarm_trajectory'}
    return roles.get(mission_type) if type(mission_type) is int else None


def _require_identity(context):
    if not isinstance(context, SelectedNativeContext):
        raise ValueError('Expected managed mission context')
    require_installed_identity(EndpointIdentity(node_uuid=context._projection.device_uuid,
        hw_id=str(context.hw_id), runtime_mode=context.mode))


@dataclass
class MissionInput:
    context: SelectedNativeContext
    role: str
    stream: BinaryIO

    def close(self):
        self.stream.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def text(self):
        self.stream.seek(0)
        text = io.TextIOWrapper(self.stream, encoding='utf-8-sig', newline='')
        try:
            yield text
        finally:
            text.detach()
            self.stream.seek(0)

    def first_position(self):
        from src.coordinate_utils import read_trajectory_start
        with self.text() as text:
            position = read_trajectory_start(text)
        if None in position:
            raise ValueError('Selected mission CSV has no valid launch position')
        manifest = self.context._projection.mission_assets
        if self.role == 'standard_show' and manifest.show_starts is not None:
            selected = manifest.show_starts[str(self.context.fleet_entry()['pos_id'])]
            if position != (selected.x, selected.y):
                raise ValueError('Selected show geometry differs from its verified CSV')
        return position

    def validate_show(self):
        """Reuse publication validators before the tolerant legacy runtime parser."""
        self.stream.seek(0)
        try:
            if self.role == 'standard_show':
                from .show_artifacts import inspect_csv
                inspect_csv(self.stream, 'selected show', processed=True)
            else:
                from .custom_show_schema import inspect_custom_show_artifact
                inspect_custom_show_artifact(self.stream)
        finally:
            self.stream.seek(0)

    def require_identity(self):
        _require_identity(self.context)


def open_selected_mission_input(context, role):
    _require_identity(context)
    paths = ProjectPaths.resolve(code_root=Path(__file__).resolve().parents[2], mode=context.mode)
    store = AssetStore(paths.assets, create=False)
    stream = context.open_mission_asset(store, role)
    try:
        _require_identity(context)
        return MissionInput(context, role, stream)
    except BaseException:
        stream.close()
        raise


def prepare_mission_descriptor(context, role):
    """Keep supervisor control responsive; the child hashes this exact handle before use."""
    _require_identity(context)
    expected = context.mission_asset(role)
    if expected is None:
        raise ValueError('Managed mission assets are unavailable for this role')
    paths = ProjectPaths.resolve(code_root=Path(__file__).resolve().parents[2], mode=context.mode)
    store = AssetStore(paths.assets, create=False)
    return MissionInput(context, role, store.open_for_verification(expected['sha256'],
                                                                 expected_size=expected['size_bytes']))


def encode_mission_fd(selected):
    return canonical_bytes({'fd': selected.stream.fileno(), 'role': selected.role}).decode()


def consume_mission_input(context, role, *, environ=None, require_descriptor=False):
    environment = os.environ if environ is None else environ
    raw = environment.pop(MISSION_INPUT_FD_ENV, None)
    if raw is None:
        if require_descriptor:
            raise ValueError('Supervised mission input descriptor is missing')
        return open_selected_mission_input(context, role) if context is not None else None
    if not isinstance(raw, str) or len(raw) > 256:
        raise ValueError('Invalid inherited mission input')
    payload = decode_json(raw.encode())
    if (not isinstance(payload, dict) or set(payload) != {'fd', 'role'}
            or type(payload['fd']) is not int or not 3 <= payload['fd'] <= 2**31 - 1):
        raise ValueError('Invalid inherited mission input')
    descriptor, stream = payload['fd'], None
    try:
        _require_identity(context)
        if payload['role'] != role:
            raise ValueError('Inherited mission input differs from the requested mission role')
        expected = context.mission_asset(role)
        if expected is None:
            raise ValueError('No selected input for this managed mission')
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_size != expected['size_bytes']
                or os.lseek(descriptor, 0, os.SEEK_CUR) != 0
                or fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY):
            raise ValueError('Expected a bounded readonly mission descriptor')
        stream = os.fdopen(descriptor, 'rb')
        checksum, size = hashlib.sha256(), 0
        while chunk := stream.read(min(1024 * 1024, expected['size_bytes'] + 1 - size)):
            size += len(chunk)
            if size > expected['size_bytes']:
                raise ValueError('Inherited mission bytes grew during verification')
            checksum.update(chunk)
        after = os.fstat(descriptor)
        if (size != before.st_size or checksum.hexdigest() != expected['sha256']
                or (before.st_mtime_ns, before.st_ctime_ns, before.st_size) != (
                    after.st_mtime_ns, after.st_ctime_ns, after.st_size)):
            raise ValueError('Inherited mission bytes differ from selected input')
        _require_identity(context)
        stream.seek(0)
        return MissionInput(context, role, stream)
    except BaseException:
        if stream is not None:
            stream.close()
        else:
            try:
                os.close(descriptor)
            except OSError:
                pass
        raise
