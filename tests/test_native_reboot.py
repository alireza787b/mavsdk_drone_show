from copy import deepcopy
from hashlib import sha256
import os
from types import SimpleNamespace

import pytest

from src.project_data import host_instance, native_reboot


DMI_UUID = b'4D557DDC-1384-47EC-8B0E-57FC0C95C478'
BOARD_SERIAL = b'1234A5BCDE7890F1'
PI_MACHINE_ID = b'abefc043dc3aca699bb0648bd726875d'
DMI = 'dmi-product-uuid'
PI_ID = 'rpi-machine-id'
PI_SERIAL = 'rpi-serial64'
PI_ROOT = 'rpi-root-serial'
OLD_BOOT = '1c2a062d-c92b-4e27-bab1-dd69301c9441'
NEW_BOOT = '27a4f09c-2ca5-4486-be71-629a178a39bb'


def fingerprint(provider, value):
    return {'provider': provider, 'sha256': sha256(provider.encode() + b'\x00' + value.lower()).hexdigest()}


@pytest.fixture
def hardware(tmp_path, monkeypatch):
    paths = {provider: tmp_path / 'sys' / path for provider, path in {
        PI_ID: 'dt/chosen/rpi-machine-id', PI_SERIAL: 'dt/chosen/rpi-serial64',
        PI_ROOT: 'dt/serial-number', DMI: 'dmi/product_uuid',
    }.items()}
    compatible = tmp_path / 'sys/dt/compatible'
    credential_dir = tmp_path / 'credentials'
    container_dir = tmp_path / 'binds'
    monkeypatch.setattr(host_instance, '_KERNEL_FILES', paths)
    monkeypatch.setattr(host_instance, '_COMPATIBLE_FILE', compatible)
    monkeypatch.setattr(host_instance, '_CONTAINER_DIR', container_dir)
    monkeypatch.delenv('CREDENTIALS_DIRECTORY', raising=False)

    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)

    return SimpleNamespace(paths=paths, compatible=compatible, write=write, credentials=credential_dir,
                           container=container_dir)


@pytest.mark.parametrize(('board', 'soc'), [('4-compute-module', 'bcm2711'), ('5-compute-module', 'bcm2712')])
def test_pi_prefers_firmware_id_but_honors_the_old_provider(hardware, board, soc):
    hardware.write(hardware.compatible, f'raspberrypi,{board}\0brcm,{soc}\0'.encode())
    hardware.write(hardware.paths[PI_SERIAL], BOARD_SERIAL + b'\0')
    old = host_instance.read_systemd_instance()
    hardware.write(hardware.paths[PI_ID], PI_MACHINE_ID + b'\0')
    assert host_instance.read_systemd_instance() == fingerprint(PI_ID, PI_MACHINE_ID)
    assert host_instance.read_systemd_instance(provider_hint=PI_SERIAL) == old == fingerprint(PI_SERIAL, BOARD_SERIAL)
    hardware.paths[PI_SERIAL].unlink()
    assert host_instance.read_systemd_instance(provider_hint=PI_SERIAL) is None


def test_pi_root_fallback_requires_full_width_and_has_an_independent_provider(hardware):
    hardware.write(hardware.compatible, b'raspberrypi,5-compute-module\0brcm,bcm2712\0')
    hardware.write(hardware.paths[PI_ID], b'0' * 32 + b'\0')
    hardware.write(hardware.paths[PI_ROOT], b'0000000063abcdef\0')
    assert host_instance.read_systemd_instance() is None
    hardware.write(hardware.paths[PI_ROOT], BOARD_SERIAL + b'\0')
    assert host_instance.read_systemd_instance() == fingerprint(PI_ROOT, BOARD_SERIAL)
    hardware.write(hardware.paths[PI_SERIAL], b'0000000063abcdef\0')
    assert host_instance.read_systemd_instance() == fingerprint(PI_SERIAL, b'0000000063abcdef')


def test_unrelated_device_tree_does_not_authorize_a_pi_provider(hardware):
    hardware.write(hardware.compatible, b'example,raspberrypi,5-compute-module\0brcm,bcm2712\0')
    hardware.write(hardware.paths[PI_ID], PI_MACHINE_ID + b'\0')
    assert host_instance.read_systemd_instance() is None
    assert host_instance.read_systemd_instance(provider_hint=PI_ID) is None
    assert host_instance.host_binding_provider() is None


@pytest.mark.parametrize('bad', [b'\xff', b'x' * 513, b'0' * 36, b'{4d557ddc-1384-47ec-8b0e-57fc0c95c478}',
    b'00000000-0000-0000-0000-000000000000', b'ffffffff-ffff-ffff-ffff-ffffffffffff',
    b'03000200-0400-0500-0006-000700080009', b'12345678-1234-1234-1234-123456789abc'])
def test_invalid_or_placeholder_dmi_is_unavailable(hardware, bad):
    hardware.write(hardware.paths[DMI], bad)
    assert host_instance.read_systemd_instance() is None


def test_dmi_reads_and_hashes_canonical_value_and_builds_bind_without_reading(hardware, monkeypatch):
    hardware.write(hardware.paths[DMI], DMI_UUID + b'\n')
    assert host_instance.read_systemd_instance() == fingerprint(DMI, DMI_UUID)
    monkeypatch.setattr(host_instance.os, 'open', lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError()))
    bind = host_instance.host_binding_provider()
    assert bind.provider == DMI and bind.source == str(hardware.paths[DMI].resolve())
    assert bind.destination == str(hardware.container / DMI)


