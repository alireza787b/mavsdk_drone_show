"""Portable baselines follow immutable receiver generations, never board config writes."""
from copy import deepcopy

import pytest

from tests.test_normal_configuration_publication import api, fetch, prepared  # noqa: F401
from tests.test_project_node_cache import _plan, SCOPE
from src.project_data.node_cache import build_projection, FleetPlanProjection
from tests.helpers.companion_process import unmanaged_environment

KEY = 'MDS_SMART_SWARM_STATE_STREAM_RATE_HZ'


def profile(entries):
    return {'kind': 'mds-env-profile', 'version': 1, 'scope': 'node', 'entries': entries}


def test_baseline_evidence_reports_only_override_names(monkeypatch):
    from src.project_data import companion_settings as owner
    entries = {KEY: '5'}
    monkeypatch.setattr(owner, '_baseline', entries)
    monkeypatch.setenv(KEY, '10')
    evidence = owner.baseline_evidence(entries)
    assert evidence == {'settings_verified': True, 'settings_override_keys': [KEY]}
    assert '10' not in str(evidence)
    monkeypatch.setenv(KEY, '5')
    assert owner.baseline_evidence(entries) == {'settings_verified': True, 'settings_override_keys': []}
    assert owner.baseline_evidence({KEY: '15'})['settings_verified'] is False


def save(api, entries, revision=None):
    from src.project_data.workspace import selection
    generation, project = selection(api.service.catalog)
    api.service.save_resource(project, 'settings-preset', profile(entries), expected_revision=revision,
                              actor='operator', expected_workspace_generation=generation)


def test_preset_only_save_publishes_new_generation_and_preserves_old_intent(api):
    save(api, {KEY: '5'})
    first = fetch(api)
    assert first.status_code == 200, first.text
    original = first.json()['projection']
    assert original['node_settings']['entries'] == {KEY: '5'}
    save(api, {KEY: '10'}, revision=1)
    second = fetch(api, first.headers['etag'])
    assert second.status_code == 200, second.text
    changed = second.json()['projection']
    assert changed['revision'] > original['revision']
    assert changed['payload'] == original['payload']
    assert changed['digest'] != original['digest']
    from src.project_data.receiver_configuration import ReceiverConfigurationStore, ReceiverTarget
    from src.project_data.deployments import DeploymentStore
    old = DeploymentStore(api.service).history()[1]
    row = api.service.catalog._db.execute('SELECT target FROM configuration_delivery_intents WHERE generation=?',
                                         (original['revision'],)).fetchone()
    import json
    retained = ReceiverConfigurationStore(api.service)._read(old, ReceiverTarget.model_validate(json.loads(row[0])))
    assert retained['projection'] == original
    save(api, {}, revision=2)
    cleared = fetch(api, second.headers['etag'])
    assert cleared.status_code == 200
    assert cleared.json()['projection']['node_settings']['entries'] == {}


def test_projection_baseline_is_validated_digest_bound_and_legacy_optional():
    legacy = build_projection(**SCOPE, revision=1, payload=_plan())
    assert 'node_settings' not in legacy.model_dump()
    updated = build_projection(**SCOPE, revision=2, payload=_plan(), node_settings=profile({KEY: '5'}))
    assert updated.digest != legacy.digest
    tampered = deepcopy(updated.model_dump())
    tampered['node_settings']['entries'][KEY] = '10'
    with pytest.raises(ValueError):
        FleetPlanProjection.model_validate(tampered)
    for key in ('MDS_MODE', 'MDS_HW_ID', 'MDS_API_TOKEN', 'ARBITRARY'):
        with pytest.raises(ValueError):
            build_projection(**SCOPE, revision=2, payload=_plan(), node_settings=profile({key: 'x'}))


def test_baseline_does_not_replace_local_values_and_exec_removes_only_injected(monkeypatch, tmp_path):
    from src.project_data import companion_settings as startup
    monkeypatch.setattr(startup, '_injected', {})
    monkeypatch.setattr(startup, '_baseline', {})
    monkeypatch.delenv(KEY, raising=False)
    startup.apply_baseline({KEY: '5'})
    assert startup.exec_environment().get(KEY) is None
    assert startup.baseline_matches({KEY: '5'})
    monkeypatch.setenv(KEY, '7')
    assert startup.exec_environment()[KEY] == '7'
    startup.apply_baseline({KEY: '10'})
    assert startup.exec_environment()[KEY] == '7'


