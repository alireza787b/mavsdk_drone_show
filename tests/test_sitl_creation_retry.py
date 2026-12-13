from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

from docker.errors import APIError, NotFound
from docker.types import Mount
import pytest
from requests import Response

from src.project_data import sitl_creation as creation
from src.project_data import sitl_lifecycle as lifecycle


ENGINE = '5bd71896-c213-4919-a2d2-2f4b1b9eebbb'
IMAGE = 'sha256:' + 'b' * 64
NAME = 'drone-1'
GENERATION = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
ZERO_TIME = '0001-01-01T00:00:00Z'
CREATED = dict(Status='created', Pid=0, Running=False, Restarting=False, Paused=False, Dead=False,
               StartedAt=ZERO_TIME, FinishedAt=ZERO_TIME)
EXITED = dict(CREATED, Status='exited', StartedAt='2026-12-13T23:59:48Z', FinishedAt='2026-12-13T23:59:49Z')


@pytest.fixture
def simulator(tmp_path):
    runtime, code = tmp_path / 'slots', tmp_path / 'code'
    code.mkdir()
    setup_path = runtime / '1/setup.json'
    fixtures = SimpleNamespace(ledger='clean', create_error=None, start_result='running', remove_error=None)
    active, engine_events, worker_specs = {}, [], []

    class Container:
        def __init__(self, spec):
            self.id = f'{len(engine_events):064x}'
            mounts = [dict(Type=row['Type'], Source=row['Source'], Destination=row['Target'], RW=not row['ReadOnly'])
                      for row in spec['mounts']]
            self.attrs = dict(Id=self.id, Image=spec['image'], Name='/' + NAME,
                Config=dict(User=spec['user'], Labels=spec['labels'], Env=[f'{k}={v}' for k, v in spec['environment'].items()]),
                HostConfig=dict(PidMode='', Privileged=False, AutoRemove=False, RestartPolicy=spec['restart_policy']),
                Mounts=mounts, State=CREATED.copy())

        def start(self):
            assert receipt()['launch']['phase'] == 'starting'
            engine_events.append(('start', self.id))
            if fixtures.start_result == 'rejected':
                raise RuntimeError('start rejected before execution')
            self.attrs['State'] = (EXITED.copy() if fixtures.start_result == 'exited'
                                  else dict(CREATED, Status='running', Pid=52, Running=True))

        def reload(self):
            assert active[self.id] is self

        def update(self, *, restart_policy):
            self.attrs['HostConfig']['RestartPolicy'] = restart_policy

        def stop(self, *, timeout):
            engine_events.append(('stop', self.id))
            self.attrs['State'] = EXITED.copy()

        def wait(self, *, condition, timeout):
            assert condition == 'not-running'
            return {'StatusCode': 1}

        def remove(self, *, force):
            assert force is False and fixtures.ledger == 'clean'
            engine_events.append(('remove', self.id, receipt()['launch']['phase']))
            if fixtures.remove_error == 'before':
                raise RuntimeError('lost remove response')
            del active[self.id]
            del active[NAME]
            if fixtures.remove_error == 'after':
                raise RuntimeError('lost remove response')

    class Worker:
        def __init__(self, spec):
            self.action = spec['command'][1]
            if self.action == '--retire-native-run':
                mount, = [mount for mount in spec['mounts'] if mount['Target'] == '/run/mds-proof']
                proof = json.loads((Path(mount['Source']) / 'stopped.json').read_text())
                assert proof['container_id'] == active[NAME].id and proof['generation'] == GENERATION

        def start(self):
            if self.action == '--retire-native-run':
                fixtures.ledger = 'clean'

        def wait(self, *, timeout):
            return {'StatusCode': 0}

        def logs(self, **kwargs):
            if self.action == '--fresh':
                result = {'status': 'prepared'}
            elif self.action == '--retire-native-run':
                result = dict(status='retired', generation=GENERATION, method='docker-private-pid-exited')
            else:
                result = dict(status='native_run', run=dict(state=fixtures.ledger, generation=GENERATION))
            return json.dumps(result).encode()

        def remove(self, *, force):
            assert force is True

    class Collection:
        def get(self, identity):
            if identity not in active:
                raise NotFound('container missing')
            return active[identity]

        def create(self, **spec):
            if 'entrypoint' in spec:
                worker_specs.append(deepcopy(spec))
                return Worker(spec)
            engine_events.append(('create',))
            if fixtures.create_error == 'transport':
                raise RuntimeError('lost create response')
            if fixtures.create_error in ('reject', 'reject-with-object'):
                if fixtures.create_error == 'reject-with-object':
                    active[NAME] = Container(spec)
                response = Response()
                response.status_code = 400
                raise APIError('invalid create configuration', response=response)
            result = Container(spec)
            active[NAME] = active[result.id] = result
            return result

    client = SimpleNamespace(containers=Collection(), images=SimpleNamespace(get=lambda _: SimpleNamespace(id=IMAGE)),
                             info=lambda: {'ID': ENGINE})

    def create(*, mounts=(), replace_id=None, command=('start',)):
        return creation.create_managed_slot(client, runtime_root=runtime, hw_id=1, code_root=code, image='local',
            create_kwargs=dict(name=NAME, environment={'MDS_BASE_DIR': '/opt/mds'}, mounts=list(mounts), command=list(command)),
            replace_id=replace_id, readonly_sources=tuple(mount['Source'] for mount in mounts))

    def remove(target, *, sources=()):
        return lifecycle.managed_slot_action(client, target, 'remove', runtime_root=runtime, code_root=code,
                                             readonly_sources=sources)

    def receipt():
        return json.loads(setup_path.read_text())

    return SimpleNamespace(create=create, remove=remove, receipt=receipt, active=active, options=fixtures,
                           events=engine_events, workers=worker_specs, root=runtime, code=code, setup_path=setup_path)


