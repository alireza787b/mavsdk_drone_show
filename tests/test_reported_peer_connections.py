"""An authenticated detected address can be approved for native peer reads."""
from types import SimpleNamespace

import httpx
import pytest
from fastapi import APIRouter

from api_routes import enrollment_connections
from api_routes.core import create_core_router
from schemas import FleetCandidateAnnounceRequest
from src.endpoint_probe import IdentityProbe, probe_service_identity_result
from src.enrollment_endpoints import ServiceIdentity
from src.project_data.node_cache import FleetPlanProjection
from tests.test_normal_configuration_publication import _configuration_recovery, fetch
from tests.test_receiver_configuration import prepared  # noqa: F401
from tests.test_receiver_configuration_api import api, headers  # noqa: F401


BACKUP = '10.99.17.14'


@pytest.fixture
def review_flow(api, monkeypatch):
    now = [1_800_000_000_000]
    monkeypatch.setattr('fleet_candidates._now_ms', lambda: now[0])
    node = api.query['node_uuid']
    candidate = api.registry.list_candidates(load_config=api.deps.load_config, runtime_mode='sitl', include_inactive=True)[0]
    connection = f'/api/v1/fleet/candidates/{candidate.candidate_id}/connections'
    api.deps.Params = SimpleNamespace(heartbeat_timeout=10, drone_api_port=7070)
    api.deps.handle_heartbeat_post = lambda **_: {'accepted': True}
    api.deps.observe_fleet_candidate_heartbeat = lambda body, **trust: api.registry.observe_heartbeat(
        body, load_config=api.deps.load_config, **trust)
    api.client.app.include_router(create_core_router(api.deps))
    routes = APIRouter()
    enrollment_connections.add_enrollment_connection_routes(routes, api.deps)
    api.client.app.include_router(routes)
    initial = api.client.get(connection, headers=headers(api.admin)).json()
    preferred = initial['primary_ip']
    receipt = {'expected_revision': initial['revision'], 'backup_ip': BACKUP}
    called = []
    identity = ServiceIdentity(hw_id='1', node_uuid=node, runtime_mode='sitl', process_boot_id='api-boot-1',
                               native_boot_id='native-boot-1')
    network = {preferred: IdentityProbe(identity), BACKUP: IdentityProbe(unreachable=True)}

    async def probe(address, port):
        assert port == 7070
        called.append(address)
        outcome = network.get(address, IdentityProbe(unreachable=True))
        return outcome() if callable(outcome) else outcome

    monkeypatch.setattr(enrollment_connections, 'probe_service_identity', probe)

    def heartbeat(token=api.drone, *, age=0, addresses=(BACKUP,), boot=identity.native_boot_id, tick=True):
        if tick:
            now[0] += 1
        timestamp = now[0] - age
        report = {'node_uuid': node, 'hw_id': '1', 'runtime_mode': 'sitl', 'observed_at_ms': timestamp,
                  'addresses': [dict(ip=address, interface='eth0', network='lan') for address in addresses]}
        return api.client.post('/api/v1/fleet/heartbeats', headers=headers(token) if token else {}, json={
            'hw_id': '1', 'pos_id': 7, 'runtime_mode': 'sitl', 'timestamp': timestamp, 'ip': preferred,
            'network_info': {'enrollment_endpoints': report, 'machine_token_id': api.drone['id'],
                             'native_lifecycle': {'node_uuid': node, 'hw_id': '1', 'runtime_mode': 'sitl',
                                 'state': 'active', 'machine_token_id': api.drone['id'],
                                 'running': {'revision': 1, 'digest': 'a' * 64, 'boot_id': boot}}},
        })

    return SimpleNamespace(api=api, now=now, heartbeat=heartbeat, network=network, identity=identity,
        calls=called, preferred=preferred, candidate=candidate, connection=connection,
        inspect=lambda: api.client.get(connection, headers=headers(api.admin)).json(),
        verify=lambda **change: api.client.post(connection + '/probe', headers=headers(api.admin), json={**receipt, **change}),
        save=lambda **change: api.client.put(connection, headers=headers(api.admin), json={**receipt, 'enabled': True, **change}))


