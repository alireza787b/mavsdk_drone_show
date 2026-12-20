import json
import sys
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
    from src.project_data.companion_commands import prepare_command_storage
    from src.project_data.paths import ProjectPaths
    from src.settings.env_files import env_assignments
    service.code.mkdir(parents=True, exist_ok=True)
    env = env_assignments(service.local_env.read_text())
    fresh = 'MDS_SWARM_RUNTIME_ASSIGNMENT_PATH' not in env
    if not fresh:
        from src.node_command_history import NodeCommandHistory
        external = Path(env['MDS_SWARM_RUNTIME_ASSIGNMENT_PATH']).with_name('node-command-3.sqlite3')
        external.parent.mkdir(mode=0o700, parents=True)
        NodeCommandHistory(3, path=external).reserve('existing', 'kept')
    prepare_command_storage(ProjectPaths(service.data.parents[2], 'real'), identity=NODE,
                            code_root=service.code, environ=env, fresh=fresh, stopped=True)
    path = service.data / 'binding.json'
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


@pytest.mark.parametrize("converted", [False, True])
def test_sync_service_selects_station_approval_only_for_converted_companion(service, converted):
    if converted:
        prepare_marker(service)
    template = CODE / "tools/git_sync_mds/git_sync_mds.service"
    unit = owner.render_unit(template, unit_user="mds", home=service.home, code=service.code,
                             environment_file=service.local_env)
    assert ("--station-approved" in unit) is converted
    assert f"ExecStart={service.code}/tools/update_repo_ssh.sh" in unit


@pytest.mark.parametrize('provider', ['dmi-product-uuid', 'rpi-machine-id', None])
def test_converted_renderer_uses_canonical_fixed_entry_and_eligible_dmi(service, monkeypatch, provider):
    prepare_marker(service)
    monkeypatch.setattr(owner, 'host_binding_provider', lambda: SimpleNamespace(provider=provider) if provider else None)
    unit = render(service)
    assert unit == render(service)
    assert f'ExecStart={service.code}/venv/bin/python {service.code}/tools/run_companion.py\n' in unit
    credential = 'LoadCredential=mds-host-dmi-product-uuid:/sys/devices/virtual/dmi/id/product_uuid'
    assert (credential in unit) is (provider == 'dmi-product-uuid')
    after = next(line.removeprefix('After=').split() for line in unit.splitlines() if line.startswith('After='))
    assert {'network-online.target', 'time-set.target', 'git_sync_mds.service', 'mavlink-router.service'} <= set(after)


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


@pytest.mark.parametrize('state', ['clean', 'active', 'retire-failed', 'wrong-generation', 'missing-receipt'])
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
        if state == 'missing-receipt':
            return None
        return {'status': 'retired', 'generation': 'wrong' if state == 'wrong-generation' else GENERATION,
                'method': 'systemd-cgroup2-empty'}

    failure = state in {'retire-failed', 'wrong-generation', 'missing-receipt'}
    if failure:
        with pytest.raises(ValueError):
            owner.restart_converted('coordinator.service', systemctl=manager, as_service_user=data_worker)
    else:
        owner.restart_converted('coordinator.service', systemctl=manager, as_service_user=data_worker)
    assert events[:3] == ['stop', 'stopped', ('--native-run-status', '--stopped')]
    if state != 'clean':
        assert events[3] == ('--retire-native-run', GENERATION, '--systemd-unit', 'coordinator.service', '--stopped')
    assert events[-2:] == ['stopped', 'start'] if not failure else 'start' not in events


