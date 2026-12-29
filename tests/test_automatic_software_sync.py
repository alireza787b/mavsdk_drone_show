"""Late station availability converges via idle admission and the existing OS owner."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from src.project_data import companion_software_sync as sync
from src.project_data.native_context import SelectedNativeContext
from src.project_data.native_admission import NativeWorkAdmission
from src.software_approval import SoftwareApproval
from tests.test_project_node_cache import _plan, SCOPE
from src.project_data.node_cache import build_projection
from tests.helpers.companion_process import unmanaged_environment


def approved(commit='b' * 40):
    return SoftwareApproval(approval_id=uuid4(), repository='github.com/example/mds',
        source_ref='refs/heads/main', branch='main', commit=commit)


def report(commit='a' * 40):
    return dict(commit=commit, branch='main', remote_url='https://github.com/example/mds.git', status='clean')


def context():
    return SelectedNativeContext.from_projection(build_projection(**SCOPE, revision=1, payload=_plan()),
        process_boot_id=str(uuid4()), hw_id=1, mode='sitl')


async def test_offline_start_later_station_and_exact_running_comparison(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(sync.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(sync, 'checkout_report', lambda _: report())
    monkeypatch.setenv('MDS_SOFTWARE_UPDATE_POLICY', 'automatic')
    monkeypatch.delenv(sync.RETRY_AT, raising=False)
    reads = []
    async def fetch(client):
        reads.append(clock[0])
        if len(reads) == 1:
            raise httpx.ConnectError('offline')
        return target
    target = approved()
    monkeypatch.setattr(sync, 'fetch_station_approval_async', fetch)
    owner = sync.SoftwareConvergence()
    await owner.refresh()
    assert owner.status()['state'] == 'awaiting_station'
    assert owner.candidate(context()) is None
    await owner.refresh()
    assert len(reads) == 1
    clock[0] += sync.CHECK_INTERVAL
    await owner.refresh()
    candidate = owner.candidate(context())
    assert candidate.approval == target and owner.status()['state'] == 'pending'
    # Downloading the target does not prove that the old native process changed.
    monkeypatch.setattr(sync, 'checkout_report', lambda _: report(target.commit))
    clock[0] += sync.CHECK_INTERVAL
    await owner.refresh()
    assert owner.status()['state'] == 'pending'
    owner.running['commit'] = target.commit
    clock[0] += sync.CHECK_INTERVAL
    await owner.refresh()
    assert owner.status()['state'] == 'current' and owner.candidate(context()) is None
    monkeypatch.setenv('MDS_SOFTWARE_UPDATE_POLICY', 'manual')
    await owner.refresh()
    assert owner.status()['state'] == 'manual' and len(reads) == 4


@pytest.mark.parametrize('fields', [{}, {'base_mode':128}, {'landed_state':2},
    {'heartbeat_timestamp_ms':None}, {'heartbeat_timestamp_ms':0},
    {'landed_state_timestamp_ms':1}, {'heartbeat_timestamp_ms':float('nan')}])
def test_automatic_handover_needs_fresh_raw_ground_state(fields):
    config = SimpleNamespace(base_mode=0, landed_state=1, heartbeat_timestamp_ms=10000,
                             landed_state_timestamp_ms=10000)
    config.__dict__.update(fields)
    assert sync.grounded_for_update(config, 10020) is (not fields)


def test_software_handover_uses_same_scope_fence_and_does_not_displace_new_command(monkeypatch):
    from src.drone_api_server import DroneAPIServer
    snapshot = context()
    config = SimpleNamespace(native_context=snapshot, base_mode=0, landed_state=1,
                             heartbeat_timestamp_ms=10000, landed_state_timestamp_ms=10000)
    admission = NativeWorkAdmission(snapshot.process_boot_id)
    admission.running, admission._selected = config, (snapshot.revision, snapshot.digest)
    server = SimpleNamespace(_native_admission=admission, drone_config=config,
        native_helper_spawn_attempted=False, _launch_preparation_store=Mock())
    candidate = sync.SoftwareCandidate(snapshot, approved())
    monkeypatch.setenv('MDS_SOFTWARE_UPDATE_POLICY','automatic')
    monkeypatch.setattr('src.drone_api_server.time.time_ns', lambda:10020*1000000)
    stop = asyncio.Event()
    admission.active = 1  # An accepted newer command owns admission first.
    assert not DroneAPIServer._fence_idle_native_work(server, stop, candidate)
    admission.active = 0
    config.base_mode = 128
    assert not DroneAPIServer._fence_idle_native_work(server, stop, candidate)
    config.base_mode = 0
    assert DroneAPIServer._fence_idle_native_work(server, stop, candidate)
    assert admission.fenced and not admission.begin(request=True)
    server._launch_preparation_store.invalidate.assert_called_once()


def test_update_runs_fixed_system_unit_and_never_unprivileged_shell(monkeypatch):
    calls=[]
    monkeypatch.setattr(sync, 'systemd_update_available', lambda:True)
    monkeypatch.setattr(sync, 'automatic_policy', lambda:True)
    monkeypatch.setattr(sync.subprocess, 'run', lambda args, **kw: calls.append((args,kw)) or SimpleNamespace(returncode=0))
    env={}
    sync.apply_software(sync.SoftwareCandidate(context(), approved()),env)
    assert calls[0][0] == ['/usr/bin/systemctl','--system','--no-ask-password','restart','git_sync_mds.service']
    assert calls[0][1]['timeout']==660
    assert float(env[sync.RETRY_AT])>0
    def timeout(*args, **kw):
        raise sync.subprocess.TimeoutExpired(args[0],660)
    monkeypatch.setattr(sync.subprocess,'run',timeout)
    with pytest.raises(RuntimeError,match='not released'):
        sync.apply_software(sync.SoftwareCandidate(context(),approved()),{})


async def test_async_approval_decoder_rejects_bad_or_large_responses():
    from src.companion_software import fetch_station_approval_async
    for payload in [b'"invalid"',b' '*17000]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,content=payload))) as client:
            with pytest.raises(ValueError):
                await fetch_station_approval_async(client)


def test_software_handover_exec_preserves_installation_lock_and_closes_native_run(tmp_path):
    """The real process restarts its imports without opening a second native owner."""
    import os
    import subprocess
    import sys
    from contextlib import closing
    from src.project_data.node_cache import NodeConfigCache
    from src.project_data.paths import ProjectPaths
    from src.project_data.companion_commands import prepare_command_storage
    root=Path(__file__).resolve().parents[1]
    paths=ProjectPaths(tmp_path/'data','sitl')
    identity={key:SCOPE[value] for key,value in [('node_uuid','device_uuid'),('hw_id','hw_id'),('runtime_mode','runtime_mode')]}
    manifest=tmp_path/'identity.json';manifest.write_text(json.dumps(identity))
    local=tmp_path/'local.env';local.write_text('')
    initial=build_projection(**SCOPE,revision=1,payload=_plan())
    with closing(NodeConfigCache(paths,**SCOPE,boot_id='provision')) as cache:
        cache.stage(initial);cache.select(1,initial.digest,expected_selected_revision=None)
    prepare_command_storage(paths,identity=identity,code_root=root,environ={},fresh=True,stopped=True)
    events=tmp_path/'events.jsonl';script=tmp_path/'entry.py'
    script.write_text('''import asyncio,json,os,signal,sys,time
from pathlib import Path
from uuid import uuid4
from src.project_data.companion_settings import preload_companion_settings
preload_companion_settings(Path(os.environ['TEST_ROOT']))
from src import companion_service as service
from src.project_data import companion_software_sync as sync
from src.project_data import companion_runtime,companion_handover
from src.software_approval import SoftwareApproval
from src.params import Params
Params.heartbeat_interval=.01
from src.heartbeat_sender import HeartbeatSender
HeartbeatSender._get_netbird_ip=lambda self:None
HeartbeatSender._get_network_info=lambda self:{}
def event(stage):
    with open(os.environ['TEST_EVENTS'],'a') as f:f.write(json.dumps({'stage':stage,'pid':os.getpid()})+'\\n')
# No live station or updater is used in this process-lifecycle fixture.
async def refresh(self):
    self._state='current' if os.environ.get('SECOND') else 'pending'
    self._target=None if os.environ.get('SECOND') else SoftwareApproval(approval_id=uuid4(),
        repository='github.com/example/mds',source_ref='refs/heads/main',branch='main',commit='b'*40)
sync.SoftwareConvergence.refresh=refresh
companion_runtime.systemd_update_available=lambda:True
async def local_configuration(self):
    selected=self.configuration().native_context
    with self.native_admission.lock:
        self.native_admission._selected=(selected.revision,selected.digest)
    return self.status()
companion_runtime.CompanionRuntime.refresh=local_configuration
real_exec=os.execve
def apply(candidate,env):
    event('os-update-boundary')
    env['SECOND']='1'
companion_handover.apply_software=apply
def execute(executable,args,env):real_exec(executable,[executable,__file__],env)
os.execve=execute
def native(runtime,stop,*,handover):
    config=runtime.configuration();runtime.native_started(config)
    event('second-native' if os.environ.get('SECOND') else 'first-native')
    if os.environ.get('SECOND'):
        os.kill(os.getpid(),signal.SIGTERM)
        while not stop.is_set():time.sleep(.01)
    else:
        class Scheduler:
            controller_spawn_attempted=False
            async def try_fence_idle_commands(self,event,*,candidate):
                admission=runtime.native_admission
                with admission.lock:
                    assert admission.matches_candidate_locked(config,candidate)
                    admission.fenced=True
                return True
        async def run():
            while not stop.is_set():
                await handover.consider(runtime,Scheduler(),stop)
                await asyncio.sleep(.01)
        asyncio.run(run())
    runtime.native_stopped(config);runtime.native_drained(config,spawned_children=False)
service._run_native=native
raise SystemExit(service.main())
''')
    env={**os.environ,'PYTHONPATH':str(root),'TEST_ROOT':str(root),'TEST_EVENTS':str(events),
        'MDS_DATA_ROOT':str(paths.root),'MDS_NODE_IDENTITY_FILE':str(manifest),'MDS_LOCAL_ENV_FILE':str(local),
        'MDS_MODE':'sitl','MDS_HW_ID':'1','MDS_LOG_DIR':str(tmp_path/'logs')}
    env.pop('_MDS_INHERITED_PULL_OWNER_FD',None)
    try:
        result=subprocess.run([sys.executable,str(script)],env=unmanaged_environment(env),
                              capture_output=True,text=True,timeout=20)
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f'Companion did not complete: {exc.stdout!r}\n{exc.stderr!r}')
    assert result.returncode==0,result.stdout+result.stderr
    rows=[json.loads(line) for line in events.read_text().splitlines()]
    assert [row['stage'] for row in rows]==['first-native','os-update-boundary','second-native']
    assert len({row['pid'] for row in rows})==1
    from src.project_data.companion_commands import locked_command_storage
    from src.project_data.native_run import RunCustody
    with locked_command_storage(paths,identity=identity,code_root=root,environ={}) as binding:
        assert RunCustody(binding.history).status()['state']=='clean'


def test_retry_rechecks_unit_ownership_after_repair(monkeypatch, tmp_path):
    import os
    import pwd
    import stat

    unit = tmp_path / 'git_sync_mds.service'
    user = pwd.getpwuid(os.getuid()).pw_name
    properties = (f'User={user}\nType=oneshot\nWorkingDirectory={sync.CODE_ROOT}\n'
                  f'FragmentPath={unit}\nExecStart={{ path={sync.CODE_ROOT}/tools/update_repo_ssh.sh ; '
                  'argv[]=update_repo_ssh.sh --station-approved ; }\n')
    monkeypatch.setattr(sync.subprocess, 'run', lambda *a, **kw: SimpleNamespace(stdout=properties))
    info = SimpleNamespace(st_uid=1001, st_nlink=1, st_mode=stat.S_IFREG | 0o600)
    monkeypatch.setattr(Path, 'lstat', lambda self: info)
    assert not sync.systemd_update_available()
    info.st_uid = 0
    info.st_mode = stat.S_IFREG | 0o664
    assert not sync.systemd_update_available()
    info.st_mode = stat.S_IFREG | 0o644
    assert sync.systemd_update_available()


async def test_failed_installed_update_reopens_with_delayed_retry(monkeypatch):
    from unittest.mock import AsyncMock

    clock = [100.0]
    environment = {}
    target = approved()
    monkeypatch.setattr(sync, "automatic_policy", lambda: True)
    monkeypatch.setattr(sync, "systemd_update_available", lambda: True)
    monkeypatch.setattr(sync, "checkout_report", lambda _: report())
    monkeypatch.setattr(sync.time, "monotonic", lambda: clock[0])
    fetch = AsyncMock(side_effect=[httpx.ConnectError("offline"), target])
    monkeypatch.setattr(sync, "fetch_station_approval_async", fetch)
    monkeypatch.setattr(sync.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(returncode=1))
    sync.apply_software(sync.SoftwareCandidate(context(), target), environment)
    monkeypatch.setenv(sync.RETRY_AT, environment[sync.RETRY_AT])
    reopened = sync.SoftwareConvergence()
    await reopened.refresh()
    fetch.assert_not_awaited()
    clock[0] += sync.CHECK_INTERVAL
    await reopened.refresh()
    assert reopened.candidate(context()) is None
    clock[0] += sync.CHECK_INTERVAL
    await reopened.refresh()
    assert reopened.candidate(context()).approval == target
    assert fetch.await_count == 2