@pytest.mark.parametrize('replace', [False, True])
def test_definitive_create_rejection_allows_a_fixed_explicit_retry(simulator, replace):
    previous = simulator.create().id if replace else None
    simulator.options.create_error = 'reject'
    with pytest.raises(APIError):
        simulator.create(replace_id=previous, command=('invalid',))
    before = simulator.receipt()
    simulator.options.create_error = None
    result = simulator.create(replace_id=previous, command=('corrected',))
    assert simulator.receipt()['node_uuid'] == before['node_uuid']
    assert simulator.receipt()['launch']['container_id'] == result.id
    assert [worker['command'][1] for worker in simulator.workers].count('--fresh') == 1


@pytest.mark.parametrize('error', ['transport', 'reject-with-object'])
def test_unresolved_create_cannot_replay_or_retire_its_receipt(simulator, error):
    simulator.options.create_error = error
    with pytest.raises((APIError, RuntimeError)):
        simulator.create()
    before = simulator.receipt()
    assert before['launch']['phase'] == 'creating'
    simulator.options.create_error = None
    with pytest.raises(ValueError):
        simulator.create(command=('different',))
    assert simulator.receipt() == before
    assert simulator.events.count(('create',)) == 1


@pytest.mark.parametrize('remove_error', [None, 'before', 'after'])
def test_early_exit_then_verified_removal_recovers_exact_slot(simulator, remove_error):
    simulator.options.start_result = 'exited'
    with pytest.raises(ValueError, match='startup remains unresolved'):
        simulator.create()
    old = simulator.active[NAME]
    before = simulator.receipt()
    data = simulator.root / '1/data/cache-marker'
    data.touch()
    simulator.options.ledger = 'active'
    simulator.options.remove_error = remove_error
    if remove_error:
        with pytest.raises(RuntimeError, match='lost remove response'):
            simulator.remove(old)
    else:
        assert simulator.remove(old)
    assert simulator.receipt()['launch']['phase'] == 'retired'
    assert simulator.receipt()['launch']['container_id'] == old.id
    assert simulator.events[-1] == ('remove', old.id, 'retired')
    assert any(worker['command'][1] == '--retire-native-run' for worker in simulator.workers)
    simulator.options.remove_error = None
    simulator.options.start_result = 'running'
    if remove_error == 'before':
        # A previous stopped proof does not authorize removal after a raw Docker start.
        old.attrs['State'] = dict(CREATED, Status='running', Pid=55, Running=True)
        simulator.options.ledger = 'active'
    new = simulator.create(replace_id=old.id if remove_error == 'before' else None)
    assert simulator.receipt()['node_uuid'] == before['node_uuid'] and data.is_file()
    assert new.id != old.id
    assert [worker['command'][1] for worker in simulator.workers].count('--fresh') == 1
    if remove_error == 'before':
        assert ('stop', old.id) in simulator.events
        assert [worker['command'][1] for worker in simulator.workers].count('--retire-native-run') == 2


