from copy import deepcopy
from contextlib import contextmanager
import json
from pathlib import Path
from types import SimpleNamespace

from docker.errors import NotFound
from docker.types import Mount
import pytest

from src.project_data.sitl_slot import prepare_slot
from src.project_data import sitl_creation as creation


ENGINE = '5bd71896-c213-4919-a2d2-2f4b1b9eebbb'
IMAGE = 'sha256:' + 'b' * 64
NAME = 'drone-1'


@pytest.fixture
def host(tmp_path, monkeypatch):
    runtime, code = tmp_path / 'slots', tmp_path / 'code'
    code.mkdir()
    events, containers, specs = [], {}, []
    settings = SimpleNamespace(ledger='clean', worker_block=False, create_error='', start_error=False)

    class Container:
        def __init__(self, spec):
            self.id = f'{len(specs):064x}'
            managed = [dict(Type=item['Type'], Source=item['Source'], Destination=item['Target'],
                            RW=not item['ReadOnly']) for item in spec['mounts']]
            self.attrs = dict(Id=self.id, Image=spec['image'], Name='/' + spec['name'],
                              Config=dict(User=spec['user'], Labels=spec['labels'],
                                          Env=[f'{key}={value}' for key, value in spec['environment'].items()]),
                              HostConfig=dict(PidMode='', Privileged=False, AutoRemove=False,
                                              RestartPolicy=spec['restart_policy']),
                              Mounts=managed, State=dict(Status='created', Running=False))

        def start(self):
            receipt = json.loads((runtime / '1/setup.json').read_text())
            launch, = [mount for mount in self.attrs['Mounts'] if mount['Destination'] == '/run/mds-container']
            launch_file = Path(launch['Source']) / 'launch.json'
            assert launch_file.stat().st_mode & 0o777 == 0o600
            assert json.loads(launch_file.read_text())['container_id'] == self.id
            assert receipt['state'] == 'prepared' and receipt['launch']['phase'] == 'starting'
            self.attrs['State'] = dict(Status='running', Running=True)
            events.append(('start', self.id))
            if settings.start_error:
                raise RuntimeError('lost start response')

    class Collection:
        def get(self, identity):
            if identity in containers:
                return containers[identity]
            raise NotFound(f'{identity} missing')

        def create(self, **spec):
            events.append(('create',))
            specs.append(deepcopy(spec))
            if settings.create_error == 'missing':
                raise RuntimeError('lost create response without observable container')
            container = Container(spec)
            containers[spec['name']] = containers[container.id] = container
            if settings.create_error == 'created':
                raise RuntimeError('lost create response')
            return container

    client = SimpleNamespace(containers=Collection(), info=lambda: {'ID': ENGINE},
                             images=SimpleNamespace(get=lambda _: SimpleNamespace(id=IMAGE)))

    def worker(client, image, base, slot, args, mounts, proof_dir=None):
        assert image == IMAGE and base == Path('/opt/mds')
        assert mounts[-1]['Target'] == slot['data_root'] and not mounts[-1]['ReadOnly']
        assert mounts[-2]['Target'] == '/etc/mds/node_identity.json' and mounts[-2]['ReadOnly']
        events.append(tuple(args))
        if args == ['--fresh']:
            assert json.loads((runtime / '1/setup.json').read_text())['state'] == 'pending'
            assert set(slot['identity']) == {'node_uuid', 'hw_id', 'runtime_mode'}
            if settings.worker_block:
                raise ValueError('worker blocked')
            return {'status': 'prepared'}
        assert args == ['--native-run-status']
        return {'status': 'native_run', 'run': {'state': settings.ledger}}

    monkeypatch.setattr(creation, '_worker', worker)

    def removed(client, container, action, *, slot, slot_dir, readonly_sources):
        assert action == 'remove'
        with pytest.raises(ValueError, match='busy'):
            with creation.slot_maintenance_lock(runtime, 1):
                pass
        events.append(('remove', container.id))
        del containers[container.id]
        del containers[NAME]

    monkeypatch.setattr(creation, 'managed_slot_action_locked', removed)
    kwargs = dict(name=NAME, environment={'MDS_BASE_DIR':'/opt/mds', 'MDS_HW_ID':'95', 'MDS_MODE':'real',
                  'MDS_DATA_ROOT':'/tmp/station', 'MDS_NODE_IDENTITY_FILE':'/tmp/board.json',
                  'MDS_SWARM_RUNTIME_ASSIGNMENT_PATH':'/tmp/assignment.json',
                  'MDS_PX4_PARAMETER_METADATA_CACHE_DIR':'/tmp/cache', 'MDS_GIT_SYNC':'0'},
                  labels={'mds.sitl.image.repo':'mds-sitl'}, restart_policy={'Name':'unless-stopped'},
                  mounts=[Mount('/opt/mds', str(code), type='bind', read_only=True)], command=['python', 'start.py'])

    def act(**options):
        return creation.create_managed_slot(client, runtime_root=runtime, hw_id=1, code_root=code, image='image-tag',
                                            create_kwargs=kwargs, readonly_sources=(str(code),), **options)

    def receipt():
        return json.loads((runtime / '1/setup.json').read_text())

    return SimpleNamespace(act=act, receipt=receipt, runtime=runtime, code=code, specs=specs,
                           events=events, settings=settings, kwargs=kwargs, containers=containers)


