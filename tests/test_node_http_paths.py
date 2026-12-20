"""Approved address selection never changes a request's recipient or receipt semantics."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

import node_http
from src.endpoint_paths import identity_headers, install_identity_guard
from src.enrollment_endpoints import ServiceIdentity
from tests.test_endpoint_paths import policy


@pytest.fixture
def binding(monkeypatch):
    expected = policy()
    source = SimpleNamespace(value=expected)
    source.get = lambda hw, ip: source.value if (hw, ip) == (expected.hw_id, expected.primary_ip) else None
    native = ServiceIdentity(hw_id=expected.hw_id, node_uuid=expected.node_uuid,
                             runtime_mode=expected.runtime_mode, process_boot_id='boot-1', target_guard=True)
    probes = []

    async def probe(address, port, **kwargs):
        probes.append(address)
        return native

    monkeypatch.setattr(node_http, 'probe_service_identity', probe)
    return expected, source, native, probes


def bound(client, binding):
    expected, source, _, _ = binding
    return node_http.NodeHttpClient(client, source=source, port=7070).for_target(expected.hw_id, expected.primary_ip)


@pytest.mark.parametrize('status', [200, 401, 403, 404, 409, 422, 503])
async def test_verified_application_status_is_preserved_without_alternate_submission(binding, status):
    expected, _, native, probes = binding
    requests = []
    def serve(request):
        requests.append(request)
        return httpx.Response(status, json={'detail': 'owner response'}, headers=identity_headers(native))
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5) as client:
        response = await bound(client, binding).get(f'http://{expected.primary_ip}:7070/state', headers=None)
    assert response.status_code == status and response.json()['detail'] == 'owner response'
    assert len(requests) == 1 and not probes


async def test_post_selects_backup_before_single_submission_and_preserves_phase_limits(binding, monkeypatch):
    expected, _, native, probes = binding
    async def probe(address, port, **kwargs):
        probes.append(address)
        return None if address == expected.primary_ip else native
    monkeypatch.setattr(node_http, 'probe_service_identity', probe)
    requests = []
    def serve(request):
        requests.append(request)
        assert request.extensions['timeout']['connect'] == .01
        assert request.headers['host'] == f'{expected.backup_ip}:7070'
        return httpx.Response(200, json={'receipt': 'same-id'}, headers=identity_headers(native))
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=httpx.Timeout(1, connect=.01)) as client:
        target = bound(client, binding)
        response = await target.post(f'http://{expected.primary_ip}:7070/command', json={'id': 'same-id'},
                                     headers=[('Host', 'unrelated'), ('x-mds-target-uuid', 'caller-supplied')])
    assert response.json() == {'receipt': 'same-id'}
    assert len(requests) == 1 and requests[0].url.host == expected.backup_ip
    assert requests[0].headers['X-MDS-Target-Process'] == native.process_boot_id
    assert requests[0].headers.get_list('X-MDS-Target-UUID') == [native.node_uuid]
    assert probes == [expected.primary_ip, expected.backup_ip]


@pytest.mark.parametrize('method', ['POST', 'GET'])
async def test_lost_reply_is_never_replayed_with_a_credential(binding, method):
    expected, _, _, probes = binding
    requests = []
    def serve(request):
        requests.append(request)
        raise httpx.ReadTimeout('reply lost', request=request)
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5,
                                 headers={'X-Job-Token': 'synthetic-only'}) as client:
        target = bound(client, binding)
        with pytest.raises(httpx.ReadTimeout):
            await target.request(method, f'http://{expected.primary_ip}:7070/jobs')
        assert target.paths.active_address is None
    assert len(requests) == 1 and probes == [expected.primary_ip]


async def test_per_request_cookie_also_requires_single_submission(binding):
    expected, _, _, probes = binding
    calls = []

    def serve(request):
        assert request.headers['cookie'] == 'session=synthetic'
        calls.append(request)
        raise httpx.ReadError('reply unavailable')

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5) as client:
        with pytest.warns(DeprecationWarning, match='per-request'):
            with pytest.raises(httpx.ReadError):
                await bound(client, binding).get(f'http://{expected.primary_ip}:7070/download',
                                                 cookies={'session': 'synthetic'})
    assert len(calls) == 1 and probes == [expected.primary_ip]


@pytest.mark.parametrize('method', ['head', 'options'])
async def test_other_read_methods_do_not_bypass_the_target(binding, method):
    expected, _, native, probes = binding
    addresses = []

    def serve(request):
        addresses.append(request.url.host)
        assert request.headers['X-MDS-Target-UUID'] == native.node_uuid
        if request.url.host == expected.primary_ip:
            raise httpx.ConnectError('preferred unavailable')
        assert request.method == method.upper()
        return httpx.Response(204, headers=identity_headers(native))

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5) as client:
        result = await getattr(bound(client, binding), method)(f'http://{expected.primary_ip}:7070/resource')
    assert result.status_code == 204
    assert addresses == [expected.primary_ip, expected.backup_ip] and not probes


@pytest.mark.parametrize('method,body', [('GET', None), ('DELETE', {'fixture': True})])
async def test_generic_request_preserves_httpx_options_for_all_methods(binding, method, body):
    expected, _, native, _ = binding
    requests = []

    def serve(request):
        requests.append(request)
        return httpx.Response(200, headers=identity_headers(native))

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5) as client:
        response = await bound(client, binding).request(method, f'http://{expected.primary_ip}:7070/resource',
                                                       headers={'X-Job-Token': 'synthetic'}, json=body)
    assert response.status_code == 200
    request, = requests
    assert request.method == method
    assert request.content == (b'' if body is None else b'{"fixture":true}')


@pytest.mark.parametrize('problem', ['userinfo', float('inf'), float('nan')])
async def test_invalid_target_or_budget_never_calls_probe_or_service(binding, problem):
    expected, _, _, probes = binding

    def forbidden(_):
        pytest.fail('must validate the request before contacting the service')

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden), timeout=.5) as client:
        target = bound(client, binding)
        if problem == 'userinfo':
            url = f'http://user:fixture@{expected.primary_ip}:7070/resource'
            with pytest.raises(httpx.ConnectError, match='reviewed aircraft target'):
                await target.get(url)
        else:
            with pytest.raises(ValueError, match='bounded request timeout'):
                await target.get(f'http://{expected.primary_ip}:7070/resource', timeout=problem)
    assert not probes


async def test_process_change_after_preflight_is_unconfirmed_not_resubmitted(binding):
    expected, _, native, _ = binding
    requests = []
    def serve(request):
        requests.append(request)
        changed = native.model_copy(update={'process_boot_id': 'boot-2'})
        return httpx.Response(200, json={'ok': True}, headers=identity_headers(changed))
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5) as client:
        target = bound(client, binding)
        with pytest.raises(httpx.ReadError, match='serving process'):
            await target.post(f'http://{expected.primary_ip}:7070/write')
        assert target.paths.active_address is None
    assert len(requests) == 1


async def test_frozen_recipient_is_not_forwarded_when_approval_disappears(binding):
    expected, source, _, probes = binding
    def forbidden(request):
        pytest.fail('must not submit after revocation')
    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden), timeout=.5) as client:
        target = bound(client, binding)
        source.value = None
        with pytest.raises(httpx.RequestError):
            await target.post(f'http://{expected.primary_ip}:7070/write')
    assert not probes


async def test_live_address_claim_invalidates_warm_station_binding_without_sqlite_write(tmp_path, monkeypatch):
    import fleet_candidates
    from endpoint_policy_source import StationEndpointPolicies
    from schemas import FleetCandidateAnnounceRequest
    from src.enrollment_endpoints import ConnectionUpdate
    from tests.test_enrollment_connections import identify
    from tests.test_enrollment_decision_sqlite import CANDIDATE, _request, _seed, _submit

    now = [1_798_000_000_000]
    monkeypatch.setattr(fleet_candidates, '_now_ms', lambda: now[0])
    store, registry = _seed(tmp_path, 'accept')
    _submit(store, registry, 'accept', _request('accept'))
    load = lambda: store.read('fleet')
    peer = registry.announce_candidate(FleetCandidateAnnounceRequest(
        hw_id='19', node_uuid='peer', runtime_mode='sitl', primary_control_ip='192.0.2.19'), load_config=load)
    review = registry.inspect_connections(CANDIDATE)
    backup = '10.1.1.18'
    registry.save_connections(CANDIDATE, ConnectionUpdate(expected_revision=review.revision,
        backup_ip=backup, enabled=True), identify=identify, actor='operator')
    source = StationEndpointPolicies(registry)

    def forbidden(_):
        pytest.fail('a stale route must not reach the service')

    async def no_probe(*args, **kwargs):
        pytest.fail('a stale route must not reach an identity probe')

    monkeypatch.setattr(node_http, 'probe_service_identity', no_probe)
    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden), timeout=.5) as client:
        routed = node_http.NodeHttpClient(client, source=source, port=7070)
        approved = source.get(review.hw_id, review.primary_ip)
        assert approved is not None
        retained = routed.for_target(review.hw_id, review.primary_ip, expected_policy=approved)
        before = store.path.stat()
        now[0] += 10
        registry.observe_heartbeat({
            'hw_id': peer.hw_id, 'runtime_mode': peer.runtime_mode, 'ip': '192.0.2.19',
            'timestamp': now[0], 'network_info': {'enrollment_endpoints': {
                'hw_id': peer.hw_id, 'node_uuid': peer.node_uuid, 'runtime_mode': peer.runtime_mode,
                'observed_at_ms': now[0], 'addresses': [{'interface': 'eth0', 'network': 'lan', 'ip': backup}],
            }},
        }, load_config=load)
        after = store.path.stat()
        assert after.st_ino == before.st_ino and after.st_mtime_ns == before.st_mtime_ns
        assert source.get(review.hw_id, review.primary_ip) is None
        with pytest.raises(httpx.ConnectError, match='changed before submission'):
            routed.for_target(review.hw_id, review.primary_ip, expected_policy=approved)
        with pytest.raises(httpx.ConnectError):
            await retained.post(f'http://{review.primary_ip}:7070/change')
        now[0] += 600_000
        assert source.get(review.hw_id, review.primary_ip) == approved


async def test_actual_build_send_stream_closes_on_approval_change(binding):
    expected, source, native, probes = binding
    closed = []
    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'first'
            pytest.fail('must check revocation before requesting the next byte')
        async def aclose(self):
            closed.append(True)
    def serve(request):
        return httpx.Response(200, stream=Body(), headers=identity_headers(native))
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5) as client:
        target = bound(client, binding)
        request = target.build_request('GET', f'http://{expected.primary_ip}:7070/content',
                                       headers={'X-Job-Token': 'synthetic-only'})
        response = await target.send(request, stream=True)
        chunks = []
        try:
            with pytest.raises(httpx.ReadError, match='changed during'):
                async for chunk in response.aiter_bytes():
                    chunks.append(chunk)
                    source.value = None
            assert closed == [True]
        finally:
            await response.aclose()
    assert chunks == [b'first'] and closed == [True] and probes == [expected.primary_ip]


async def test_actual_build_send_stream_closes_on_body_cancellation(binding):
    expected, _, native, probes = binding
    entered = asyncio.Event()
    closed = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            entered.set()
            await asyncio.Event().wait()
            yield b'never received'

        async def aclose(self):
            closed.append(True)

    def serve(request):
        return httpx.Response(200, stream=Body(), headers=identity_headers(native))

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5) as client:
        target = bound(client, binding)
        request = target.build_request('GET', f'http://{expected.primary_ip}:7070/content')
        response = await target.send(request, stream=True)
        first = asyncio.create_task(anext(response.aiter_bytes()))
        await entered.wait()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert closed == [True]
        await response.aclose()
    assert closed == [True] and probes == [expected.primary_ip]


async def test_stream_acquisition_deadline_preserves_httpx_outcome(binding):
    expected, _, _, probes = binding
    calls = []

    async def serve(request):
        calls.append(request)
        await asyncio.Event().wait()

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.05) as client:
        target = bound(client, binding)
        request = target.build_request('GET', f'http://{expected.primary_ip}:7070/content')
        with pytest.raises(httpx.ReadTimeout, match='reply is unconfirmed'):
            await target.send(request, stream=True)
    assert len(calls) == 1 and probes == [expected.primary_ip]


async def test_bound_stream_uses_selected_host_and_accepts_owner_send_options(binding, monkeypatch):
    expected, _, native, probes = binding

    async def identify(address, *args, **kwargs):
        probes.append(address)
        return native if address == expected.backup_ip else None

    monkeypatch.setattr(node_http, 'probe_service_identity', identify)
    calls = []

    def serve(request):
        calls.append(request)
        assert request.headers['Host'] == f'{expected.backup_ip}:7070'
        assert request.headers['Authorization'] == 'Basic Zml4dHVyZTpzZWNyZXQ='
        return httpx.Response(307, headers={**identity_headers(native), 'Location': '/unexpected'})

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5) as client:
        target = bound(client, binding)
        async with target.stream('GET', f'http://{expected.primary_ip}:7070/content',
                                 auth=('fixture', 'secret'), follow_redirects=True) as response:
            assert response.status_code == 307
    assert len(calls) == 1 and probes == [expected.primary_ip, expected.backup_ip]


async def test_native_target_guard_precedes_handler_and_rechecks_process():
    app = FastAPI()
    current = ServiceIdentity(hw_id='1', node_uuid='node-1', runtime_mode='sitl', process_boot_id='boot-1')
    calls = []
    install_identity_guard(app, lambda: current)
    @app.post('/write')
    def write():
        calls.append(True)
        return {'receipt': 'one'}
    @app.get('/changing')
    def changing():
        nonlocal current
        current = current.model_copy(update={'process_boot_id': 'boot-2'})
        return {'receipt': 'old process answer'}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://native') as client:
        wrong = current.model_copy(update={'node_uuid': 'foreign'})
        assert (await client.post('/write', headers=identity_headers(wrong, target=True))).status_code == 409
        assert not calls
        response = await client.post('/write', headers=identity_headers(current, target=True))
        assert response.status_code == 200 and calls == [True]
        assert response.headers['X-MDS-Node-UUID'] == current.node_uuid
        stale = await client.get('/changing', headers=identity_headers(current, target=True))
        assert stale.status_code == 200 and 'X-MDS-Node-Process' not in stale.headers


async def test_cancellation_after_submission_does_not_try_another_path(binding):
    expected, _, _, probes = binding
    entered = asyncio.Event()
    calls = []
    async def serve(request):
        calls.append(request)
        entered.set()
        await asyncio.Event().wait()
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5) as client:
        task = asyncio.create_task(bound(client, binding).post(f'http://{expected.primary_ip}:7070/write'))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(calls) == 1 and probes == [expected.primary_ip]


async def test_cancellation_during_identity_probe_never_submits(binding, monkeypatch):
    expected, _, _, probes = binding
    started = asyncio.Event()

    async def identify(address, *args, **kwargs):
        probes.append(address)
        started.set()
        await asyncio.Event().wait()

    def forbidden(_):
        pytest.fail('cancelled approval probe must not submit')

    monkeypatch.setattr(node_http, 'probe_service_identity', identify)
    async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden), timeout=.5) as client:
        target = bound(client, binding)
        task = asyncio.create_task(target.post(f'http://{expected.primary_ip}:7070/write'))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert probes == [expected.primary_ip]


@pytest.mark.parametrize('oversized', [False, True])
async def test_real_identity_probe_does_not_inherit_owner_credentials(binding, monkeypatch, oversized):
    import src.endpoint_probe as probe_module
    expected, _, native, _ = binding
    real_client = httpx.AsyncClient
    probes = []
    def serve_probe(request):
        probes.append(request)
        assert 'authorization' not in request.headers and 'cookie' not in request.headers
        assert 'X-Job-Token' not in request.headers and not request.url.query
        data = native.model_dump_json().encode()
        return httpx.Response(200, stream=httpx.ByteStream((b' ' * 2049 + data) if oversized else data))
    owner_calls = []
    def serve_owner(request):
        owner_calls.append(request)
        assert request.headers['authorization'] == 'Bearer synthetic'
        assert 'session=synthetic' in request.headers['cookie']
        return httpx.Response(200, json={'receipt': 'one'}, headers=identity_headers(native))
    async with real_client(transport=httpx.MockTransport(serve_owner), timeout=.5,
                            headers={'Authorization': 'Bearer synthetic'}, cookies={'session': 'synthetic'}) as client:
        monkeypatch.setattr(probe_module.httpx, 'AsyncClient', lambda **kwargs:
                            real_client(transport=httpx.MockTransport(serve_probe), **kwargs))
        monkeypatch.setattr(node_http, 'probe_service_identity', probe_module.probe_service_identity)
        operation = bound(client, binding).post(f'http://{expected.primary_ip}:7070/write')
        if oversized:
            with pytest.raises(httpx.ConnectError):
                await operation
            assert not owner_calls
        else:
            assert (await operation).json()['receipt'] == 'one'
            assert len(owner_calls) == 1
    assert probes


@pytest.mark.parametrize('reply_lost', [False, True])
async def test_real_fleet_dispatch_uses_frozen_recipient_and_one_receipt(binding, monkeypatch, reply_lost):
    import json
    from fleet_rpc import FleetRPCService
    from tests.test_fleet_rpc import _params
    expected, source, native, probes = binding
    monkeypatch.setattr(node_http, '_source', source)
    monkeypatch.setattr(node_http, '_port', 7070)
    async def probe(address, port, **kwargs):
        probes.append(address)
        return native if address == expected.backup_ip else None
    monkeypatch.setattr(node_http, 'probe_service_identity', probe)
    submissions = []
    def serve(request):
        submissions.append((request, json.loads(request.content)))
        if reply_lost:
            raise httpx.ReadTimeout('accepted, reply lost', request=request)
        return httpx.Response(200, headers=identity_headers(native), json={
            'status': 'accepted', 'hw_id': expected.hw_id, 'command_id': 'fixed-id'})
    async with httpx.AsyncClient(transport=httpx.MockTransport(serve), timeout=.5) as client:
        result = await FleetRPCService(_params(), client=client).dispatch(
            [{'hw_id': expected.hw_id, 'ip': expected.primary_ip}],
            {'mission_type': 10, 'command_id': 'fixed-id'},
            launch_preparation_tokens={expected.hw_id: 'p' * 43},
            callback_capabilities={expected.hw_id: 'c' * 43})
    assert len(submissions) == 1 and submissions[0][0].url.host == expected.backup_ip, result
    assert submissions[0][1]['target_hw_id'] == expected.hw_id
    assert submissions[0][1]['command_id'] == 'fixed-id'
    assert result['results'][expected.hw_id]['delivery_state'] == ('delivery_unknown' if reply_lost else 'accepted')