@pytest.mark.parametrize('local_value,process_value,expected', [(None, None, [5, 15]), ('7', None, [7, 7]), ('7', '9', [9, 9])])
def test_actual_exec_imports_effective_params_before_native_start(tmp_path, local_value, process_value, expected):
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys
    from contextlib import closing
    from src.project_data.node_cache import NodeConfigCache
    from src.project_data.paths import ProjectPaths
    code_root = Path(__file__).resolve().parents[1]
    paths = ProjectPaths(tmp_path / 'data', 'sitl')
    initial = build_projection(**SCOPE, revision=1, payload=_plan(), node_settings=profile({KEY: '5'}))
    with closing(NodeConfigCache(paths, **SCOPE, boot_id='provision')) as cache:
        cache.stage(initial)
        cache.select(1, initial.digest, expected_selected_revision=None)
    identity = tmp_path / 'identity.json'
    identity.write_text(json.dumps({'node_uuid': SCOPE['device_uuid'], 'hw_id': 1, 'runtime_mode': 'sitl'}))
    local = tmp_path / 'local.env'
    local.write_text(f'{KEY}={local_value}\n' if local_value else '')
    script = tmp_path / 'startup.py'
    script.write_text('''import json, os, sys
from pathlib import Path
from contextlib import closing
from src.project_data.companion_settings import preload_companion_settings, exec_environment
preload_companion_settings(Path(os.environ['TEST_CODE_ROOT']))
assert 'src.params' not in sys.modules
from src.params import Params
print('EFFECTIVE:' + str(Params.SMART_SWARM_STATE_STREAM_RATE_HZ), flush=True)
if 'SECOND_BOOT' not in os.environ:
    from src.project_data.node_cache import NodeConfigCache, build_projection
    from src.project_data.paths import ProjectPaths
    from tests.test_project_node_cache import SCOPE, _plan
    paths = ProjectPaths(Path(os.environ['MDS_DATA_ROOT']), 'sitl')
    projection = build_projection(**SCOPE, revision=2, payload=_plan(), node_settings={
        'kind':'mds-env-profile', 'version':1, 'scope':'node', 'entries':{}})
    with closing(NodeConfigCache(paths, **SCOPE, boot_id='select-next')) as cache:
        cache.stage(projection)
        cache.select(2, projection.digest, expected_selected_revision=1)
    env = exec_environment()
    env['SECOND_BOOT'] = '1'
    os.set_inheritable(int(env['_MDS_INHERITED_PULL_OWNER_FD']), True)
    os.execve(sys.executable, [sys.executable, __file__], env)
''')
    env = {**os.environ, 'PYTHONPATH': str(code_root), 'TEST_CODE_ROOT': str(code_root),
           'MDS_DATA_ROOT': str(paths.root), 'MDS_NODE_IDENTITY_FILE': str(identity),
           'MDS_LOCAL_ENV_FILE': str(local), 'MDS_MODE': 'sitl', 'MDS_HW_ID': '1'}
    env.pop(KEY, None)
    env.pop('_MDS_INHERITED_PULL_OWNER_FD', None)
    if process_value:
        env[KEY] = process_value
    result = subprocess.run([sys.executable, str(script)], env=env, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr
    values = [int(line.split(':')[1]) for line in result.stdout.splitlines() if line.startswith('EFFECTIVE:')]
    assert values == expected, result.stdout


from tests.test_companion_configuration_pull import endpoint, setup  # noqa: E402,F401


def test_first_delivery_execs_before_native_stack_uses_params(setup, tmp_path):
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys
    from uuid import uuid4
    from src.project_data.companion_commands import prepare_command_storage
    from tests.test_companion_configuration_pull import projection
    paths, identity, state = setup
    delivered = projection(node_settings=profile({KEY: '5'}))
    state['body'] = json.dumps({'intent_id': str(uuid4()), 'projection': delivered.model_dump(),
                                'operational_adoption': False}).encode()
    root = Path(__file__).resolve().parents[1]
    prepare_command_storage(paths, identity=identity, code_root=root, environ={}, fresh=True, stopped=True)
    marker = tmp_path / 'native-params.json'
    script = tmp_path / 'entry.py'
    script.write_text('''import json, os, signal, sys
from pathlib import Path
from src.project_data.companion_settings import preload_companion_settings
preload_companion_settings(Path(os.environ['TEST_CODE_ROOT']))
from src import companion_service as service
from src.params import Params
Params.heartbeat_interval = .02
from src.heartbeat_sender import HeartbeatSender
HeartbeatSender._get_netbird_ip = lambda self: None
HeartbeatSender._get_network_info = lambda self: {}
real_exec = os.execve
def exec_test_script(executable, arguments, env):
    env['TEST_EXECUTED'] = '1'
    real_exec(executable, [executable, __file__], env)
os.execve = exec_test_script
def native(runtime, stop, **options):
    Path(os.environ['TEST_MARKER']).write_text(json.dumps({
        'value': Params.SMART_SWARM_STATE_STREAM_RATE_HZ,
        'exec': os.environ.get('TEST_EXECUTED'), 'selected': runtime.configuration().native_context.node_settings}))
    os.kill(os.getpid(), signal.SIGTERM)
service._run_native = native
raise SystemExit(service.main())
''')
    env = {**os.environ, 'PYTHONPATH': str(root), 'TEST_CODE_ROOT': str(root), 'TEST_MARKER': str(marker),
           'MDS_DATA_ROOT': str(paths.root), 'MDS_LOG_DIR': str(tmp_path / 'logs')}
    env.pop(KEY, None)
    env.pop('_MDS_INHERITED_PULL_OWNER_FD', None)
    try:
        result = subprocess.run([sys.executable, str(script)], env=unmanaged_environment(env),
                                text=True, capture_output=True, timeout=20)
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f'Companion did not complete: {exc.stdout!r}\n{exc.stderr!r}')
    assert marker.exists(), result.stderr + result.stdout
    assert json.loads(marker.read_text()) == {'value': 5, 'exec': '1', 'selected': {KEY: '5'}}
    assert result.returncode == 0, result.stderr + result.stdout