def test_missing_pending_id_requires_verified_retirement_even_with_exact_replace_id(simulator):
    simulator.options.start_result = 'exited'
    with pytest.raises(ValueError, match='startup remains unresolved'):
        simulator.create()
    old = simulator.active.pop(NAME)
    del simulator.active[old.id]
    with pytest.raises(ValueError, match='creation remains unresolved'):
        simulator.create(replace_id=old.id)
    assert simulator.events.count(('create',)) == 1


@pytest.mark.parametrize('bad_observation', [None, 'start-history', 'active-ledger'])
def test_rejected_start_removal_requires_zero_start_history_and_clean_ledger(simulator, bad_observation):
    simulator.options.start_result = 'rejected'
    with pytest.raises(RuntimeError, match='start rejected'):
        simulator.create()
    old = simulator.active[NAME]
    if bad_observation == 'start-history':
        old.attrs['State']['StartedAt'] = EXITED['StartedAt']
    elif bad_observation == 'active-ledger':
        simulator.options.ledger = 'active'
    if bad_observation:
        with pytest.raises(ValueError, match='never started'):
            simulator.remove(old)
        assert simulator.active[NAME] is old and simulator.receipt()['launch']['phase'] == 'starting'
    else:
        assert simulator.remove(old)
        assert simulator.receipt()['launch']['phase'] == 'retired'
        assert not any(worker['command'][1] == '--retire-native-run' for worker in simulator.workers)


@pytest.mark.parametrize('published', [False, True])
def test_retirement_receipt_write_failure_leaves_exact_id_available(simulator, monkeypatch, published):
    old = simulator.create()
    write = lifecycle.write_json

    def fail(path, value):
        if published:
            write(path, value)
        raise OSError('injected receipt write failure')

    with monkeypatch.context() as patch:
        patch.setattr(lifecycle, 'write_json', fail)
        with pytest.raises(OSError, match='receipt write failure'):
            simulator.remove(old)
    assert simulator.active[NAME] is old
    new = simulator.create(replace_id=old.id)
    assert new.id != old.id
    assert simulator.events.count(('remove', old.id, 'retired')) == 1


@pytest.mark.parametrize('ledger', ['missing', 'active'])
def test_retired_receipt_does_not_override_prepared_ledger(simulator, ledger):
    old = simulator.create()
    simulator.remove(old)
    simulator.options.ledger = ledger
    with pytest.raises(ValueError, match='Missing or active native custody'):
        simulator.create(replace_id=old.id)
    assert simulator.events.count(('create',)) == 1
    assert [worker['command'][1] for worker in simulator.workers].count('--fresh') == 1


def test_stale_setup_receipt_does_not_authorize_removal(simulator):
    old = simulator.create()
    forged = simulator.receipt()
    forged['launch']['container_id'] = '8' * 64
    simulator.setup_path.write_text(json.dumps(forged))
    with pytest.raises(ValueError, match='setup receipt|creation receipt'):
        simulator.remove(old)
    assert old is simulator.active[NAME]


@pytest.mark.parametrize('rotate', [False, True])
def test_replace_with_changed_mounts_uses_old_approval_and_omits_secrets_from_workers(simulator, tmp_path, rotate):
    secret = tmp_path / 'old-token'
    secret.touch()
    replacement = tmp_path / 'new-token'
    replacement.touch()
    target = '/run/secrets/mds_gcs_api_token'
    old = simulator.create(mounts=[Mount('/opt/mds', str(simulator.code), type='bind', read_only=True),
        Mount(target, str(secret), type='bind', read_only=True)])
    secret.unlink()
    mounts = [Mount(target, str(replacement), type='bind', read_only=True)] if rotate else []
    new = simulator.create(replace_id=old.id, mounts=mounts)
    assert old.id != new.id
    for spec in simulator.workers:
        assert all(mount['Target'] != target for mount in spec['mounts'])
    assert any(mount['Target'] == '/opt/mds' for mount in simulator.workers[0]['mounts'])


def test_allowed_source_cannot_mount_at_unapproved_destination(simulator, tmp_path):
    secret = str(tmp_path / 'token')
    old = simulator.create(mounts=[Mount('/run/secrets/mds_gcs_api_token', secret, type='bind', read_only=True)])
    mount, = [row for row in old.attrs['Mounts'] if row['Source'] == secret]
    mount['Destination'] = '/etc/unapproved'
    with pytest.raises(ValueError, match='unexpected host mount'):
        simulator.remove(old, sources=(secret,))
    assert old is simulator.active[NAME]
