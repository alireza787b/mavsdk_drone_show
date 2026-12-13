import json
import os
from types import SimpleNamespace

import pytest

from src.project_data import container_boundary as docker
from src.project_data import host_instance


NODE = '11111111-2222-4333-8444-555555555555'
ENGINE = '5bd71896-c213-4919-a2d2-2f4b1b9eebbb'
BOOT = '2a5a03f6-8972-4111-a42b-da2b76357f8f'
GENERATION = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
CONTAINER = 'ab' * 32


@pytest.fixture
def slot(tmp_path, monkeypatch):
    monkeypatch.delenv('MDS_CONTAINER_LAUNCH_FILE', raising=False)
    root = tmp_path / 'slot-data'
    root.mkdir()
    path = tmp_path / 'launch' / 'binding.json'
    path.parent.mkdir()
    identity = {'runtime_mode': 'sitl', 'node_uuid': NODE, 'hw_id': 1}
    launch = dict(version=1, engine_id=ENGINE, container_id=CONTAINER, node_uuid=NODE, data_root=str(root))
    path.write_text(json.dumps(launch))
    stat = '1 (init with ) parens) S ' + '0 ' * 18 + '345 ' + '0 ' * 20
    proc = {'/proc/1/stat': stat, '/proc/sys/kernel/random/boot_id': BOOT + '\n'}
    monkeypatch.setattr(docker.os, 'fstatvfs', lambda fd: SimpleNamespace(f_flag=os.ST_RDONLY))
    monkeypatch.setattr(docker, '_read_proc', proc.__getitem__)
    monkeypatch.setattr(docker, '_pid_namespace', lambda _: (5, 4026532488))
    stopped = dict(launch, generation=GENERATION, pid_mode='', privileged=False,
                   state=dict(Status='exited', Pid=0, Running=False, Restarting=False, Paused=False,
                              FinishedAt='2026-12-13T23:59:49.413503298Z'),
                   mount=dict(Type='bind', Source=str(root), Destination=str(root), RW=True))
    return SimpleNamespace(root=root, path=path, identity=identity, launch=launch, proc=proc, stopped=stopped)


def test_unmanaged_without_launch_binding(slot):
    slot.proc.clear()
    assert docker.capture_container_boundary(slot.identity, slot.root) is None


def test_capture_from_host_file(slot, monkeypatch):
    monkeypatch.setenv('MDS_CONTAINER_LAUNCH_FILE', str(slot.path))
    capture = docker.capture_container_boundary(slot.identity, slot.root)
    assert capture == dict(slot.launch, kind='docker-private-pid', boot_id=BOOT,
                           pid_ns_dev=5, pid_ns_ino=4026532488, init_start_ticks=345)


def test_capture_rereads_selected_live_device_attribute(slot, monkeypatch, tmp_path):
    provider = 'dmi-product-uuid'
    directory = tmp_path / 'device-bind'
    directory.mkdir()
    path = directory / provider
    monkeypatch.setattr(host_instance, '_CONTAINER_DIR', directory)
    slot.launch.update(host_identity_provider=provider, host_instance={'provider': provider, 'sha256': 'a' * 64})
    slot.path.write_text(json.dumps(slot.launch))
    path.write_text('9DaB0D85-6A0D-42BB-A1A1-F7C5E05C83E2\n')
    first = docker.capture_container_boundary(slot.identity, slot.root, slot.path)
    assert first['host_identity_provider'] == provider
    assert first['host_instance'] != slot.launch['host_instance']

    path.write_text('9b6ad246-2960-48b3-aeb6-cc172f0a8c0c\n')
    second = docker.capture_container_boundary(slot.identity, slot.root, slot.path)
    assert second['host_instance'] != first['host_instance']
    slot.stopped['host_identity_provider'] = provider
    assert docker.verify_stopped_container(second, slot.stopped, slot.identity, slot.root) == 'docker-private-pid-exited'

    path.unlink()
    third = docker.capture_container_boundary(slot.identity, slot.root, slot.path)
    assert third['host_identity_provider'] == provider
    assert 'host_instance' not in third


@pytest.mark.parametrize('content', ['{', '[]', 'null', ' ' * 4097, b'\xff'])
def test_capture_rejects_broken_launch_file(slot, content):
    slot.path.write_bytes(content if isinstance(content, bytes) else content.encode())
    with pytest.raises(ValueError):
        docker.capture_container_boundary(slot.identity, slot.root, slot.path)


def test_capture_rejects_writable_or_missing_launch_file(slot, monkeypatch):
    monkeypatch.setattr(docker.os, 'fstatvfs', lambda fd: SimpleNamespace(f_flag=0))
    with pytest.raises(ValueError, match='read-only'):
        docker.capture_container_boundary(slot.identity, slot.root, slot.path)
    monkeypatch.setattr(docker.os, 'fstatvfs', lambda fd: SimpleNamespace(f_flag=os.ST_RDONLY))
    slot.path.unlink()
    monkeypatch.setenv('MDS_CONTAINER_LAUNCH_FILE', str(slot.path))
    with pytest.raises(FileNotFoundError):
        docker.capture_container_boundary(slot.identity, slot.root)


