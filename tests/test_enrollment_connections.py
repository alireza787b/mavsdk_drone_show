"""Station-local connection review, route binding and portable intent."""
import pytest
from pydantic import ValidationError

from fleet_candidates import FleetCandidateConflictError
from src.enrollment_endpoints import ConnectionProbeRequest, ConnectionUpdate, ServiceIdentity
from src.project_data.resources import FleetEntry
from tests.test_enrollment_decision_sqlite import CANDIDATE, _open, _request, _seed, _submit


@pytest.fixture
def enrolled(tmp_path):
    store, registry = _seed(tmp_path, 'accept')
    _submit(store, registry, 'accept', _request('accept'))
    return store, registry


def identify(ip):
    return ServiceIdentity(hw_id='18', node_uuid='reviewed-node', runtime_mode='sitl', process_boot_id='serving-1')


def test_review_survives_restart_but_transferred_hint_is_inert(enrolled, tmp_path):
    store, registry = enrolled
    first = registry.inspect_connections(CANDIDATE)
    assert first.enabled is False and first.backup_ip is None
    proposal = ConnectionUpdate(expected_revision=first.revision, backup_ip='10.1.1.18', enabled=True)
    enabled = registry.save_connections(CANDIDATE, proposal, identify=identify, actor='operator')
    assert enabled.enabled and enabled.revision != first.revision
    assert FleetEntry.model_validate(store.read('fleet')[-1]).backup_ip == '10.1.1.18'
    _, restarted = _open(tmp_path)
    assert restarted.get_control_policy('18', first.primary_ip).revision == enabled.revision
    assert restarted.get_control_policy('18', '10.1.1.19') is None
    with pytest.raises(FleetCandidateConflictError):
        restarted.save_connections(CANDIDATE, proposal, identify=identify, actor='operator')
    off = ConnectionUpdate(expected_revision=enabled.revision, backup_ip=enabled.backup_ip, enabled=False)
    assert not restarted.save_connections(CANDIDATE, off, identify=None, actor='operator').enabled
    assert restarted.get_control_policy('18', first.primary_ip) is None


def test_probe_refuses_wrong_identity_and_collisions(enrolled):
    _, registry = enrolled
    revision = registry.inspect_connections(CANDIDATE).revision
    probe = ConnectionProbeRequest(expected_revision=revision, backup_ip='10.1.1.18')
    wrong = lambda address: identify(address).model_copy(update={'node_uuid': 'other-board'})
    assert not registry.probe_connection(CANDIDATE, probe, identify=wrong).verified
    with pytest.raises(FleetCandidateConflictError):
        registry.save_connections(CANDIDATE, ConnectionUpdate(**probe.model_dump(), enabled=True),
                                  identify=wrong, actor='operator')
    with pytest.raises(FleetCandidateConflictError):
        registry.probe_connection(CANDIDATE, probe.model_copy(update={'backup_ip': '192.0.2.12'}),
                                  identify=lambda address: pytest.fail('must check collision before IO'))


@pytest.mark.parametrize('address', ['127.0.0.1', '169.254.1.2', '10.0.0.1:8000', 'http://10.0.0.1', '10.0.0.1/x', 'localhost'])
def test_backup_has_a_fixed_unicast_ip(address):
    with pytest.raises(ValidationError):
        ConnectionProbeRequest(expected_revision='a'*64, backup_ip=address)


def test_proposal_rechecked_after_network_io(enrolled):
    from concurrent.futures import ThreadPoolExecutor

    store, registry = enrolled
    first = registry.inspect_connections(CANDIDATE)
    request = ConnectionUpdate(expected_revision=first.revision, backup_ip='10.1.1.18', enabled=True)

    def concurrent_edit(address):
        pending = request.model_copy(update={'enabled': False})
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(registry.save_connections, CANDIDATE, pending, identify=None, actor='another').result(2)
            assert result.revision != first.revision
        return identify(address)

    with pytest.raises(FleetCandidateConflictError):
        registry.save_connections(CANDIDATE, request, identify=concurrent_edit, actor='operator')
    assert not registry.inspect_connections(CANDIDATE).enabled


