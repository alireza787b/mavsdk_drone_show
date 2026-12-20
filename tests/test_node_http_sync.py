"""The sync bridge reuses the reviewed adapter without changing job-owner errors."""
import httpx
import pytest
import requests

import node_http
from node_http_sync import request_node
from src.endpoint_paths import identity_headers
from src.enrollment_endpoints import ServiceIdentity
from tests.test_endpoint_paths import policy


@pytest.fixture
def bridge(monkeypatch):
    expected = policy()
    class Source:
        value = expected
        def get(self, hw, ip):
            return self.value if (hw, ip) == (expected.hw_id, expected.primary_ip) else None
    source = Source()
    monkeypatch.setattr(node_http, '_source', source)
    monkeypatch.setattr(node_http, '_port', 7070)
    native = ServiceIdentity(hw_id='1', node_uuid='node-1', runtime_mode='sitl',
                             process_boot_id='serving-1', target_guard=True)
    async def probe(address, port, **kwargs):
        return native if address == expected.backup_ip else None
    monkeypatch.setattr(node_http, 'probe_service_identity', probe)
    return expected, source, native


def test_sync_administrative_owner_preserves_denial_status_and_single_submission(bridge, monkeypatch):
    expected, _, native = bridge
    calls = []
    def serve(request):
        calls.append(request)
        return httpx.Response(409, json={'detail': 'review changed'}, headers=identity_headers(native))
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real(transport=httpx.MockTransport(serve), **kwargs))
    response = request_node('post', f'http://{expected.primary_ip}:7070/settings', hw_id='1',
                            primary_ip=expected.primary_ip, expected_revision=expected.revision,
                            json={'request_id': 'same-receipt'}, timeout=.5)
    assert response.status_code == 409 and response.json() == {'detail': 'review changed'}
    with pytest.raises(requests.HTTPError) as error:
        response.raise_for_status()
    assert error.value.response is response
    assert len(calls) == 1 and calls[0].url.host == expected.backup_ip


def test_sync_lost_reply_keeps_requests_error_and_does_not_repeat(bridge, monkeypatch):
    expected, _, _ = bridge
    calls = []
    def serve(request):
        calls.append(request)
        raise httpx.ReadTimeout('reply unavailable', request=request)
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: real(transport=httpx.MockTransport(serve), **kwargs))
    with pytest.raises(requests.ReadTimeout):
        request_node('post', f'http://{expected.primary_ip}:7070/settings', hw_id='1',
                     primary_ip=expected.primary_ip, json={'request_id': 'one'}, timeout=.5)
    assert len(calls) == 1


def test_sync_changed_review_never_reaches_the_transport(bridge, monkeypatch):
    expected, source, _ = bridge
    source.value = None
    monkeypatch.setattr(requests, 'request', lambda *args, **kwargs: pytest.fail('must not fall through'))
    with pytest.raises(requests.ConnectionError, match='changed before'):
        request_node('post', f'http://{expected.primary_ip}:7070/settings', hw_id='1',
                     primary_ip=expected.primary_ip, expected_revision=expected.revision, timeout=.5)


def test_sync_default_remains_existing_primary_client(bridge, monkeypatch):
    expected, source, _ = bridge
    source.value = None
    response = object()
    calls = []
    def raw(*args, **kwargs):
        calls.append((args, kwargs))
        return response
    monkeypatch.setattr(requests, 'request', raw)
    assert request_node('get', f'http://{expected.primary_ip}:7070/state', hw_id='1',
                        primary_ip=expected.primary_ip, timeout=.5) is response
    assert len(calls) == 1