def test_real_authenticated_report_publishes_only_native_peer_approval(review_flow):
    flow = review_flow
    assert flow.heartbeat().status_code == 200
    probe = flow.verify().json()
    assert probe['verified'] and probe['proof_mode'] == 'reported_peer'
    assert flow.calls == [BACKUP, flow.preferred]
    result = flow.save()
    assert result.status_code == 200, result.text
    assert result.json()['enabled'] and result.json()['proof_mode'] == 'reported_peer'
    assert flow.calls == [BACKUP, flow.preferred] * 2
    policy = flow.api.registry.get_control_policy('1', flow.preferred)
    assert policy.proof_mode == 'reported_peer'
    projection = FleetPlanProjection.model_validate(fetch(flow.api).json()['projection'])
    assert projection.endpoint_policies == [policy]
    flow.now[0] += 120_000
    assert flow.inspect()['enabled']  # A missed heartbeat does not remove a saved approval during an outage.


def test_managed_identity_route_matches_authenticated_running_boot(review_flow, tmp_path, monkeypatch):
    import json

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.drone_api_routes import DRONE_IDENTITY_ROUTE
    from src.project_data.native_context import SelectedNativeContext
    from src.settings.identity import bind_service_identity
    from src.settings.node_env_api import create_node_env_router

    flow = review_flow
    projection = FleetPlanProjection.model_validate(fetch(flow.api).json()['projection'])
    context = SelectedNativeContext.from_projection(projection, process_boot_id=flow.identity.native_boot_id,
                                                   hw_id=1, mode='sitl')
    manifest = tmp_path / 'identity.json'
    installed = {'node_uuid': flow.identity.node_uuid, 'hw_id': 1, 'runtime_mode': 'sitl'}
    manifest.write_text(json.dumps(installed))
    monkeypatch.setenv('MDS_NODE_IDENTITY_FILE', str(manifest))
    monkeypatch.setenv('MDS_HW_ID', '1')
    monkeypatch.setenv('MDS_MODE', 'sitl')
    native = FastAPI()
    serve = bind_service_identity(lambda: 1, native_context=context)
    native.include_router(create_node_env_router(lambda: 1, serving_identity=serve))
    with TestClient(native) as consumer:
        response = consumer.get(DRONE_IDENTITY_ROUTE)
        assert response.status_code == 200
        service = ServiceIdentity.model_validate(response.json())
        assert service.native_boot_id == context.process_boot_id != service.process_boot_id
        flow.network[flow.preferred] = IdentityProbe(service)
        assert flow.heartbeat().status_code == 200
        assert flow.verify().json()['proof_mode'] == 'reported_peer'

        manifest.write_text(json.dumps({**installed, 'node_uuid': 'replacement-board'}))
        assert consumer.get(DRONE_IDENTITY_ROUTE).status_code == 409
        flow.network[flow.preferred] = IdentityProbe(serve())
        assert flow.verify().json()['verified'] is False


@pytest.mark.parametrize('bad_evidence', ['foreign-token', 'shared-token', 'unauthenticated', 'manual', 'stale',
                                           'replayed', 'different-boot', 'invalid-reply', 'foreign-reply'])
def test_indirect_approval_rejects_untrusted_or_contradictory_evidence(review_flow, bad_evidence, monkeypatch):
    flow = review_flow
    request = {}
    if bad_evidence == 'foreign-token':
        assert flow.heartbeat(flow.api.other).status_code == 200
    elif bad_evidence == 'shared-token':
        assert flow.heartbeat().status_code == 200
        flow.api.registry.announce_candidate(FleetCandidateAnnounceRequest(
            node_uuid='other-board', hw_id='2', runtime_mode='sitl'), load_config=flow.api.deps.load_config,
            machine_token_id=flow.api.drone['id'])
    elif bad_evidence == 'unauthenticated':
        monkeypatch.setenv('MDS_API_AUTH_ENABLED', 'false')
        assert flow.heartbeat(None).status_code == 200
    elif bad_evidence == 'manual':
        assert flow.heartbeat().status_code == 200
        request['backup_ip'] = '10.99.17.15'
    elif bad_evidence == 'stale':
        assert flow.heartbeat().status_code == 200
        flow.now[0] += 120_000
    elif bad_evidence == 'replayed':
        assert flow.heartbeat().status_code == 200
        assert flow.heartbeat(addresses=()).status_code == 200
        assert flow.heartbeat(age=1, tick=False).status_code == 200
    elif bad_evidence == 'different-boot':
        assert flow.heartbeat(boot='retired-native-process').status_code == 200
    elif bad_evidence == 'invalid-reply':
        assert flow.heartbeat().status_code == 200
        flow.network[BACKUP] = IdentityProbe()
    else:
        assert flow.heartbeat().status_code == 200
        flow.network[BACKUP] = IdentityProbe(flow.identity.model_copy(update={'node_uuid': 'other-board'}))
    assert flow.verify(**request).json()['verified'] is False
    assert flow.save(**request).status_code == 409
    assert flow.inspect()['enabled'] is False
    if bad_evidence != 'different-boot':
        assert flow.preferred not in flow.calls


