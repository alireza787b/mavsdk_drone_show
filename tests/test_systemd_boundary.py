import os
import shutil
from types import SimpleNamespace

import pytest

from src.project_data import systemd_boundary as systemd


UNIT = 'mds-private-companion.service'
GROUP = f'/system.slice/{UNIT}'
INVOCATION = '1' * 32


@pytest.fixture
def host(tmp_path, monkeypatch):
    root = tmp_path / 'cgroup'
    group = root / GROUP.lstrip('/')
    group.mkdir(parents=True)
    for directory in (root, group.parent, group):
        (directory / 'cgroup.procs').write_text(f'{os.getpid()}\n')
        (directory / 'cgroup.threads').touch()
    (group / 'cgroup.events').write_text('populated 1\nfrozen 0\n')
    dev = root.stat().st_dev
    mount_line = f'37 28 {os.major(dev)}:{os.minor(dev)} / {root} rw - cgroup2 cgroup2 rw\n'
    proc = {
        '/etc/machine-id': '2' * 32 + '\n',
        '/proc/sys/kernel/random/boot_id': 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\n',
        '/proc/self/cgroup': f'0::{GROUP}\n',
        '/proc/1/cgroup': '0::/init.scope\n',
        '/proc/self/mountinfo': mount_line,
        '/proc/self/status': 'NoNewPrivs:\t1\nCapPrm:\t0000000000021000\n',
    }
    props = dict(Id=UNIT, LoadState='loaded', ActiveState='active', SubState='running',
                 MainPID=str(os.getpid()), ControlPID='0', ControlGroup=GROUP, InvocationID=INVOCATION,
                 Job='', Slice='system.slice', Delegate='no', User='mds-private', NoNewPrivileges='yes',
                 AmbientCapabilities='cap_net_admin cap_sys_rawio', KillMode='control-group',
                 SendSIGKILL='yes', FinalKillSignal='9')
    monkeypatch.setenv('INVOCATION_ID', INVOCATION)
    monkeypatch.setattr(systemd, '_read_text', proc.__getitem__)
    monkeypatch.setattr(systemd, '_require_manager_owned', lambda _: None)
    monkeypatch.setattr(systemd.os, 'getresuid', lambda: (1000, 1000, 1000))
    monkeypatch.setattr(systemd.pwd, 'getpwnam', lambda _: SimpleNamespace(pw_uid=1000))

    def show(unit):
        assert unit == UNIT
        return props.copy()

    monkeypatch.setattr(systemd, '_show_unit', show)
    return SimpleNamespace(root=root, group=group, proc=proc, props=props)


@pytest.fixture
def stopped(host):
    boundary = systemd.capture_systemd_boundary()
    host.proc['/proc/self/cgroup'] = '0::/user.slice/session.scope\n'
    host.props.update(ActiveState='inactive', SubState='dead', MainPID='0', ControlGroup='',
                      InvocationID='3' * 32)
    (host.group / 'cgroup.events').write_text('populated 0\nfrozen 0\n')
    return host, boundary


def test_capture_records_verified_boundary(host):
    boundary = systemd.capture_systemd_boundary()
    assert boundary['version'] == 1
    assert boundary['kind'] == 'systemd-cgroup2'
    assert boundary['unit'] == UNIT
    assert boundary['invocation_id'] == INVOCATION
    assert boundary['cgroup'] == GROUP
    assert boundary['cgroup_dev'] == host.group.stat().st_dev
    assert boundary['cgroup_ino'] == host.group.stat().st_ino


def test_capture_records_live_instance_with_previous_provider_hint(host, monkeypatch):
    instance = {'provider': 'rpi-serial64', 'sha256': 'a' * 64}
    def read(*, provider_hint):
        assert provider_hint == instance['provider']
        return instance
    monkeypatch.setattr('src.project_data.host_instance.read_systemd_instance', read)
    assert systemd.capture_systemd_boundary(provider_hint='rpi-serial64')['host_instance'] == instance


def test_missing_instance_does_not_prevent_verified_fresh_capture(host, monkeypatch):
    monkeypatch.setattr('src.project_data.host_instance.read_systemd_instance', lambda **_: None)
    assert 'host_instance' not in systemd.capture_systemd_boundary()


def test_unmanaged_skips_platform_reads(host, monkeypatch):
    monkeypatch.delenv('INVOCATION_ID')
    host.proc.clear()
    assert systemd.capture_systemd_boundary() is None


@pytest.mark.parametrize('path', ['/', '/system.slice/session.scope',
                                 '/user.slice/user-1000.slice/session-3.scope',
                                 '/user.slice/user-1000.slice/user@1000.service/app.slice/terminal.service'])
def test_inherited_invocation_from_terminal_or_container_is_not_service_authority(host, monkeypatch, path):
    host.proc['/proc/self/cgroup'] = f'0::{path}\n'
    monkeypatch.setattr(systemd, '_show_unit', lambda _: pytest.fail('A scope is not a companion service'))
    assert systemd.capture_systemd_boundary() is None


