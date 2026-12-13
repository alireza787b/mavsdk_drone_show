import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.project_data.sitl_slot import prepare_slot
from src.project_data.sitl_lifecycle import managed_slot_action, slot_maintenance_lock


CID = 'a' * 64
IMAGE = 'sha256:' + 'b' * 64
ENGINE = '5bd71896-c213-4919-a2d2-2f4b1b9eebbb'
GENERATION = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
LABELS = {'io.mds.sitl.slot-version': '1', 'io.mds.sitl.hw-id': '2', 'io.mds.sitl.restart-policy': 'unless-stopped'}
EXITED = dict(Status='exited', Pid=0, Running=False, Restarting=False, Paused=False,
              FinishedAt='2026-12-13T23:59:49.413503298Z')


@pytest.fixture
def host(tmp_path):
    runtime, code = tmp_path / 'slots', tmp_path / 'code'
    code.mkdir()
    slot = prepare_slot(runtime, hw_id=2, code_root=code)
    data = slot['data_root']
    launch = tmp_path / 'launch'
    launch.mkdir(mode=0o700)
    mounts = [dict(Type='bind', Source=data, Destination=data, RW=True),
              dict(Type='bind', Source=slot['identity_file'], Destination='/etc/mds/node_identity.json', RW=False),
              dict(Type='bind', Source=str(launch), Destination='/run/mds-container', RW=False)]
    attrs = dict(Id=CID, Image=IMAGE,
                 Config=dict(Labels=LABELS.copy(), Env=['MDS_BASE_DIR=/opt/mds'], User='0:0'),
                 HostConfig=dict(PidMode='', Privileged=False, AutoRemove=False, RestartPolicy=dict(Name='unless-stopped')),
                 State=dict(EXITED, Status='running', Pid=38, Running=True), Mounts=mounts)
    binding = dict(version=1, engine_id=ENGINE, container_id=CID,
                   node_uuid=slot['identity']['node_uuid'], data_root=data)
    launch_file = launch / 'launch.json'
    launch_file.write_text(json.dumps(binding))
    launch_file.chmod(0o600)
    events, workers = [], []
    ledger = dict(generation=GENERATION, state='active', containment='{}')
    config = SimpleNamespace(engine=ENGINE, status_failure=False, retire_failure=False, missing=False,
                             retired_generation=GENERATION)

    class Target:
        id = CID

        def __init__(self):
            self.attrs = attrs

        def update(self, *, restart_policy):
            events.append(('policy', restart_policy['Name']))
            attrs['HostConfig']['RestartPolicy'] = restart_policy

        def stop(self, *, timeout):
            events.append(('stop', timeout))
            attrs['State'] = EXITED.copy()

        def wait(self, *, condition, timeout):
            events.append(('wait', condition, timeout))
            return {'StatusCode': 137, 'Error': None}

        def reload(self):
            events.append(('reload',))

        def start(self):
            events.append(('start',))

        def remove(self, *, force):
            events.append(('remove', force))

    target = Target()

    class Worker:
        def __init__(self, spec):
            self.spec = spec
            self.role = 'status' if '--native-run-status' in spec['command'] else 'retire'

        def start(self):
            events.append(('worker-start', self.role))

        def wait(self, *, timeout):
            events.append(('worker-wait', self.role, timeout))
            failed = config.status_failure if self.role == 'status' else config.retire_failure
            return {'StatusCode': 1 if failed else 0}

        def logs(self, *, stdout, stderr, **kwargs):
            if stderr:
                return b'storage blocked'
            if self.role == 'status':
                return json.dumps({'status': 'native_run', 'run': ledger}).encode()
            return json.dumps({'status': 'retired', 'generation': config.retired_generation,
                               'method': 'docker-private-pid-exited'}).encode()

        def remove(self, *, force):
            assert force
            events.append(('worker-remove', self.role))

    class Collection:
        def get(self, identity):
            events.append(('get', identity))
            if config.missing:
                raise RuntimeError('exact ID disappeared')
            return target

        def create(self, **spec):
            events.append(('worker-create',))
            workers.append(spec)
            if '--container-evidence' in spec['command']:
                proof, = [mount for mount in spec['mounts'] if mount['Target'] == '/run/mds-proof']
                assert proof['ReadOnly']
                spec['proof_received'] = json.loads((Path(proof['Source']) / 'stopped.json').read_text())
            return Worker(spec)

    client = SimpleNamespace(containers=Collection(), info=lambda: {'ID': config.engine})

    def act(action, **kwargs):
        return managed_slot_action(client, target, action, runtime_root=runtime, code_root=code, **kwargs)

    return SimpleNamespace(act=act, target=target, attrs=attrs, events=events, workers=workers, ledger=ledger,
                           code=code, runtime=runtime, slot=slot, binding=binding, launch_file=launch_file, config=config)


@pytest.mark.parametrize('action,ending', [('restart', [('policy', 'unless-stopped'), ('start',)]),
                                        ('remove', [('remove', False)]), ('stop', [])])