def test_reimporting_previous_pair_cannot_revive_station_approval(enrolled):
    store, registry = enrolled
    current = registry.inspect_connections(CANDIDATE)
    request = ConnectionUpdate(expected_revision=current.revision, backup_ip='10.1.1.18', enabled=True)
    enabled = registry.save_connections(CANDIDATE, request, identify=identify, actor='operator')
    previous = store.read('fleet')
    store.write('fleet', [{k: v for k, v in row.items() if k != 'backup_ip'} for row in previous])
    store.write('fleet', previous)
    assert registry.inspect_connections(CANDIDATE).revision != enabled.revision
    assert registry.get_control_policy(current.hw_id, current.primary_ip) is None


def test_station_failure_rolls_back_hint_and_review(enrolled, monkeypatch):
    store, registry = enrolled
    first = registry.inspect_connections(CANDIDATE)
    def fail(_):
        raise OSError('simulated station write error')
    monkeypatch.setattr(store, 'finish_receipt', fail)
    with pytest.raises(OSError):
        registry.save_connections(CANDIDATE, ConnectionUpdate(expected_revision=first.revision,
            backup_ip='10.1.1.18', enabled=True), identify=identify, actor='operator')
    assert registry.inspect_connections(CANDIDATE) == first
    assert store.pending_receipts() == {}


def test_wire_contract_and_admin_access(enrolled, monkeypatch):
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient
    from threading import Lock
    from types import SimpleNamespace
    from api_routes import enrollment_connections as routes

    _, registry = enrolled
    deps = SimpleNamespace(fleet_candidate_registry=registry, Params=SimpleNamespace(drone_api_port=7070),
                           telemetry_lock=Lock(), telemetry_data_all_drones={})
    async def actual_probe(address, port):
        assert port == 7070
        return identify(address)
    monkeypatch.setattr(routes, 'probe_service_identity', actual_probe)
    app = FastAPI()
    @app.middleware('http')
    async def session(request, next_handler):
        request.state.mds_auth_context = {'role': request.headers.get('x-test-role', 'admin'), 'username': 'tester'}
        return await next_handler(request)
    router = APIRouter()
    routes.add_enrollment_connection_routes(router, deps)
    app.include_router(router)
    client = TestClient(app)
    path = f'/api/v1/fleet/candidates/{CANDIDATE}/connections'
    assert client.get(path, headers={'x-test-role':'viewer'}).status_code == 403
    initial = client.get(path)
    assert initial.headers['Cache-Control'] == 'no-store'
    proposal = {'expected_revision': initial.json()['revision'], 'backup_ip': '10.1.1.18'}
    assert client.post(path+'/probe', json=proposal).json()['verified'] is True
    assert client.put(path, json={**proposal, 'enabled': True, 'verified': True}).status_code == 422
    enabled = client.put(path, json={**proposal, 'enabled': True}).json()
    assert enabled['enabled'] is True and enabled['observation'] is None
    assert client.put(path, json={**proposal, 'enabled': False}).status_code == 409
    proof = dict(service='telemetry', address=enabled['backup_ip'], path='backup',
                 revision=enabled['revision'], observed_at_ms=1797753600000)
    row = {'connection': proof, 'telemetry_available': True}
    deps.telemetry_data_all_drones[enabled['hw_id']] = row
    seen = client.get(path).json()
    assert seen['observation'] == proof and seen['observation_current'] is True
    row['telemetry_available'] = False
    seen = client.get(path).json()
    assert seen['observation'] == proof and seen['observation_current'] is False
    for wrong_address in ({'address': enabled['primary_ip']}, {'revision': initial.json()['revision']}):
        row['connection'] = {**proof, **wrong_address}
        assert client.get(path).json()['observation'] is None