@pytest.mark.parametrize('name,value', [
    ('Id', 'some-other.service'), ('ControlGroup', '/system.slice/some-other.service'),
    ('InvocationID', '2' * 32), ('MainPID', '1'), ('LoadState', 'not-found'),
    ('Delegate', 'yes'), ('Slice', 'other.slice'), ('User', '0'), ('User', ''),
    ('NoNewPrivileges', 'no'), ('AmbientCapabilities', 'cap_net_admin cap_sys_admin'),
    ('KillMode', 'process'), ('SendSIGKILL', 'no'), ('FinalKillSignal', '6'),
])
def test_capture_rejects_unbound_or_movable_service(host, name, value):
    host.props[name] = value
    with pytest.raises(ValueError):
        systemd.capture_systemd_boundary()


@pytest.mark.parametrize('path', [
    'system.slice/mds-private-companion.service', '/system.slice/../mds-private-companion.service',
    '/system.slice//mds-private-companion.service', '/system.slice/mds-private-companion.service/',
])
def test_capture_rejects_path_outside_supported_profile(host, path):
    host.proc['/proc/self/cgroup'] = f'0::{path}\n'
    with pytest.raises(ValueError):
        systemd.capture_systemd_boundary()


@pytest.mark.parametrize('status', ['NoNewPrivs: 0\nCapPrm: 0\n', 'NoNewPrivs: 1\nCapPrm: 200000\n',
                                   'NoNewPrivs: 1\nCapPrm: 2\n'])
def test_capture_rejects_process_with_migration_privileges(host, status):
    host.proc['/proc/self/status'] = status
    with pytest.raises(ValueError):
        systemd.capture_systemd_boundary()


def test_capture_rejects_membership_mismatch(host):
    (host.group / 'cgroup.procs').write_text('1\n')
    with pytest.raises(ValueError):
        systemd.capture_systemd_boundary()


def test_manager_ownership_requires_root_and_no_other_writers():
    systemd._require_manager_owned(SimpleNamespace(st_uid=0, st_mode=0o755))
    for owner, mode in ((1000, 0o700), (0, 0o775), (0, 0o777)):
        with pytest.raises(ValueError):
            systemd._require_manager_owned(SimpleNamespace(st_uid=owner, st_mode=mode))


@pytest.mark.parametrize('control_group', ['', GROUP])
def test_retirement_accepts_matching_empty_group(stopped, control_group):
    host, boundary = stopped
    host.props['ControlGroup'] = control_group
    assert systemd.verify_stopped_systemd(boundary, UNIT) == 'systemd-cgroup2-empty'


def test_retirement_accepts_removed_group(stopped):
    host, boundary = stopped
    shutil.rmtree(host.group)
    assert systemd.verify_stopped_systemd(boundary, UNIT) == 'systemd-cgroup2-removed'


def test_retirement_accepts_removed_group_after_stop_timeout(stopped):
    host, boundary = stopped
    host.props.update(ActiveState='failed', SubState='failed', Result='timeout')
    shutil.rmtree(host.group)
    assert systemd.verify_stopped_systemd(boundary, UNIT) == 'systemd-cgroup2-removed'


def test_retirement_rejects_populated_group_after_stop_timeout(stopped):
    host, boundary = stopped
    host.props.update(ActiveState='failed', SubState='failed', Result='timeout')
    (host.group / 'cgroup.events').write_text('populated 1\n')
    with pytest.raises(ValueError, match='populated'):
        systemd.verify_stopped_systemd(boundary, UNIT)


@pytest.mark.parametrize('events', ['populated 1\nfrozen 0\n', 'populated 0\npopulated 1\n',
                                   'populated unknown\n', 'frozen 0\n'])
def test_retirement_rejects_population_without_verified_zero(stopped, events):
    host, boundary = stopped
    (host.group / 'cgroup.events').write_text(events)
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


@pytest.mark.parametrize('name,value', [
    ('ActiveState', 'activating'), ('SubState', 'auto-restart'), ('Job', '48'), ('MainPID', '45'),
    ('ControlPID', '66'), ('Id', 'other.service'), ('ControlGroup', '/system.slice/other.service'),
    ('Delegate', 'yes'), ('User', '0'), ('KillMode', 'mixed'), ('SendSIGKILL', 'no'),
    ('FinalKillSignal', '6'), ('Slice', 'other.slice'), ('LoadState', 'not-found'),
])
def test_retirement_rejects_untrusted_manager_state(stopped, name, value):
    host, boundary = stopped
    host.props[name] = value
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


@pytest.mark.parametrize('observer', [GROUP, GROUP + '/child'])
def test_retirement_rejects_observer_inside_group(stopped, observer):
    host, boundary = stopped
    host.proc['/proc/self/cgroup'] = f'0::{observer}\n'
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