def test_platform_link_parent_resolves_but_a_file_symlink_is_rejected(hardware):
    hardware.write(hardware.paths[DMI], DMI_UUID + b'\n')
    path = hardware.paths[DMI]
    alias = path.parent.parent / 'alias'
    alias.symlink_to(path.parent, target_is_directory=True)
    hardware.paths[DMI] = alias / path.name
    assert host_instance.host_binding_provider().source == str(path)
    other = path.parent / 'other'
    path.rename(other)
    path.symlink_to(other)
    assert host_instance.host_binding_provider() is None
    assert host_instance.read_systemd_instance() is None


def test_manager_credential_requires_read_only_regular_file(hardware, monkeypatch):
    path = hardware.credentials / f'mds-host-{DMI}'
    hardware.write(path, DMI_UUID + b'\n')
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(hardware.credentials))
    path.chmod(0o400)
    assert host_instance.read_systemd_instance() is None
    monkeypatch.setattr(host_instance.os, 'fstatvfs', lambda fd: SimpleNamespace(f_flag=os.ST_RDONLY))
    assert host_instance.read_systemd_instance() == fingerprint(DMI, DMI_UUID)
    path.chmod(0o600)
    assert host_instance.read_systemd_instance() is None
    path.unlink()
    os.mkfifo(path)
    assert host_instance.read_systemd_instance() is None


def test_container_reads_only_the_requested_fixed_read_only_file(hardware, monkeypatch):
    hardware.write(hardware.paths[DMI], DMI_UUID + b'\n')
    hardware.write(hardware.container / PI_SERIAL, BOARD_SERIAL + b'\0')
    assert host_instance.read_container_instance(DMI) is None
    assert host_instance.read_container_instance(str(hardware.paths[DMI])) is None
    assert host_instance.read_container_instance(PI_SERIAL) is None
    monkeypatch.setattr(host_instance.os, 'fstatvfs', lambda fd: SimpleNamespace(f_flag=os.ST_RDONLY))
    assert host_instance.read_container_instance(PI_SERIAL) == fingerprint(PI_SERIAL, BOARD_SERIAL)
    first = host_instance.read_container_instance(PI_SERIAL)
    hardware.write(hardware.container / PI_SERIAL, b'1159b10465412046\0')
    assert host_instance.read_container_instance(PI_SERIAL) != first
    file = hardware.container / PI_SERIAL
    file.unlink()
    file.symlink_to(hardware.paths[DMI])
    assert host_instance.read_container_instance(PI_SERIAL) is None


@pytest.fixture(params=['systemd-cgroup2', 'docker-private-pid'])
def boundaries(request):
    if request.param == 'systemd-cgroup2':
        stable = dict(machine_id='aa251a8e8ecb42ef8ede5f5d6e1ca276', unit='mds-companion.service',
                      cgroup='/system.slice/mds-companion.service')
        kernel_local = ('cgroup_dev', 'cgroup_ino', 'cgroup_ns_dev', 'cgroup_ns_ino', 'mount_id', 'mount_ino')
    else:
        stable = dict(engine_id='local-engine', container_id='a' * 64, data_root='/var/lib/mds/slot/data',
                      node_uuid='70193042-f8de-49b7-8569-5b7a5fe63b9d')
        kernel_local = ('pid_ns_dev', 'pid_ns_ino', 'init_start_ticks')
    base = dict(version=1, kind=request.param, host_instance=fingerprint(DMI, DMI_UUID), **stable)
    previous = dict(deepcopy(base), boot_id=OLD_BOOT, **dict.fromkeys(kernel_local, 23))
    current = dict(deepcopy(base), boot_id=NEW_BOOT, **dict.fromkeys(kernel_local, 82))
    if request.param == 'systemd-cgroup2':
        previous['invocation_id'], current['invocation_id'] = '8' * 32, '9' * 32
    return previous, current, stable


def test_different_boot_accepts_the_same_verified_manager_independent_of_kernel_local_ids(boundaries):
    previous, current, _ = boundaries
    assert native_reboot.can_retire_previous_boot(previous, current)


@pytest.mark.parametrize(('key', 'value'), [('boot_id', OLD_BOOT), ('boot_id', NEW_BOOT.upper()),
    ('boot_id', '00000000-0000-0000-0000-000000000000'), ('boot_id', None), ('version', True),
    ('kind', 'unknown'), ('host_instance', None), ('host_instance', {'provider': 'unknown', 'sha256': 'c' * 64}),
    ('host_instance', {'provider': PI_ID, 'sha256': 'c' * 64}), ('host_instance', {'provider': DMI, 'sha256': 'c' * 64})])
def test_same_boot_changed_host_unsupported_and_invalid_observations_do_not_retire(boundaries, key, value):
    previous, current, _ = boundaries
    current[key] = value
    assert not native_reboot.can_retire_previous_boot(previous, current)


def test_legacy_record_and_each_changed_manager_field_are_rejected(boundaries):
    previous, current, stable = boundaries
    no_fingerprint = {key: value for key, value in previous.items() if key != 'host_instance'}
    assert not native_reboot.can_retire_previous_boot(no_fingerprint, current)
    for key in stable:
        assert not native_reboot.can_retire_previous_boot(previous, {**current, key: 'other'})