def test_fresh_slot_setup_and_binding_precede_first_start(host):
    original = deepcopy(host.kwargs)
    result = host.act()
    assert host.events == [('--fresh',), ('create',), ('start', result.id)]
    assert host.kwargs == original
    spec, = host.specs
    data = str(host.runtime / '1/data')
    assert spec['image'] == IMAGE and spec['user'] == '0:0' and not spec['auto_remove']
    assert spec['command'] == original['command']
    assert spec['environment'] == dict(MDS_BASE_DIR='/opt/mds', MDS_HW_ID='1', MDS_MODE='sitl',
        MDS_DATA_ROOT=data, MDS_NODE_IDENTITY_FILE='/etc/mds/node_identity.json',
        MDS_CONTAINER_LAUNCH_FILE='/run/mds-container/launch.json', MDS_GIT_SYNC='0',
        MDS_LOCAL_ENV_FILE='/run/mds-managed-maintenance-no-local.env')
    assert spec['labels']['io.mds.sitl.slot-version'] == '1'
    assert spec['labels']['io.mds.sitl.hw-id'] == '1'
    assert spec['labels']['io.mds.sitl.restart-policy'] == 'unless-stopped'
    assert host.receipt()['launch']['phase'] == 'started'
    with pytest.raises(ValueError, match='already exists'):
        host.act()
    assert len(host.specs) == 1


def test_replacement_request_carries_the_exact_existing_id(host):
    first = host.act()
    with pytest.raises(creation.ReplacementRequired) as existing:
        host.act()
    assert existing.value.expected_id == first.id
    assert not any(event[0] == 'remove' for event in host.events)
    host.settings.create_error = 'created'
    with pytest.raises(RuntimeError, match='lost create response'):
        host.act(replace_id=first.id)
    with pytest.raises(creation.ReplacementRequired) as pending:
        host.act()
    assert pending.value.expected_id == first.id
    assert host.act(replace_id=pending.value.expected_id) is host.containers[NAME]


def test_creation_progress_reports_completed_stages(host):
    stages = []
    host.act(progress=stages.append)
    assert stages == ['Preparing', 'Creating', 'Starting', 'Running']


def test_pending_setup_survives_worker_failure_and_can_repeat_fresh(host):
    host.settings.worker_block = True
    with pytest.raises(ValueError, match='worker blocked'):
        host.act()
    receipt = host.receipt()
    assert receipt['state'] == 'pending' and receipt['launch'] is None
    assert host.events == [('--fresh',)]
    host.settings.worker_block = False
    host.act()
    assert host.events[:2] == [('--fresh',), ('--fresh',)]
    assert host.receipt()['node_uuid'] == receipt['node_uuid']