@pytest.mark.parametrize('record', [{}, {'pid': 42}, {'kind': 'different'}, None])
def test_retirement_rejects_unverified_record(stopped, record):
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(record, UNIT)


def test_retirement_rejects_wrong_expected_unit(stopped):
    _, boundary = stopped
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, 'other.service')


@pytest.mark.parametrize('key,value', [
    ('version', True), ('cgroup', '/system.slice/../mds-private-companion.service'),
    ('invocation_id', '0' * 32), ('cgroup_dev', -1), ('cgroup_ino', True),
    ('cgroup_ns_ino', -1),
])
def test_retirement_rejects_malformed_record(stopped, key, value):
    _, boundary = stopped
    boundary[key] = value
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


@pytest.mark.parametrize('path,value', [
    ('/etc/machine-id', '4' * 32 + '\n'),
    ('/proc/sys/kernel/random/boot_id', 'baaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee\n'),
    ('/proc/1/cgroup', '0::/\n'),
])
def test_retirement_rejects_changed_host(stopped, path, value):
    host, boundary = stopped
    host.proc[path] = value
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


@pytest.mark.parametrize('before,after', [
    (' / ', ' /subroot '), (' - cgroup2 ', ' - tmpfs '),
])
def test_retirement_rejects_changed_mount(stopped, before, after):
    host, boundary = stopped
    host.proc['/proc/self/mountinfo'] = host.proc['/proc/self/mountinfo'].replace(before, after)
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


def test_retirement_accepts_same_hierarchy_with_different_mount_id(stopped):
    host, boundary = stopped
    host.proc['/proc/self/mountinfo'] = host.proc['/proc/self/mountinfo'].replace('37 28', '42 28')
    assert systemd.verify_stopped_systemd(boundary, UNIT) == 'systemd-cgroup2-empty'


def test_retirement_rejects_changed_mount_device(stopped):
    host, boundary = stopped
    fields = host.proc['/proc/self/mountinfo'].split(' ')
    fields[2] = '0:1' if fields[2] != '0:1' else '0:2'
    host.proc['/proc/self/mountinfo'] = ' '.join(fields)
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


def test_retirement_rejects_malformed_mount_info(stopped):
    host, boundary = stopped
    host.proc['/proc/self/mountinfo'] = '37 - cgroup2 cgroup2 rw\n'
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


def test_retirement_rechecks_manager_after_observation(stopped, monkeypatch):
    host, boundary = stopped
    snapshots = iter([host.props.copy(), dict(host.props, Job='19')])
    monkeypatch.setattr(systemd, '_show_unit', lambda _: next(snapshots))
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


def test_retirement_rejects_shadow_mount(stopped):
    host, boundary = stopped
    target = host.group.parent
    host.proc['/proc/self/mountinfo'] += f'52 37 0:80 / {target} rw - tmpfs tmpfs rw\n'
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


def test_retirement_rejects_replaced_cgroup(stopped):
    host, boundary = stopped
    host.group.rename(host.group.with_name('old'))
    shutil.copytree(host.group.with_name('old'), host.group)
    with pytest.raises(ValueError):
        systemd.verify_stopped_systemd(boundary, UNIT)


def test_retirement_rejects_symlink_in_place_of_cgroup(stopped):
    host, boundary = stopped
    host.group.rename(host.group.with_name('old'))
    host.group.symlink_to(host.group.with_name('old'), target_is_directory=True)
    with pytest.raises(OSError):
        systemd.verify_stopped_systemd(boundary, UNIT)


def test_retirement_does_not_confuse_missing_events_with_removed_group(stopped):
    host, boundary = stopped
    (host.group / 'cgroup.events').unlink()
    with pytest.raises(FileNotFoundError):
        systemd.verify_stopped_systemd(boundary, UNIT)


def test_retirement_denies_permission_errors(stopped, monkeypatch):
    _, boundary = stopped
    actual_open = systemd.os.open

    def open_path(path, *args, **kwargs):
        if path == UNIT:
            raise PermissionError(path)
        return actual_open(path, *args, **kwargs)

    monkeypatch.setattr(systemd.os, 'open', open_path)
    with pytest.raises(PermissionError):
        systemd.verify_stopped_systemd(boundary, UNIT)


def test_systemctl_uses_local_system_manager(monkeypatch):
    monkeypatch.setenv('DBUS_SYSTEM_BUS_ADDRESS', 'unix:path=/unexpected')

    def show(command, **kwargs):
        assert command[0] == '/usr/bin/systemctl'
        assert '--system' in command
        assert command[-2:] == ['--', UNIT]
        assert 'DBUS_SYSTEM_BUS_ADDRESS' not in kwargs['env']
        return SimpleNamespace(stdout=f'Id={UNIT}\nControlGroup=\n')

    monkeypatch.setattr(systemd.subprocess, 'run', show)
    assert systemd._show_unit(UNIT) == {'Id': UNIT, 'ControlGroup': ''}
