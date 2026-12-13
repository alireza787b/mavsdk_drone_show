import gzip
from io import BytesIO
import tarfile
from types import SimpleNamespace

from docker.errors import NotFound
import pytest

from src.project_data import sitl_log_tail as logs


MANAGED = '/var/lib/private-slot/sitl/logs/startup_sitl.log'
LEGACY = '/root/mavsdk_drone_show/logs/startup_sitl.log'
ENV = {'MDS_DATA_ROOT': '/var/lib/private-slot', 'MDS_CONTAINER_LAUNCH_FILE': '/run/mds-container/launch.json'}


def tar(*members):
    with BytesIO() as raw:
        with tarfile.open(fileobj=raw, mode='w') as archive:
            for name, value, kind in members:
                item = tarfile.TarInfo(name)
                item.type = kind
                if kind == tarfile.REGTYPE:
                    item.size = len(value)
                    archive.addfile(item, BytesIO(value))
                else:
                    item.linkname = 'target'
                    archive.addfile(item)
        return raw.getvalue()


def regular(data, name='startup_sitl.log'):
    return data, tar((name, data, tarfile.REGTYPE))


class Container:
    def __init__(self, files, *, running=False):
        self.files = files
        self.attrs = {'State': {'Running': running}}
        self.lookups = []
        self.execs = []
        self.closed = []

    def get_archive(self, path, *, chunk_size, encode_stream):
        assert chunk_size <= 64 * 1024 and not encode_stream
        self.lookups.append(path)
        if path not in self.files:
            raise NotFound('Missing fixture log')
        payload, archive = self.files[path]

        def stream():
            try:
                for start in range(0, len(archive), 1024):
                    yield archive[start:start+1024]
            finally:
                self.closed.append(path)

        return stream(), {'name': path.rsplit('/', 1)[-1], 'size': len(payload), 'linkTarget': ''}

    def exec_run(self, command):
        self.execs.append(command)
        return SimpleNamespace(exit_code=0, output=b'live\n')


def test_stopped_managed_startup_sentinel_takes_priority():
    container = Container({MANAGED: regular(b'initial\nmanaged sentinel\nactual failure\n'),
                           LEGACY: regular(b'legacy\n')})
    assert next(logs.iter_sitl_log_tails(container, ENV, tail_lines=2)) == (
        'startup_sitl.log', ['managed sentinel', 'actual failure'])
    assert container.lookups == [MANAGED] and container.execs == []
    assert container.closed == [MANAGED]


def test_legacy_and_component_fallback_remain_available():
    component = '/opt/mds/logs/coordinator.log'
    startup = '/opt/mds/logs/startup_sitl.log'
    container = Container({startup: regular(b'legacy\n'),
                           component: regular(b'first\nsecond\nlast\n', 'coordinator.log')})
    assert list(logs.iter_sitl_log_tails(container, {'MDS_BASE_DIR': '/opt/mds'}, tail_lines=2, component_lines=1)) == [
        ('startup_sitl.log', ['legacy']), ('coordinator.log', ['last'])]
    assert container.lookups[:2] == [startup, component] and container.execs == []


@pytest.mark.parametrize('bad_root', ['relative', '/', '/var/lib/../unexpected'])
def test_invalid_managed_path_falls_back_to_checkout(bad_root):
    env = dict(ENV, MDS_DATA_ROOT=bad_root)
    container = Container({LEGACY: regular(b'legacy\n')})
    assert next(logs.iter_sitl_log_tails(container, env, tail_lines=1)) == ('startup_sitl.log', ['legacy'])
    assert container.lookups == [LEGACY]


def test_plain_data_root_does_not_select_managed_log():
    container = Container({MANAGED: regular(b'other\n'), LEGACY: regular(b'legacy\n')})
    assert next(logs.iter_sitl_log_tails(container, {'MDS_DATA_ROOT': ENV['MDS_DATA_ROOT']}, tail_lines=1)) == (
        'startup_sitl.log', ['legacy'])
    assert container.lookups == [LEGACY]


@pytest.mark.parametrize('members', [
    (('../startup_sitl.log', b'bad', tarfile.REGTYPE),),
    (('/startup_sitl.log', b'bad', tarfile.REGTYPE),),
    (('startup_sitl.log', b'', tarfile.SYMTYPE),),
    (('startup_sitl.log', b'', tarfile.LNKTYPE),),
    (('other.log', b'bad', tarfile.REGTYPE),),
    (('startup_sitl.log', b'bad', tarfile.REGTYPE), ('extra.log', b'extra', tarfile.REGTYPE)),
])
def test_unsafe_archive_is_discarded_without_exec(members):
    container = Container({MANAGED: (b'', tar(*members)), LEGACY: regular(b'fallback\n')}, running=True)
    assert next(logs.iter_sitl_log_tails(container, ENV, tail_lines=1)) == ('startup_sitl.log', ['fallback'])
    assert container.execs == []


def test_compressed_archive_is_rejected(monkeypatch):
    payload, archive = regular(b'managed\n')
    container = Container({MANAGED: (payload, gzip.compress(archive))})
    assert list(logs.iter_sitl_log_tails(container, ENV, tail_lines=1)) == []
    assert container.execs == []


def test_metadata_size_cap_rejects_stopped_archive_early(monkeypatch):
    monkeypatch.setattr(logs, '_MAX_FILE_BYTES', 32)
    container = Container({MANAGED: regular(b'a' * 33), LEGACY: regular(b'fallback\n')})
    assert next(logs.iter_sitl_log_tails(container, ENV, tail_lines=1)) == ('startup_sitl.log', ['fallback'])
    assert container.execs == []


def test_uncompressed_stream_cap_is_enforced_and_closes_response(monkeypatch):
    monkeypatch.setattr(logs, '_MAX_ARCHIVE_BYTES', 15 * 1024)
    container = Container({MANAGED: (b'', b'x' * (20 * 1024)), LEGACY: regular(b'fallback\n')})
    assert next(logs.iter_sitl_log_tails(container, ENV, tail_lines=1)) == ('startup_sitl.log', ['fallback'])
    assert container.closed == [MANAGED, LEGACY]


def test_declared_member_size_cap_is_independent_of_reported_size(monkeypatch):
    monkeypatch.setattr(logs, '_MAX_FILE_BYTES', 32)
    container = Container({MANAGED: (b'', regular(b'a' * 33)[1]), LEGACY: regular(b'fallback\n')})
    assert next(logs.iter_sitl_log_tails(container, ENV, tail_lines=1)) == ('startup_sitl.log', ['fallback'])


def test_running_container_may_use_bounded_exec_when_archive_unavailable():
    container = Container({}, running=True)
    assert next(logs.iter_sitl_log_tails(container, ENV, tail_lines=1)) == ('startup_sitl.log', ['live'])
    command, = container.execs
    assert command[-3] == MANAGED and command[-2:] == ['1', str(logs._MAX_TAIL_BYTES)]
    assert 'tail -c' in command[2]


def test_stopped_missing_containers_never_try_exec():
    container = Container({})
    assert list(logs.iter_sitl_log_tails(container, ENV, tail_lines=2)) == []
    assert container.lookups[:2] == [MANAGED, LEGACY] and not container.execs


def test_stopped_default_five_megabyte_log_remains_readable():
    payload = b'x' * (5 * 1024 * 1024) + b'\nlast startup failure\n'
    container = Container({MANAGED: regular(payload)})
    assert next(logs.iter_sitl_log_tails(container, ENV, tail_lines=1)) == (
        'startup_sitl.log', ['last startup failure'])
    assert not container.execs