def test_unmarked_slot_needs_stopped_conversion(host):
    prior = prepare_slot(host.runtime, hw_id=1, code_root=host.code)
    with pytest.raises(ValueError, match='stopped conversion'):
        host.act()
    assert host.events == []
    assert prepare_slot(host.runtime, hw_id=1, code_root=host.code) == prior


def test_legacy_container_preserved_without_creating_fresh_slot(host):
    host.containers[NAME] = SimpleNamespace(attrs={'Config': {'Labels': {}}})
    with pytest.raises(ValueError, match='stopped conversion'):
        host.act()
    assert host.events == []
    assert not (host.runtime / '1').exists()


def test_lost_create_response_recovers_only_observed_attempt(host):
    host.settings.create_error = 'created'
    with pytest.raises(RuntimeError, match='lost create response'):
        host.act()
    known = host.containers[NAME]
    assert host.receipt()['launch']['phase'] == 'creating'
    recovered = host.act()
    assert recovered.id == known.id
    assert host.events.count(('create',)) == 1
    assert host.events.count(('start', known.id)) == 1


@pytest.mark.parametrize('change', ['command', 'network'])
def test_pending_creation_cannot_resume_with_changed_reviewed_inputs(host, change):
    host.settings.create_error = 'created'
    with pytest.raises(RuntimeError, match='lost create response'):
        host.act()
    original = deepcopy(host.kwargs)
    if change == 'command':
        host.kwargs['command'] = ['python', 'different.py']
    else:
        host.kwargs['networking_config'] = {'other-network': {'IPAMConfig': {'IPv4Address': '192.0.2.9'}}}
    with pytest.raises(ValueError, match='different inputs'):
        host.act()
    assert host.events.count(('create',)) == 1
    assert not any(event[0] == 'start' for event in host.events)
    host.kwargs.clear(); host.kwargs.update(original)
    assert host.act() is host.containers[NAME]


def test_unknown_create_outcome_does_not_repeat_docker_create(host):
    host.settings.create_error = 'missing'
    with pytest.raises(RuntimeError, match='lost create response'):
        host.act()
    with pytest.raises(ValueError, match='unresolved'):
        host.act()
    assert host.events.count(('create',)) == 1


def test_lost_start_response_recovers_running_exact_container_without_replay(host):
    host.settings.start_error = True
    with pytest.raises(RuntimeError, match='lost start response'):
        host.act()
    known = host.containers[NAME]
    assert host.receipt()['launch']['phase'] == 'starting'
    assert host.act().id == known.id
    assert host.events.count(('create',)) == 1 and host.events.count(('start', known.id)) == 1


def test_processed_slot_does_not_fresh_prepare_when_history_is_unresolved(host):
    result = host.act()
    del host.containers[result.id]
    del host.containers[NAME]
    host.settings.ledger = 'active'
    with pytest.raises(ValueError, match='active'):
        host.act()
    assert host.events.count(('--fresh',)) == 1
    assert host.events.count(('create',)) == 1


def test_explicit_replacement_preserves_identity_and_uses_same_lock(host):
    first = host.act()
    prior = host.receipt()
    second = host.act(replace_id=first.id)
    assert first.id != second.id
    assert host.receipt()['node_uuid'] == prior['node_uuid']
    assert host.receipt()['launch']['folder'] != prior['launch']['folder']
    assert host.events[-4:] == [('remove', first.id), ('--native-run-status',), ('create',), ('start', second.id)]
    assert host.events.count(('--fresh',)) == 1


def test_replacement_refuses_stale_expected_id(host):
    first = host.act()
    with pytest.raises(ValueError, match='exact prior'):
        host.act(replace_id='9' * 64)
    assert host.containers[NAME].id == first.id
    assert not any(event[0] == 'remove' for event in host.events)