def test_renderer_cli_writes_the_same_converted_unit(service, tmp_path, monkeypatch):
    import subprocess
    monkeypatch.setattr(owner, 'host_binding_provider', lambda: SimpleNamespace(provider='dmi-product-uuid'))
    prepare_marker(service)
    output = tmp_path / 'rendered.service'
    result = subprocess.run([
        sys.executable, str(CODE / 'tools/render_companion_service.py'),
        'render', '--template', str(TEMPLATE),
        '--output', str(output), '--user', 'mds', '--home', str(service.home), '--code', str(service.code),
        '--environment-file', str(service.local_env),
    ], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'tools/run_companion.py' in output.read_text()
    assert f'Environment="MDS_LOCAL_ENV_FILE={service.local_env}"' in output.read_text()


def test_fresh_service_render_does_not_require_a_previous_unit(service, tmp_path):
    prepare_marker(service)
    unit = render(service, installed_unit=tmp_path / 'not-installed.service')
    assert f'{service.code}/tools/run_companion.py' in unit


@pytest.mark.parametrize('storage', ['explicit-root', 'xdg-root', 'assignment-override'])
def test_renderer_uses_the_same_storage_paths_as_the_native_entry(service, tmp_path, storage):
    target_root = tmp_path / 'external' / 'mds'
    target = target_root / 'real' / 'node' / 'commands'
    service.data = target
    setting = f'XDG_DATA_HOME={target_root.parent}' if storage == 'xdg-root' else f'MDS_DATA_ROOT={target_root}'
    with service.local_env.open('a') as f:
        f.write(setting + '\n')
        if storage == 'assignment-override':
            f.write('MDS_SWARM_RUNTIME_ASSIGNMENT_PATH=' + str(tmp_path / 'separate' / 'smart_swarm_assignment.json') + '\n')
    prepare_marker(service)
    assert f'{service.code}/tools/run_companion.py' in render(service)


def test_real_stopped_unit_check_rejects_an_active_manager(monkeypatch):
    import src.project_data.systemd_boundary as systemd
    def reject(unit, group):
        raise ValueError('The system manager has not stopped the expected unit')
    monkeypatch.setattr(systemd, '_require_stopped_unit', reject)
    with pytest.raises(ValueError, match='not stopped'):
        owner._require_stopped_unit('coordinator.service')


def test_maintenance_rejects_a_different_runtime_user_before_stopping(service, monkeypatch):
    import src.project_data.systemd_boundary as systemd
    prepare_marker(service)
    monkeypatch.setattr(owner.pwd, 'getpwnam', lambda _: SimpleNamespace(pw_uid=1000))
    monkeypatch.setattr(systemd, '_show_unit', lambda _: {})
    monkeypatch.setattr(systemd, '_service_user', lambda *args: 1001)
    monkeypatch.setattr(owner.subprocess, 'run', lambda *args, **kwargs: pytest.fail('must not stop another service'))
    with pytest.raises(ValueError, match='runtime user'):
        owner.maintain_installed_service(unit='coordinator.service', unit_user='mds',
            home=service.home, code=service.code, environment_file=service.local_env)


def test_dangling_conversion_marker_cannot_silently_render_legacy(service):
    service.data.mkdir(parents=True)
    (service.data / 'binding.json').symlink_to(service.data / 'missing')
    with pytest.raises(ValueError, match='unreadable'):
        render(service)


def test_concurrent_service_maintenance_is_rejected_without_waiting(tmp_path, monkeypatch):
    monkeypatch.setattr(owner, '_MAINTENANCE_ROOT', tmp_path / 'maintenance')
    with owner._maintenance_lock('coordinator.service'):
        with pytest.raises(ValueError, match='already running'):
            with owner._maintenance_lock('coordinator.service'):
                pytest.fail('Concurrent maintenance acquired the same unit')
    with owner._maintenance_lock('coordinator.service'):
        pass


@pytest.mark.parametrize('command', ['render', 'restart'])
def test_service_cli_reports_a_concise_failure(service, monkeypatch, capsys, command):
    def reject(*args, **kwargs):
        raise ValueError('Existing command history needs recovery')
    monkeypatch.setattr(owner, 'render_unit', reject)
    monkeypatch.setattr(owner, 'maintain_installed_service', reject)
    args = [command, '--user', 'mds', '--home', str(service.home), '--code', str(service.code),
            '--environment-file', str(service.local_env)]
    args += ['--unit', 'coordinator.service'] if command == 'restart' else [
        '--template', str(TEMPLATE), '--output', str(service.home / 'output')]
    assert owner.main(args) == 1
    assert capsys.readouterr().err == f'Companion service {command} failed: Existing command history needs recovery\n'


@pytest.mark.parametrize("reject", [False, True])
def test_reviewed_configuration_maintenance_keeps_the_existing_service_owner(monkeypatch, reject):
    events = []
    monkeypatch.setattr(owner, "_require_stopped_unit", lambda _: events.append("verified stopped"))

    def data_worker(action, *args):
        events.append(action)
        if action == "--native-run-status":
            return {"run": {"state": "clean"}}
        if reject:
            raise ValueError("Reviewed intent changed")
        return {"status": "rebound"}

    kwargs = dict(systemctl=lambda action, unit: events.append(action), as_service_user=data_worker,
                  configuration_operation=("--rebind-configuration", GENERATION))
    if reject:
        with pytest.raises(ValueError, match="Reviewed intent changed"):
            owner.restart_converted("coordinator.service", **kwargs)
    else:
        assert owner.restart_converted("coordinator.service", **kwargs) == {"status": "rebound"}
    assert events == ["stop", "verified stopped", "--native-run-status", "verified stopped",
                      "--rebind-configuration", "verified stopped", "start"]


def test_repair_command_uses_the_installed_coordinator_binding(monkeypatch, capsys):
    monkeypatch.setattr(owner.os, "geteuid", lambda: 0)
    monkeypatch.setattr(owner.pwd, "getpwnam", lambda user: SimpleNamespace(pw_dir="/home/operator"))
    monkeypatch.setattr(owner.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=(
        f'User=operator\nWorkingDirectory={CODE}\nEnvironment=HOME=/var/lib/operator '
        '"MDS_LOCAL_ENV_FILE=/etc/mds/current field.env"\n')))
    selected = {}

    def maintain(**kwargs):
        selected.update(kwargs)
        return {"status": "rebound"}

    monkeypatch.setattr(owner, "maintain_installed_service", maintain)
    assert owner.main(["repair-configuration", GENERATION]) == 0
    assert selected == dict(unit="coordinator.service", unit_user="operator", home="/var/lib/operator",
                            code=CODE, environment_file="/etc/mds/current field.env",
                            configuration_operation=("--rebind-configuration", GENERATION))
    assert '"status": "rebound"' in capsys.readouterr().out