def test_native_identity_binds_running_and_provisioned_board(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.settings.node_env_api import create_node_env_router
    from src.drone_api_routes import DRONE_IDENTITY_ROUTE
    import json
    manifest = tmp_path / 'identity.json'
    node = {'node_uuid': 'a', 'hw_id': 18, 'runtime_mode': 'sitl'}
    manifest.write_text(json.dumps(node))
    monkeypatch.setenv('MDS_NODE_IDENTITY_FILE', str(manifest))
    monkeypatch.setenv('MDS_HW_ID', '18')
    monkeypatch.setenv('MDS_MODE', 'sitl')
    app = FastAPI()
    app.include_router(create_node_env_router(lambda: 18))
    client = TestClient(app)
    seen = client.get(DRONE_IDENTITY_ROUTE)
    assert seen.status_code == 200 and seen.headers['Cache-Control'] == 'no-store'
    assert seen.json()['process_boot_id'] == client.get(DRONE_IDENTITY_ROUTE).json()['process_boot_id']
    assert seen.json()['node_uuid'] == 'a' and seen.json()['hw_id'] == '18'
    settings = client.get('/api/v1/system/env')
    assert settings.status_code == 200 and settings.headers['Cache-Control'] == 'no-store'
    assert settings.json()['process_boot_id'] == seen.json()['process_boot_id']
    manifest.write_text(json.dumps({**node, 'node_uuid': 'b'}))
    assert client.get(DRONE_IDENTITY_ROUTE).status_code == 409
    assert client.get('/api/v1/system/env').json()['process_boot_id'] is None


def test_identity_client_reads_native_response_and_never_follows_redirect(tmp_path, monkeypatch):
    import asyncio
    import json
    from fastapi import FastAPI
    from fastapi.responses import RedirectResponse
    import httpx
    from src.endpoint_probe import probe_service_identity
    from src.settings.node_env_api import create_node_env_router
    from src.drone_api_routes import DRONE_IDENTITY_ROUTE

    manifest = tmp_path / 'identity.json'
    manifest.write_text(json.dumps({'hw_id': 18, 'node_uuid': 'reviewed-node', 'runtime_mode': 'sitl'}))
    monkeypatch.setenv('MDS_NODE_IDENTITY_FILE', str(manifest))
    monkeypatch.setenv('MDS_HW_ID', '18')
    monkeypatch.setenv('MDS_MODE', 'sitl')
    app = FastAPI()
    @app.middleware('http')
    async def path(request, next_handler):
        assert request.url.path == DRONE_IDENTITY_ROUTE and request.url.port == 7100
        if request.url.hostname == '10.2.3.2':
            return RedirectResponse('http://10.2.3.1:7100'+DRONE_IDENTITY_ROUTE)
        return await next_handler(request)
    app.include_router(create_node_env_router(lambda: 18))
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(**kw, transport=httpx.ASGITransport(app=app)))
    result = asyncio.run(probe_service_identity('10.2.3.1', 7100))
    assert result.node_uuid == 'reviewed-node' and result.hw_id == '18'
    assert asyncio.run(probe_service_identity('10.2.3.2', 7100)) is None


def test_portable_station_snapshot_carries_only_address_intent(enrolled, tmp_path):
    from src.project_data.station_sources import ActiveStationInputs, inspect_station

    store, registry = enrolled
    first = registry.inspect_connections(CANDIDATE)
    request = ConnectionUpdate(expected_revision=first.revision, backup_ip='10.1.1.18', enabled=True)
    enabled = registry.save_connections(CANDIDATE, request, identify=identify, actor='operator')
    # Other legacy fixture rows omit required project fields. Transfer the reviewed enrolled row.
    row = store.read('fleet')[-1]
    result = inspect_station(tmp_path, 'real', active_inputs=ActiveStationInputs([row], [], None))['fleet']
    assert result.data == [{**row, 'backup_ip': '10.1.1.18'}]
    assert 'enabled' not in result.data[0] and enabled.revision not in str(result.data)