def test_explicit_replacement_reconciles_its_own_lost_create_response(host):
    old = host.act()
    host.settings.create_error = 'created'
    with pytest.raises(RuntimeError, match='lost create response'):
        host.act(replace_id=old.id)
    successor = host.containers[NAME]
    assert host.receipt()['launch']['phase'] == 'creating'
    with pytest.raises(ValueError, match='pending managed simulator creation'):
        host.act(replace_id='9' * 64)
    assert host.act(replace_id=old.id).id == successor.id
    assert host.events.count(('remove', old.id)) == 1
    assert host.events.count(('create',)) == 2
    assert host.events.count(('start', successor.id)) == 1


def test_recovery_rejects_container_missing_installed_entry_env(host):
    host.settings.create_error = 'created'
    with pytest.raises(RuntimeError, match='lost create response'):
        host.act()
    env = host.containers[NAME].attrs['Config']['Env']
    env[:] = [item for item in env if not item.startswith('MDS_CONTAINER_LAUNCH_FILE=')]
    with pytest.raises(ValueError, match='installed managed entry binding'):
        host.act()
    assert host.events.count(('create',)) == 1
    assert not any(event[0] == 'start' for event in host.events)


def fixture_review(pin):
    return dict(pin=pin * 64, pose=dict(source='simulator-starter', pos_id=None,
        origin=dict(lat=0, lon=0, alt=0, alt_source='manual'), north=0, east=0, latitude=0, longitude=0))


def test_replacement_persists_review_before_old_stop_and_publishes_pose_before_start(host):
    first = host.act()
    reviewed = fixture_review('a')

    @contextmanager
    def placement():
        yield reviewed

    def progress(stage):
        setup = host.receipt()
        if stage == 'Replacing':
            assert setup['launch']['container_id'] == first.id
            assert setup['pending_spawn']['pose'] == reviewed['pose']
            assert first.id in host.containers
        if stage == 'Starting':
            folder = host.runtime / '1' / setup['launch']['folder']
            spawn = json.loads((folder / 'spawn.json').read_text())
            assert spawn['container_id'] != first.id and spawn['container_id'] == setup['launch']['container_id']
            assert spawn['hw_id'] == 1 and spawn['mode'] == 'sitl' and spawn['node_uuid'] == setup['node_uuid']
            assert spawn['pose'] == reviewed['pose'] and 'pending_spawn' not in setup

    second = host.act(replace_id=first.id, placement=placement, progress=progress)
    assert host.receipt()['launch']['container_id'] == second.id


def test_interrupted_creation_reuses_recorded_pose_without_station(host):
    @contextmanager
    def placement():
        yield fixture_review('b')

    def offline():
        raise AssertionError('The verified pending launch must not re-open station files')

    host.settings.create_error = 'created'
    with pytest.raises(RuntimeError, match='lost create response'):
        host.act(placement=placement)
    assert host.receipt()['launch']['spawn'] == fixture_review('b')['pose']
    recovered = host.act(placement=offline)
    assert host.receipt()['launch']['container_id'] == recovered.id
    assert host.events.count(('create',)) == 1


def test_changed_source_before_replacement_preserves_running_predecessor(host):
    first = host.act()
    reviewed = fixture_review('a')

    @contextmanager
    def placement():
        yield reviewed

    def interrupt(stage):
        if stage == 'Replacing':
            raise RuntimeError('interrupted before stopping old simulator')

    with pytest.raises(RuntimeError, match='interrupted'):
        host.act(placement=placement, replace_id=first.id, progress=interrupt)
    reviewed = fixture_review('b')
    with pytest.raises(ValueError, match='Station placement changed'):
        host.act(placement=placement, replace_id=first.id)
    assert host.containers[NAME] is first and host.receipt()['launch']['container_id'] == first.id
    assert 'pending_spawn' not in host.receipt()
    assert not any(event[0] == 'remove' for event in host.events)


def test_source_pin_lost_during_snapshot_exit_does_not_leave_replayable_placement(host):
    @contextmanager
    def placement():
        yield fixture_review('a')
        raise ValueError('station source replaced during review')

    with pytest.raises(ValueError, match='station source replaced'):
        host.act(placement=placement)
    assert host.receipt()['launch'] is None and 'pending_spawn' not in host.receipt()
    assert not host.events
