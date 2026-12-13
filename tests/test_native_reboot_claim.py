"""A verified new kernel boot releases process custody, never command receipts."""
import asyncio
from copy import deepcopy
import json
from uuid import uuid4

import pytest

from tests.test_container_retirement import container_run


@pytest.mark.parametrize('case,expected', [('reboot', True), ('same_boot', False),
    ('different_host', False), ('different_container', False), ('old_record', False), ('stopping', False)])
def test_installed_claim_preserves_history_and_checks_reboot_boundary(container_run, monkeypatch, case, expected):
    from src import companion_service as service
    paths, identity, _, custody, previous, _ = container_run
    custody.finish(custody.status()['generation'])
    previous.update(boot_id=str(uuid4()), host_instance={'provider': 'dmi-product-uuid', 'sha256': 'a' * 64})
    current = deepcopy(previous)
    current.update(boot_id=str(uuid4()), pid_ns_ino=previous['pid_ns_ino'] + 1,
                   init_start_ticks=previous['init_start_ticks'] + 100)
    if case == 'same_boot':
        current['boot_id'] = previous['boot_id']
    if case == 'different_host':
        current['host_instance']['sha256'] = 'b' * 64
    if case == 'different_container':
        current['container_id'] = 'cd' * 32
    if case == 'old_record':
        previous.pop('host_instance')
    old_generation = str(uuid4())
    assert custody.begin(old_generation, containment={'container': previous, 'systemd': None})
    before = custody.status()
    monkeypatch.setattr('src.project_data.systemd_boundary.capture_systemd_boundary', lambda **_: None)
    monkeypatch.setattr('src.project_data.container_boundary.capture_container_boundary', lambda *_: current)
    monkeypatch.setattr(service, 'load_node_identity', lambda: identity)
    monkeypatch.setattr(service, '_installed_paths', lambda: paths)
    monkeypatch.setenv('MDS_CONTAINER_LAUNCH_FILE', '/run/mds-container/launch.json')
    stop = asyncio.Event()
    if case == 'stopping':
        stop.set()
    generation = str(uuid4())
    claimed, snapshot = service._claim_native(custody, generation, stop)
    assert claimed is expected
    assert snapshot['generation'] == (generation if expected else old_generation)
    if not expected:
        assert snapshot == before
    assert custody.history.get('consumed')['fingerprint'] == 'original-fingerprint'


@pytest.mark.parametrize('interruption', ['none', 'stop_after_retirement', 'changed_generation'])
def test_systemd_reboot_claim_uses_recorded_provider_and_exact_custody(container_run, monkeypatch, interruption):
    from src import companion_service as service
    _, _, _, custody, _, _ = container_run
    custody.finish(custody.status()['generation'])
    previous = dict(version=1, kind='systemd-cgroup2', boot_id=str(uuid4()), machine_id=uuid4().hex,
                    unit='mds-companion.service', cgroup='/system.slice/mds-companion.service',
                    host_instance={'provider': 'rpi-serial64', 'sha256': 'a' * 64})
    current = dict(previous, boot_id=str(uuid4()))
    original = str(uuid4())
    assert custody.begin(original, containment={'systemd': previous})
    stop = asyncio.Event()
    monkeypatch.delenv('MDS_CONTAINER_LAUNCH_FILE', raising=False)
    def capture(*, provider_hint):
        assert provider_hint == 'rpi-serial64'
        if interruption == 'changed_generation':
            custody.finish(original)
            assert custody.begin(str(uuid4()), containment={'systemd': current})
        return current
    monkeypatch.setattr('src.project_data.systemd_boundary.capture_systemd_boundary', capture)
    retire = custody.retire_stopped
    def retire_and_stop(*args, **kwargs):
        retire(*args, **kwargs)
        if interruption == 'stop_after_retirement':
            stop.set()
    monkeypatch.setattr(custody, 'retire_stopped', retire_and_stop)
    generation = str(uuid4())
    if interruption == 'changed_generation':
        with pytest.raises(ValueError, match='changed'):
            service._claim_native(custody, generation, stop)
        assert custody.status()['state'] == 'active' and custody.status()['generation'] != original
    else:
        claimed, row = service._claim_native(custody, generation, stop)
        assert claimed is (interruption == 'none')
        assert row['state'] == ('active' if claimed else 'clean')
        assert row['generation'] == (generation if claimed else original)
        if claimed:
            assert json.loads(row['containment'])['systemd'] == current
    assert custody.history.get('consumed')['fingerprint'] == 'original-fingerprint'