def test_protected_restore_keeps_review_and_new_enrollment_retires_it(enrolled, tmp_path):
    from shutil import copy2
    from uuid import uuid4

    store, registry = enrolled
    first = registry.inspect_connections(CANDIDATE)
    approved = registry.save_connections(CANDIDATE, ConnectionUpdate(expected_revision=first.revision,
        backup_ip='10.1.1.18', enabled=True), identify=identify, actor='operator')
    restored = tmp_path / 'protected-station'
    restored.mkdir()
    for path in (store.path, registry.state_path, registry.events_path):
        copy2(path, restored / path.name)
    copied, installed = _open(restored)
    assert installed.inspect_connections(CANDIDATE) == approved
    _submit(copied, installed, 'recover', _request('recover', uuid4(), ip=approved.primary_ip))
    after = installed.inspect_connections(CANDIDATE)
    assert after.incarnation != approved.incarnation and not after.enabled
    assert after.backup_ip == approved.backup_ip


def test_settings_uses_only_verified_read_and_fences_retired_review(enrolled, monkeypatch):
    import asyncio
    import httpx
    from types import SimpleNamespace
    from fastapi import HTTPException
    from api_routes import management

    store, registry = enrolled
    first = registry.inspect_connections(CANDIDATE)
    request = ConnectionUpdate(expected_revision=first.revision, backup_ip='10.1.1.18', enabled=True)
    enabled = registry.save_connections(CANDIDATE, request, identify=identify, actor='operator')
    deps = SimpleNamespace(Params=SimpleNamespace(drone_api_port=7100), fleet_candidate_registry=registry)
    monkeypatch.setattr(management, '_resolve_node_record', lambda *args: store.read('fleet')[-1])
    hosts = []
    scenario = 'wrong-primary'
    def read(request):
        assert request.method == 'GET' and request.url.path == '/api/v1/system/env'
        hosts.append(request.url.host)
        if scenario == 'preferred-down' and request.url.host == enabled.primary_ip:
            raise httpx.ConnectError('Preferred address unavailable.')
        if scenario == 'denied-primary':
            return httpx.Response(403)
        if scenario == 'race':
            registry.save_connections(CANDIDATE, ConnectionUpdate(expected_revision=enabled.revision,
                backup_ip='10.1.1.18', enabled=False), identify=None, actor='other')
        uuid = 'other' if (scenario == 'wrong-primary' and request.url.host == enabled.primary_ip) else enabled.node_uuid
        return httpx.Response(200, json={'node_uuid': uuid, 'hw_id': enabled.hw_id, 'revision': 's1', 'process_boot_id': 'p1',
            'values': [], 'summary': {'runtime_mode': enabled.runtime_mode, 'hw_id': int(enabled.hw_id)}})
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(**kw, transport=httpx.MockTransport(read)))
    def get():
        return asyncio.run(management._proxy_node_env_request(deps, enabled.hw_id, method='GET'))
    endpoint, payload = get()
    assert hosts == [enabled.primary_ip, enabled.backup_ip] and enabled.backup_ip in endpoint
    assert payload['connection_path'] == 'backup' and payload['connection_revision'] == enabled.revision
    hosts.clear()
    scenario = 'preferred-down'
    assert get()[1]['connection_path'] == 'backup'
    assert hosts == [enabled.primary_ip, enabled.backup_ip]
    hosts.clear()
    scenario = 'denied-primary'
    with pytest.raises(HTTPException) as denied:
        get()
    assert denied.value.status_code == 403 and hosts == [enabled.primary_ip]
    hosts.clear()
    scenario = 'race'
    with pytest.raises(HTTPException) as changed:
        get()
    assert changed.value.status_code == 409 and hosts == [enabled.primary_ip]
