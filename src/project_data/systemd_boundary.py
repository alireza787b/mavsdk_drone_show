"""Capture and verify the host systemd cgroup for a converted companion unit."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import pwd
import re
import subprocess
from uuid import UUID


_PROPERTIES = ('Id LoadState Slice Delegate User NoNewPrivileges AmbientCapabilities '
               'KillMode SendSIGKILL FinalKillSignal ControlGroup InvocationID '
               'ActiveState SubState MainPID ControlPID Job').split()
_UNIT = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_:.@-]*\.service')
_FORBIDDEN_CAPABILITIES = {
    'cap_chown': 0, 'cap_dac_override': 1, 'cap_fowner': 3, 'cap_setuid': 7,
    'cap_sys_ptrace': 19, 'cap_sys_admin': 21,
}
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _read_text(path):
    return Path(path).read_text()


def _show_unit(unit):
    command = ['/usr/bin/systemctl', '--system', '--no-pager', '--all', 'show',
               *[f'--property={name}' for name in _PROPERTIES], '--', unit]
    try:
        result = subprocess.run(command, env={'LC_ALL': 'C'}, capture_output=True,
                                text=True, check=True, timeout=5)
    except subprocess.SubprocessError as exc:
        raise ValueError(f'Cannot query the local system manager for {unit}') from exc
    return dict(line.split('=', 1) for line in result.stdout.splitlines())


def _unit_group(unit):
    if not isinstance(unit, str) or not _UNIT.fullmatch(unit):
        raise ValueError('Expected a canonical systemd service unit')
    return f'/system.slice/{unit}'


def _service_user(props, unit):
    expected = dict(Id=unit, LoadState='loaded', Slice='system.slice', Delegate='no',
                    NoNewPrivileges='yes', KillMode='control-group', SendSIGKILL='yes',
                    FinalKillSignal='9')
    for key, value in expected.items():
        if props.get(key) != value:
            raise ValueError(f'Unexpected systemd property for {unit}: {key}')
    username = props.get('User', '')
    try:
        uid = int(username) if username.isdecimal() else pwd.getpwnam(username).pw_uid
    except KeyError:
        uid = 0
    ambient = props.get('AmbientCapabilities')
    if not username or uid <= 0 or ambient is None or _FORBIDDEN_CAPABILITIES.keys() & set(ambient.lower().split()):
        raise ValueError('The systemd service identity can move tasks outside its cgroup')
    return uid


def _id(value, *, hyphenated=False):
    try:
        identity = UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError('Missing or malformed systemd boundary identity') from exc
    if identity.int == 0 or value != (str(identity) if hyphenated else identity.hex):
        raise ValueError('Missing or malformed systemd boundary identity')
    return value


def _self_cgroup():
    content = _read_text('/proc/self/cgroup').splitlines()
    if len(content) != 1 or not content[0].startswith('0::/'):
        raise ValueError('Expected a unified cgroup membership')
    path = content[0][3:]
    if path != '/' and any(part in ('', '.', '..') for part in path.split('/')[1:]):
        raise ValueError('Malformed unified cgroup path')
    return path


def _host():
    if _read_text('/proc/1/cgroup').strip() != '0::/init.scope':
        raise ValueError('Expected the host system manager in the unified cgroup hierarchy')
    namespace = os.stat('/proc/self/ns/cgroup')
    return dict(machine_id=_id(_read_text('/etc/machine-id').strip()),
                boot_id=_id(_read_text('/proc/sys/kernel/random/boot_id').strip(), hyphenated=True),
                cgroup_ns_dev=namespace.st_dev, cgroup_ns_ino=namespace.st_ino)


def _unescape_mount_path(value):
    return Path(re.sub(r'\\([0-7]{3})', lambda match: chr(int(match.group(1), 8)), value))


def _mount(group):
    mounts = []
    for line in _read_text('/proc/self/mountinfo').splitlines():
        mount, _, filesystem = line.partition(' - ')
        fields, filesystem = mount.split(), filesystem.split()
        if len(fields) < 6 or len(filesystem) < 3:
            raise ValueError('Malformed mount information for the cgroup2 hierarchy')
        mounts.append((fields, filesystem[0]))
    cgroup_mounts = [fields for fields, fs in mounts if fs == 'cgroup2']
    if len(cgroup_mounts) != 1 or cgroup_mounts[0][3] != '/':
        raise ValueError('Expected one full cgroup2 mount')
    fields = cgroup_mounts[0]
    root = _unescape_mount_path(fields[4])
    if not root.is_absolute():
        raise ValueError('Expected an absolute cgroup2 mount path')
    target = root / group[1:]
    for other, _ in mounts:
        if other is fields:
            continue
        mountpoint = _unescape_mount_path(other[4])
        if mountpoint == root or (mountpoint.is_relative_to(root)
                                  and (target.is_relative_to(mountpoint) or mountpoint.is_relative_to(target))):
            raise ValueError('Unexpected mount over the verified cgroup path')
    major, minor = (int(value) for value in fields[2].split(':'))
    return root, int(fields[0]), os.makedev(major, minor)


def _require_manager_owned(info):
    if info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError('The cgroup path permits non-manager writes')


@contextmanager
def _open_group(group):
    root, mount_id, dev = _mount(group)
    with ExitStack() as stack:
        fd = os.open(root, _DIRECTORY)
        stack.callback(os.close, fd)
        root_info = os.fstat(fd)
        hierarchy = dict(mount_path=str(root), mount_id=mount_id, mount_dev=dev,
                         mount_ino=root_info.st_ino)
        for component in (*group[1:].split('/'), None):
            info = os.fstat(fd)
            if info.st_dev != dev:
                raise ValueError('Cgroup directory lies on a different mount')
            _require_manager_owned(info)
            for name in ('cgroup.procs', 'cgroup.threads'):
                _require_manager_owned(os.stat(name, dir_fd=fd, follow_symlinks=False))
            if component is None:
                break
            try:
                fd = os.open(component, _DIRECTORY, dir_fd=fd)
            except FileNotFoundError:
                yield hierarchy, None
                return
            stack.callback(os.close, fd)
        yield hierarchy, fd


def _read_at(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)
    with os.fdopen(fd) as entry:
        return entry.read()


def capture_systemd_boundary(*, provider_hint=None) -> dict | None:
    """Record verified systemd containment before native admission."""
    invocation = os.environ.get('INVOCATION_ID')
    if invocation is None:
        return None
    group = _self_cgroup()
    # Shells/scopes and containers can inherit INVOCATION_ID from their launcher.
    # This supplies no service authority; their process retirement stays unmanaged.
    if group == '/' or group.endswith('.scope') or group.startswith('/user.slice/'):
        return None
    invocation = _id(invocation)
    unit = group.rsplit('/', 1)[-1]
    if group != _unit_group(unit):
        raise ValueError('Expected a dedicated service cgroup in system.slice')
    props = _show_unit(unit)
    uid = _service_user(props, unit)
    pid = str(os.getpid())
    if (props.get('ControlGroup'), props.get('InvocationID'), props.get('MainPID')) != (group, invocation, pid):
        raise ValueError('Native entry does not match the local systemd invocation')
    status = dict(line.split(':', 1) for line in _read_text('/proc/self/status').splitlines() if ':' in line)
    permitted = int(status.get('CapPrm', '-1'), 16)
    if (os.getresuid() != (uid, uid, uid) or status.get('NoNewPrivs', '').strip() != '1'
            or permitted & sum(1 << bit for bit in _FORBIDDEN_CAPABILITIES.values())):
        raise ValueError('The native process can obtain permissions to move tasks outside the cgroup')
    host = _host()
    with _open_group(group) as (hierarchy, fd):
        if fd is None or pid not in _read_at(fd, 'cgroup.procs').splitlines():
            raise ValueError('Native entry is absent from the verified systemd cgroup')
        info = os.fstat(fd)
        boundary = dict(version=1, kind='systemd-cgroup2', unit=unit, invocation_id=invocation,
                        cgroup=group, cgroup_dev=info.st_dev, cgroup_ino=info.st_ino, **host, **hierarchy)
    from .host_instance import read_systemd_instance
    if instance := read_systemd_instance(provider_hint=provider_hint):
        boundary['host_instance'] = instance
    return boundary


def _require_stopped_unit(unit, group):
    props = _show_unit(unit)
    _service_user(props, unit)
    # A stop timeout can mark the unit failed after the manager finishes killing it.
    state = props.get('ActiveState'), props.get('SubState')
    if (state not in {('inactive', 'dead'), ('failed', 'failed')}
            or (props.get('MainPID'), props.get('ControlPID'), props.get('Job')) != ('0', '0', '')
            or props.get('ControlGroup') not in ('', group)):
        raise ValueError('The system manager has not stopped the expected unit')


def verify_stopped_systemd(boundary, expected_unit) -> str:
    """Verify stopped containment under the caller's host maintenance lock."""
    group = _unit_group(expected_unit)
    if (not isinstance(boundary, dict) or type(boundary.get('version')) is not int
            or boundary['version'] != 1 or boundary.get('kind') != 'systemd-cgroup2'
            or boundary.get('unit') != expected_unit or boundary.get('cgroup') != group):
        raise ValueError('No verified containment for the installed systemd unit')
    _id(boundary.get('invocation_id'))
    for key in ('cgroup_dev', 'cgroup_ino'):
        if type(boundary.get(key)) is not int or boundary[key] <= 0:
            raise ValueError('Malformed recorded cgroup directory identity')

    host = _host()
    if any(type(boundary.get(key)) != type(value) or boundary[key] != value for key, value in host.items()):
        raise ValueError('The recorded host, boot or cgroup namespace changed')
    observer = _self_cgroup()
    if observer == group or observer.startswith(group + '/'):
        raise ValueError('Verify the stopped cgroup from outside the service')

    _require_stopped_unit(expected_unit, group)
    with _open_group(group) as (hierarchy, fd):
        # A service mount namespace (for example PrivateTmp) can renumber the same cgroup2 mount.
        hierarchy.pop('mount_id')
        if (any(type(boundary.get(key)) != type(value) or boundary[key] != value for key, value in hierarchy.items())
                or boundary['cgroup_dev'] != hierarchy['mount_dev']):
            raise ValueError('The recorded cgroup2 mount changed')
        method = 'systemd-cgroup2-removed'
        if fd is not None:
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != (boundary['cgroup_dev'], boundary['cgroup_ino']):
                raise ValueError('The recorded systemd cgroup directory was replaced')
            events = _read_at(fd, 'cgroup.events').splitlines()
            population = [entry for entry in (line.split() for line in events) if entry[:1] == ['populated']]
            if population != [['populated', '0']]:
                raise ValueError('The recorded systemd cgroup is populated or unreadable')
            method = 'systemd-cgroup2-empty'
    _require_stopped_unit(expected_unit, group)
    return method