def test_failed_activation_preloads_same_last_working_baseline_as_runtime(setup, monkeypatch):
    from contextlib import closing
    from src.project_data.node_cache import NodeConfigCache
    from src.project_data.standalone_inputs import load_standalone_inputs
    from tests.test_companion_configuration_pull import projection
    from pathlib import Path
    paths, _, _ = setup
    monkeypatch.setenv('MDS_DATA_ROOT', str(paths.root))
    initial = projection(node_settings=profile({KEY: '5'}))
    candidate = projection(2, node_settings=profile({KEY: '10'}))
    scope = {key: getattr(initial, key) for key in SCOPE}
    with closing(NodeConfigCache(paths, **scope, boot_id='old-running')) as cache:
        cache.stage(initial)
        cache.select(1, initial.digest, expected_selected_revision=None)
        cache.record_running(1, initial.digest, boot_id='old-running')
        cache.stage(candidate)
        cache.select(2, candidate.digest, expected_selected_revision=1)
        receipt = cache.record_handover(2, candidate.digest)
    code_root = Path(__file__).resolve().parents[1]
    assert load_standalone_inputs(code_root, companion_start=True).node_settings == {KEY: '5'}
    monkeypatch.setenv('_MDS_HANDOVER_RECEIPT', str(receipt['receipt_id']))
    assert load_standalone_inputs(code_root, companion_start=True).node_settings == {KEY: '10'}


def test_exec_reloads_changed_local_file_instead_of_freezing_its_old_value(monkeypatch, tmp_path):
    import json, os, subprocess, sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    local = tmp_path / 'local.env'
    local.write_text(KEY+'=5\n')
    script = '''import json,os,sys
from pathlib import Path
from src.settings.runtime import preload_local_env
from src.project_data.companion_settings import exec_environment
preload_local_env()
if 'SECOND' not in os.environ:
    Path(os.environ['MDS_LOCAL_ENV_FILE']).write_text('MDS_SMART_SWARM_STATE_STREAM_RATE_HZ=7\\n')
    env=exec_environment();env['SECOND']='1'
    os.execve(sys.executable,[sys.executable,'-c',os.environ['SCRIPT']],env)
print(os.environ['MDS_SMART_SWARM_STATE_STREAM_RATE_HZ'])
'''
    for explicit, expected in [(None,'7'),('9','9')]:
        local.write_text(KEY+'=5\n')
        env={**os.environ,'MDS_LOCAL_ENV_FILE':str(local),'PYTHONPATH':str(root),'SCRIPT':script}
        env.pop(KEY,None);env.pop('SECOND',None)
        if explicit:env[KEY]=explicit
        result=subprocess.run([sys.executable,'-c',script],env=env,capture_output=True,text=True,timeout=10)
        assert result.returncode==0,result.stderr
        assert result.stdout.strip()==expected