def test_stop_and_retire_precede_lifecycle_action(host, action, ending):
    assert host.act(action)
    significant = [event for event in host.events if event[0] in ('policy', 'stop', 'worker-start', 'start', 'remove')]
    assert significant[:4] == [('policy', 'no'), ('stop', 10), ('worker-start', 'status'), ('worker-start', 'retire')]
    assert significant[4:] == ending
    assert ('get', CID) in host.events
    assert ('wait', 'not-running', 20) in host.events
    status, retired = host.workers
    for worker in (status, retired):
        assert worker['image'] == IMAGE and worker['network_mode'] == 'none' and worker['user'] == '0:0'
        assert worker['pids_limit'] > 0 and worker['mem_limit']
        assert worker['entrypoint'] == '/opt/mds/venv/bin/python'
        assert worker['command'][0] == '/opt/mds/tools/mds_companion_data.py'
        assert worker['environment']['MDS_DATA_ROOT'] == host.slot['data_root']
        assert next(mount for mount in worker['mounts'] if mount['Target'] == '/etc/mds/node_identity.json')['ReadOnly']
    assert status['command'][1:] == ['--native-run-status', '--stopped']
    assert retired['command'][1:] == ['--retire-native-run', GENERATION, '--container-evidence',
                                      '/run/mds-proof/stopped.json', '--stopped']
    assert retired['proof_received']['generation'] == GENERATION
    assert retired['proof_received']['container_id'] == CID
    assert retired['proof_received']['state'] == EXITED
    assert host.slot['data_root'] not in next(mount for mount in retired['mounts'] if mount['Target'] == '/run/mds-proof')['Source']


def test_clean_ledger_stops_without_retirement_worker(host):
    host.ledger.update(state='clean', generation=None, containment=None)
    host.attrs['State'] = EXITED.copy()
    host.attrs['Config']['Env'] = []
    assert host.act('stop')
    assert len(host.workers) == 1
    assert host.workers[0]['entrypoint'] == '/root/mavsdk_drone_show/venv/bin/python'
    assert all(event[0] != 'stop' for event in host.events)


def test_progress_tracks_real_stages(host):
    stages = []
    assert host.act('restart', progress=stages.append)
    assert stages == ['Stopping', 'Checking saved state for', 'Releasing previous run for', 'Starting']


@pytest.mark.parametrize('type_', ['status_failure', 'retire_failure'])
def test_worker_failure_preserves_inspectable_stopped_container(host, type_):
    setattr(host.config, type_, True)
    with pytest.raises(ValueError, match='storage blocked'):
        host.act('remove')
    assert ('policy', 'no') in host.events and ('stop', 10) in host.events
    assert not any(event[0] in ('start', 'remove') for event in host.events)
    assert Path(host.slot['data_root']).is_dir()


def test_lock_conflict_fails_immediately(host):
    with slot_maintenance_lock(host.runtime, 2):
        with pytest.raises(ValueError, match='busy'):
            host.act('restart')
    assert host.events == []


@pytest.mark.parametrize('key,value', [('io.mds.sitl.slot-version', '2'), ('io.mds.sitl.hw-id', '02'),
                                      ('io.mds.sitl.restart-policy', 'surprise'), ('io.mds.sitl.slot-version', None)])
def test_bad_managed_labels_do_not_fall_through(host, key, value):
    host.attrs['Config']['Labels'][key] = value
    with pytest.raises(ValueError, match='label'):
        host.act('remove')
    assert host.events == []


def test_unlabeled_legacy_is_untouched(host):
    host.attrs['Config']['Labels'] = {'com.docker.compose.project': 'legacy'}
    assert host.act('remove') is False
    assert host.events == []


@pytest.mark.parametrize('field,value', [('container_id', '6' * 64), ('engine_id', 'unrelated'), ('version', True)])
def test_stale_host_launch_binding_stops_before_mutation(host, field, value):
    host.launch_file.write_text(json.dumps(dict(host.binding, **{field: value})))
    with pytest.raises(ValueError, match='launch binding'):
        host.act('remove')
    assert host.events == [('get', CID)]


def test_missing_exact_target_never_falls_back_to_name(host):
    host.config.missing = True
    with pytest.raises(RuntimeError, match='exact ID'):
        host.act('restart')
    assert host.events == [('get', CID)]


def test_missing_launch_file_blocks_stop(host):
    host.launch_file.unlink()
    with pytest.raises(ValueError, match='launch binding'):
        host.act('restart')
    assert host.events == [('get', CID)]


def test_wrong_data_mount_blocks_stop(host):
    host.attrs['Mounts'][0]['Source'] = '/tmp/other-data'
    with pytest.raises(ValueError, match='mount'):
        host.act('remove')
    assert host.events == [('get', CID)]


def test_auto_remove_is_rejected_before_stopping(host):
    host.attrs['HostConfig']['AutoRemove'] = True
    with pytest.raises(ValueError, match='auto-removal'):
        host.act('remove')
    assert host.events == [('get', CID)]


def test_unprepared_slot_is_not_created(host):
    host.attrs['Config']['Labels']['io.mds.sitl.hw-id'] = '8'
    with pytest.raises(ValueError, match='prepared'):
        host.act('stop')
    assert not (host.runtime / '8').exists()


def test_approved_readonly_mount_is_preserved_in_worker(host):
    host.attrs['Mounts'].append(dict(Type='bind', Source=str(host.code), Destination='/opt/mds', RW=False))
    with pytest.raises(ValueError, match='unexpected host mount'):
        host.act('stop')
    assert host.act('stop', readonly_sources=(str(host.code),))
    for worker in host.workers:
        assert any(mount['Target'] == '/opt/mds' and mount['ReadOnly'] for mount in worker['mounts'])

def test_mismatched_retirement_receipt_blocks_target_removal(host):
    host.config.retired_generation = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    with pytest.raises(ValueError, match="generation was not retired"):
        host.act('remove')
    assert all(event[0] != 'remove' for event in host.events)


def test_absent_generation_blocks_target_removal(host):
    host.ledger['generation'] = None
    with pytest.raises(ValueError, match="exact active simulator generation"):
        host.act('remove')
    assert [event for event in host.events if event[0] == 'worker-start'] == [('worker-start', 'status')]
    assert all(event[0] != 'remove' for event in host.events)