def test_capture_rejects_file_symlink(slot):
    actual = slot.path.with_name('actual.json')
    slot.path.rename(actual)
    slot.path.symlink_to(actual)
    with pytest.raises(OSError):
        docker.capture_container_boundary(slot.identity, slot.root, slot.path)


def test_capture_rejects_fifo_without_blocking(slot):
    slot.path.unlink()
    os.mkfifo(slot.path)
    with pytest.raises(ValueError):
        docker.capture_container_boundary(slot.identity, slot.root, slot.path)


@pytest.mark.parametrize('name,value', [
    ('version', True), ('container_id', 'a' * 12), ('container_id', '0' * 64), ('engine_id', ' remote '),
    ('node_uuid', 'invalid'), ('node_uuid', '66666666-6666-4666-8666-666666666666'),
    ('data_root', 'relative'), ('data_root', '/'), ('data_root', '/tmp/other-slot'),
    ('host_identity_provider', None), ('host_identity_provider', '../other'),
])
def test_capture_rejects_wrong_launch_binding(slot, name, value):
    slot.path.write_text(json.dumps(dict(slot.launch, **{name: value})))
    with pytest.raises(ValueError):
        docker.capture_container_boundary(slot.identity, slot.root, slot.path)


def test_capture_rejects_real_slot_and_root_alias(slot):
    with pytest.raises(ValueError):
        docker.capture_container_boundary(dict(slot.identity, runtime_mode='real'), slot.root, slot.path)
    alias = slot.root.with_name('alias')
    alias.symlink_to(slot.root, target_is_directory=True)
    with pytest.raises(ValueError):
        docker.capture_container_boundary(slot.identity, alias, slot.path)


def test_capture_rejects_unconfirmed_pid_namespace(slot, monkeypatch):
    monkeypatch.setattr(docker, '_pid_namespace', lambda pid: (5, 99 if pid == 'self' else 100))
    with pytest.raises(ValueError, match='namespace'):
        docker.capture_container_boundary(slot.identity, slot.root, slot.path)


@pytest.mark.parametrize('value', ['unreadable', '2 (not init) S 31', '1 (truncated) S 41'])
def test_capture_rejects_invalid_pid1_start_ticks(slot, value):
    slot.proc['/proc/1/stat'] = value
    with pytest.raises(ValueError, match='PID 1'):
        docker.capture_container_boundary(slot.identity, slot.root, slot.path)


@pytest.fixture
def claimed(slot):
    return docker.capture_container_boundary(slot.identity, slot.root, slot.path)


def test_verify_stopped_exact_container(slot, claimed):
    assert docker.verify_stopped_container(claimed, slot.stopped, slot.identity, slot.root) == 'docker-private-pid-exited'


@pytest.mark.parametrize('key,value', [
    ('version', 0), ('engine_id', 'different-engine'), ('container_id', 'b' * 64),
    ('node_uuid', '66666666-6666-4666-8666-666666666666'), ('data_root', '/tmp/other-slot'),
    ('pid_mode', 'host'), ('pid_mode', 'container:other'), ('privileged', True),
    ('generation', 'invalid'), ('state', None), ('mount', None),
])
def test_verify_rejects_mismatched_host_binding(slot, claimed, key, value):
    slot.stopped[key] = value
    with pytest.raises(ValueError):
        docker.verify_stopped_container(claimed, slot.stopped, slot.identity, slot.root)


@pytest.mark.parametrize('key,value', [
    ('Status', 'running'), ('Status', 'dead'), ('Running', True), ('Restarting', True), ('Paused', True),
    ('Pid', 43), ('Pid', False), ('FinishedAt', '0001-01-01T00:00:00Z'), ('FinishedAt', '2026-02-31T12:00:00Z'),
    ('FinishedAt', '2026-12-13'), ('FinishedAt', '2026-12-13T23:00:00'),
])
def test_verify_rejects_nonterminal_host_state(slot, claimed, key, value):
    slot.stopped['state'][key] = value
    with pytest.raises(ValueError):
        docker.verify_stopped_container(claimed, slot.stopped, slot.identity, slot.root)


@pytest.mark.parametrize('key,value', [
    ('Type', 'volume'), ('RW', False), ('Source', '/tmp/other-slot'), ('Destination', '/tmp/other-slot'),
])
def test_verify_rejects_unbound_storage(slot, claimed, key, value):
    slot.stopped['mount'][key] = value
    with pytest.raises(ValueError):
        docker.verify_stopped_container(claimed, slot.stopped, slot.identity, slot.root)


@pytest.mark.parametrize('key,value', [
    ('kind', 'systemd'), ('pid_ns_dev', 0), ('pid_ns_ino', True), ('init_start_ticks', -1),
    ('boot_id', 'abadf00d-abcd-4abc-8abc-0123456789ab'),
])
def test_verify_rejects_unverified_claim(slot, claimed, key, value):
    claimed[key] = value
    with pytest.raises(ValueError):
        docker.verify_stopped_container(claimed, slot.stopped, slot.identity, slot.root)
