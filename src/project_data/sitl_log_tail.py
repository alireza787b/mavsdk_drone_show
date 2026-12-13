"""Read bounded startup and component log tails from the selected SITL container."""

from io import BytesIO
from pathlib import PurePosixPath
import tarfile


_MAX_FILE_BYTES = 8 * 1024 * 1024
_MAX_ARCHIVE_BYTES = _MAX_FILE_BYTES + 64 * 1024
_MAX_TAIL_BYTES = 64 * 1024
_STARTUP = 'startup_sitl.log'
_DEFAULT_BASE = PurePosixPath('/root/mavsdk_drone_show')
_COMPONENTS = ('coordinator.log', 'sitl_simulation.log', 'mavlink_router.log')
_LOG_ENV = {'MDS_BASE_DIR', 'MDS_DATA_ROOT', 'MDS_CONTAINER_LAUNCH_FILE'}


def sitl_log_environment(container):
    config = (container.attrs or {}).get('Config') or {}
    return {key: value for key, separator, value in (entry.partition('=') for entry in config.get('Env') or [])
            if separator and key in _LOG_ENV}


def _absolute_path(value):
    if not isinstance(value, str) or not value.startswith('/') or value.startswith('//') or '\x00' in value:
        return None
    path = PurePosixPath(value)
    if path == PurePosixPath('/') or '..' in path.parts:
        return None
    return path


def _text_tail(data, limit):
    content = data[-_MAX_TAIL_BYTES:].decode('utf-8', errors='replace')
    return [line for line in content.splitlines() if line][-limit:]


def _archive_tail(container, path, limit):
    get_archive = getattr(container, 'get_archive', None)
    if get_archive is None:
        return None
    try:
        chunks, details = get_archive(str(path), chunk_size=64 * 1024, encode_stream=False)
    except Exception:
        return None
    try:
        size = details.get('size') if isinstance(details, dict) else None
        if type(size) is not int or size < 0 or details.get('name') != path.name or details.get('linkTarget'):
            return []
        if size > _MAX_FILE_BYTES:
            return None
        with BytesIO() as raw:
            for chunk in chunks:
                if raw.tell() + len(chunk) > _MAX_ARCHIVE_BYTES:
                    return []
                raw.write(chunk)
            raw.seek(0)
            with tarfile.open(fileobj=raw, mode='r:') as archive:
                member = archive.next()
                if (member is None or member.name != path.name or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE)
                        or member.sparse or not 0 <= member.size <= _MAX_FILE_BYTES):
                    return []
                if archive.next() is not None or any(raw.getbuffer()[archive.offset:]):
                    return []
                with archive.extractfile(member) as source:
                    return _text_tail(source.read(), limit)
    except (OSError, ValueError, tarfile.TarError):
        return []
    finally:
        close = getattr(chunks, 'close', None)
        if close is not None:
            close()


def _container_file_tail(container, path, limit):
    lines = _archive_tail(container, path, limit)
    if lines is not None:
        return lines
    state = (container.attrs or {}).get('State') or {}
    if state.get('Running', state.get('Status') == 'running') is not True:
        return []
    command = ['/bin/sh', '-c', 'if [ -f "$1" ] && [ ! -L "$1" ]; then tail -n "$2" -- "$1" | tail -c "$3"; fi',
               'mds-log-tail', str(path), str(limit), str(_MAX_TAIL_BYTES)]
    try:
        result = container.exec_run(command)
    except Exception:
        return []
    output = getattr(result, 'output', None)
    if getattr(result, 'exit_code', None) != 0 or not isinstance(output, (bytes, bytearray)):
        return []
    return _text_tail(output, limit)


def iter_sitl_log_tails(container, env, *, tail_lines, component_lines=None):
    """Yield the managed or legacy startup tail, then the existing component tails."""
    startup_limit = min(1000, max(1, int(tail_lines)))
    component_limit = startup_limit if component_lines is None else min(1000, max(1, int(component_lines)))
    base = _absolute_path(env.get('MDS_BASE_DIR')) or _DEFAULT_BASE
    data = _absolute_path(env.get('MDS_DATA_ROOT'))
    startup_paths = [base / 'logs' / _STARTUP]
    if data is not None and env.get('MDS_CONTAINER_LAUNCH_FILE') == '/run/mds-container/launch.json':
        startup_paths.insert(0, data / 'sitl' / 'logs' / _STARTUP)
    for path in startup_paths:
        lines = _container_file_tail(container, path, startup_limit)
        if lines:
            yield _STARTUP, lines
            break
    for name in _COMPONENTS:
        lines = _container_file_tail(container, base / 'logs' / name, component_limit)
        if lines:
            yield name, lines