def test_direct_check_takes_precedence_and_preserves_wire_format(review_flow):
    flow = review_flow
    assert flow.heartbeat().status_code == 200
    flow.network[BACKUP] = IdentityProbe(flow.identity)
    result = flow.save()
    assert result.status_code == 200 and result.json()['proof_mode'] == 'direct'
    assert flow.calls == [BACKUP]
    policy = flow.api.registry.get_control_policy('1', flow.preferred)
    assert policy.proof_mode == 'direct' and 'proof_mode' not in policy.model_dump()


def test_report_expiring_during_preferred_check_cannot_save(review_flow):
    flow = review_flow
    assert flow.heartbeat().status_code == 200

    def expired_report():
        flow.now[0] += 120_000
        return IdentityProbe(flow.identity)

    flow.network[flow.preferred] = expired_report
    assert flow.save().status_code == 409
    assert flow.inspect()['enabled'] is False


def test_competing_identity_during_preferred_check_retires_review(review_flow):
    flow = review_flow
    assert flow.heartbeat().status_code == 200

    def competing_receiver():
        flow.api.registry.announce_candidate(FleetCandidateAnnounceRequest(
            node_uuid='new-board', hw_id='1', runtime_mode='sitl'), load_config=flow.api.deps.load_config,
            machine_token_id=flow.api.other['id'])
        return IdentityProbe(flow.identity)

    flow.network[flow.preferred] = competing_receiver
    assert flow.save().status_code == 409
    assert flow.api.registry.get_control_policy('1', flow.preferred) is None


def test_reviewed_principal_rotation_retires_approval_and_old_report(review_flow):
    from uuid import uuid4

    flow = review_flow
    assert flow.heartbeat().status_code == 200
    verified = flow.save()
    assert verified.status_code == 200, verified.text
    auth = headers(flow.api.admin)
    recovery = _configuration_recovery(flow.api)
    review = flow.api.client.get(recovery, headers=auth).json()
    rotated = flow.api.client.put(recovery, headers={**auth, 'If-Match': review['review']},
                                  json={'request_id': str(uuid4()), 'machine_token_id': flow.api.other['id']})
    assert rotated.status_code == 200, rotated.text
    assert not flow.inspect()['enabled']
    assert flow.heartbeat().status_code == 200
    revision = flow.inspect()['revision']
    assert flow.save(expected_revision=revision).status_code == 409
    assert flow.heartbeat(flow.api.other).status_code == 200
    new = flow.save(expected_revision=revision)
    assert new.status_code == 200 and new.json()['proof_mode'] == 'reported_peer'


@pytest.mark.asyncio
@pytest.mark.parametrize('status', [301, 401, 403, 404, 500, 200, 'transport'])
async def test_probe_classifies_only_connection_failures_as_unreachable(monkeypatch, status):
    client = httpx.AsyncClient

    def respond(request):
        if status == 'transport':
            raise httpx.ConnectError('no route', request=request)
        return httpx.Response(status, stream=httpx.ByteStream(b'invalid identity'))

    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kw: client(**kw, transport=httpx.MockTransport(respond)))
    result = await probe_service_identity_result(BACKUP, 7070)
    assert result.identity is None and result.unreachable is (status == 'transport')
