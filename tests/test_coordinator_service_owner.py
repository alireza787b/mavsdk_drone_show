import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.project_data import coordinator_service as owner


CODE = Path(__file__).resolve().parents[1]
TEMPLATE = CODE / 'tools/coordinator.service'
NODE = {'node_uuid': '5d924810-6dad-476d-ad5a-76668d67fff5', 'hw_id': 3, 'runtime_mode': 'real'}
GENERATION = '9be04e9b-1e9e-4ac7-a068-2b67ac0705d8'


@pytest.fixture
def service(tmp_path):
    home = tmp_path / 'home'
    paths = home / '.local/share/mds/real/node/commands'
    base = tmp_path / 'software'
    identity = tmp_path / 'identity.json'
    identity.write_text(json.dumps(NODE))
    local_env = tmp_path / 'local.env'
    local_env.write_text(f'MDS_MODE=real\nMDS_NODE_IDENTITY_FILE={identity}\n')
    return SimpleNamespace(home=home, data=paths, code=base, identity=identity, local_env=local_env)


def prepare_marker(service):
    service.data.mkdir(parents=True)
    path = service.data / 'binding.json'
    path.write_text(json.dumps(dict(version=1, identity=NODE, assignment=str(service.data / 'smart_swarm_assignment.json'),
                                   explicit=False)))
    (service.data / 'node-command-3.sqlite3').touch()
    return path


def render(service, *, installed_unit=None):
    return owner.render_unit(TEMPLATE, unit_user='mds', home=service.home, code=service.code,
                             environment_file=service.local_env, installed_unit=installed_unit)


def test_legacy_manifest_alone_preserves_old_entry(service, monkeypatch):
    monkeypatch.setattr(owner, 'host_binding_provider', lambda: (_ for _ in ()).throw(AssertionError('legacy hardware probe')))
    unit = render(service)
    assert f'ExecStart={service.code}/venv/bin/python {service.code}/coordinator.py\n' in unit
    assert 'LoadCredential=' not in unit
    assert not service.data.exists()


@pytest.mark.parametrize('provider', ['dmi-product-uuid', 'rpi-machine-id', None])
def test_converted_renderer_uses_canonical_fixed_entry_and_eligible_dmi(service, monkeypatch, provider):
    prepare_marker(service)
    monkeypatch.setattr(owner, 'host_binding_provider', lambda: SimpleNamespace(provider=provider) if provider else None)
    unit = render(service)
    assert unit == render(service)
    assert f'ExecStart={service.code}/venv/bin/python {service.code}/tools/run_companion.py\n' in unit
    credential = 'LoadCredential=mds-host-dmi-product-uuid:/sys/devices/virtual/dmi/id/product_uuid'
    assert (credential in unit) is (provider == 'dmi-product-uuid')
    assert 'After=network-online.target git_sync_mds.service mavlink-router.service' in unit


@pytest.mark.parametrize('damage', ['marker-lost', 'changed-identity', 'different-root', 'different-mode'])
def test_previous_converted_or_damaged_binding_cannot_render_legacy(service, tmp_path, damage):
    receipt = prepare_marker(service)
    installed = tmp_path / 'coordinator.service'
    installed.write_text(render(service))
    if damage == 'marker-lost':
        receipt.unlink()
    elif damage == 'changed-identity':
        service.identity.write_text(json.dumps({**NODE, 'hw_id': 4}))
    elif damage == 'different-mode':
        service.local_env.write_text(service.local_env.read_text().replace('MDS_MODE=real', 'MDS_MODE=sitl'))
    else:
        with service.local_env.open('a') as part:
            part.write(f'MDS_DATA_ROOT={tmp_path / "elsewhere"}\n')
    with pytest.raises(ValueError):
        render(service, installed_unit=installed)


@pytest.mark.parametrize('state', ['clean', 'active', 'retire-failed'])
def test_explicit_maintenance_requires_exact_retirement_before_start(monkeypatch, state):
    events = []
    monkeypatch.setattr(owner, '_require_stopped_unit', lambda *args: events.append('stopped'))

    def manager(action, unit):
        assert unit == 'coordinator.service'
        events.append(action)

    def data_worker(*args):
        events.append(args)
        if args == ('--native-run-status', '--stopped'):
            return {'status': 'native_run', 'run': {'state': 'clean' if state == 'clean' else 'active',
                                                   'generation': GENERATION}}
        if state == 'retire-failed':
            raise ValueError('cgroup still populated')
        return {'status': 'retired', 'generation': GENERATION, 'method': 'systemd-cgroup2-empty'}

    if state == 'retire-failed':
        with pytest.raises(ValueError, match='still populated'):
            owner.restart_converted('coordinator.service', systemctl=manager, as_service_user=data_worker)
    else:
        owner.restart_converted('coordinator.service', systemctl=manager, as_service_user=data_worker)
    assert events[:3] == ['stop', 'stopped', ('--native-run-status', '--stopped')]
    if state != 'clean':
        assert events[3] == ('--retire-native-run', GENERATION, '--systemd-unit', 'coordinator.service', '--stopped')
    assert events[-2:] == ['stopped', 'start'] if state != 'retire-failed' else 'start' not in events


def test_renderer_cli_writes_the_same_converted_unit(service, tmp_path, monkeypatch):
    import subprocess
    monkeypatch.setattr(owner, 'host_binding_provider', lambda: SimpleNamespace(provider='dmi-product-uuid'))
    prepare_marker(service)
    output = tmp_path / 'rendered.service'
    result = subprocess.run([
        '/home/alireza/mds/tooling/private-venv/bin/python', '-m',
        'src.project_data.coordinator_service', 'render', '--template', str(TEMPLATE),
        '--output', str(output), '--user', 'mds', '--home', str(service.home), '--code', str(service.code),
        '--environment-file', str(service.local_env),
    ], cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'tools/run_companion.py' in output.read_text()
    assert 'LoadCredential=mds-host-dmi-product-uuid:' in output.read_text()
