"""Bounded object transfer precedes durable native selection; no executor activity."""
import asyncio
import hashlib
import json
import threading
import time
from uuid import uuid4

import httpx
import pytest

from src.project_data.companion_pull import CompanionConfigurationPull
from tests.test_companion_configuration_pull import setup, endpoint, projection
from src.project_data.node_cache import build_projection
from tests.test_receiver_configuration import prepared
from tests.test_receiver_configuration_api import api, headers, publish, review

pytestmark = pytest.mark.asyncio


class Bytes(httpx.AsyncByteStream):
    def __init__(self, data):
        self.data = data
    async def __aiter__(self):
        for offset in range(0, len(self.data), 16384):
            yield self.data[offset:offset + 16384]


def manifest(data):
    return {'version': 1, 'assets': {'standard_show': {
        'sha256': hashlib.sha256(data).hexdigest(), 'size_bytes': len(data),
        'source_revision': 'a' * 64, 'source_generation': 1, 'selector': 8}}}


def candidate(data, revision=1, **overrides):
    old = projection(1)
    return build_projection(**{**{key: getattr(old, key) for key in (
        'deployment_id', 'project_id', 'device_uuid', 'incarnation', 'hw_id', 'runtime_mode',
        'payload', 'schema_version')}, 'revision': revision, 'mission_assets': manifest(data), **overrides})


async def connect(setup, *, data=b't,px,py,pz\n0,0,0,0\n1,0,0,-1\n'):
    paths, identity, _ = setup
    owner = CompanionConfigurationPull(paths, identity=identity, process_boot_id=str(uuid4()))
    await owner._client.aclose()
    state = {'data': data, 'projection': candidate(data), 'intent': str(uuid4()), 'seen': [],
             'status': 200, 'object_status': 200, 'encoding': 'identity'}
    async def handler(request):
        state['seen'].append(request)
        if request.url.path.endswith('/object'):
            state['object_entered'] = True
            if state.get('blocked'):
                state['entered'].set()
                await state['release'].wait()
            assert request.url.params['intent_id'] == state['intent']
            assert request.url.params['sha256'] == state['projection'].mission_assets.assets['standard_show'].sha256
            headers = {'Content-Encoding': state['encoding']}
            headers.update(state.get('object_headers', {}))
            return httpx.Response(state['object_status'], stream=Bytes(state['data']), headers=headers)
        body = json.dumps({'intent_id': state['intent'], 'projection': state['projection'].model_dump(),
                           'operational_adoption': False}).encode()
        return httpx.Response(state['status'], stream=Bytes(body),
                              headers={'ETag': f'"configuration:{state["intent"]}"'})
    owner._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return owner, state


async def test_complete_large_object_is_selected_once_and_reused_on_conditional_fetch(setup):
    data = b't,px,py,pz\n' + b'0,0,0,0\n' * 140000
    owner, state = await connect(setup, data=data)
    async with owner:
        assert (await owner.refresh())['state'] == 'selected'
        selected = owner.selected_context()
        with selected.open_mission_asset(owner._cache.assets, 'standard_show') as stream:
            assert stream.read() == data
        assert owner.status()['consumers'] == {}
        state['status'] = 304
        assert (await owner.refresh())['state'] == 'unchanged'
        assert len([r for r in state['seen'] if r.url.path.endswith('/object')]) == 1
    paths, identity, _ = setup
    async with await CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=str(uuid4())) as reopened:
        assert reopened.selected_context().digest == selected.digest


@pytest.mark.parametrize('fault', ['short', 'long', 'digest', 'compressed', 'redirect', 'denied', 'revoked'])
async def test_incomplete_or_wrong_objects_do_not_bind_first_configuration(setup, fault):
    owner, state = await connect(setup)
    if fault == 'short': state['data'] = state['data'][:-1]
    elif fault == 'long': state['data'] += b'!'
    elif fault == 'digest': state['data'] = b'!' + state['data'][1:]
    elif fault == 'compressed': state['encoding'] = 'gzip'
    else: state['object_status'] = {'redirect': 302, 'denied': 403, 'revoked': 409}[fault]
    async with owner:
        result = await owner.refresh()
        assert result['state'] in {'invalid_response', 'access_denied', 'review_required'}
        assert owner.selected_context() is None
        assert not (setup[0].mode_root / 'node/config-cache.sqlite3').exists()
        assert not list((setup[0].mode_root / 'node').glob('.mission-*'))


async def test_cancelled_download_leaves_previous_selection_and_no_pending_work(setup):
    owner, state = await connect(setup)
    async with owner:
        await owner.refresh()
        before = owner.selected_context()
        state.update(data=b'new CSV', projection=candidate(b'new CSV', 2), intent=str(uuid4()),
                     blocked=True, entered=asyncio.Event(), release=asyncio.Event())
        task = asyncio.create_task(owner.refresh())
        await asyncio.wait_for(state['entered'].wait(), 2)
        assert owner.status()['selected']['digest'] == before.digest
        task.cancel()
        with pytest.raises(asyncio.CancelledError): await task
        assert owner.selected_context().digest == before.digest
        assert not list((setup[0].mode_root / 'node').glob('.mission-*'))


async def test_conditional_reply_never_certifies_missing_selected_object(setup):
    owner, state = await connect(setup)
    async with owner:
        await owner.refresh()
        checksum = state['projection'].mission_assets.assets['standard_show'].sha256
        path = owner._cache.assets.root / 'objects' / checksum[:2] / checksum
        path.unlink()
        state['status'] = 304
        with pytest.raises((OSError, ValueError)):
            await owner.refresh()
        assert owner.status()['state'] == 'storage_error'


async def test_wrong_receiver_is_rejected_before_fetching_any_object(setup):
    owner, state = await connect(setup)
    state['projection'] = candidate(state['data'], device_uuid='wrong-node')
    async with owner:
        assert (await owner.refresh())['state'] == 'review_required'
        assert 'object_entered' not in state


@pytest.mark.parametrize('fault', ['short', 'digest', 'revoked'])
async def test_failed_next_bundle_retains_prior_complete_selection(setup, fault):
    owner, state = await connect(setup)
    async with owner:
        await owner.refresh()
        before = owner.selected_context()
        state.update(data=b'next CSV', projection=candidate(b'next CSV', 2), intent=str(uuid4()))
        if fault == 'short': state['data'] = b'next'
        elif fault == 'digest': state['data'] = b'!' + state['data'][1:]
        else: state['object_status'] = 409
        assert (await owner.refresh())['state'] in {'invalid_response', 'review_required'}
        assert owner.selected_context().digest == before.digest
        assert owner._cache.status()['highest_staged_revision'] == 1


async def test_bulk_verification_is_off_loop_and_cancel_cannot_select_after_it(setup, monkeypatch):
    from src.project_data.mission_assets import MissionAssets
    owner, state = await connect(setup)
    async with owner:
        await owner.refresh()
        before = owner.selected_context()
        state.update(data=b'next CSV', projection=candidate(b'next CSV', 2), intent=str(uuid4()))
        entered, release = threading.Event(), threading.Event()
        actual = MissionAssets.verify_objects
        threads = []
        def delayed(self, store):
            threads.append(threading.current_thread().name)
            entered.set()
            assert release.wait(4)
            actual(self, store)
        monkeypatch.setattr(MissionAssets, 'verify_objects', delayed)
        task = asyncio.create_task(owner.refresh())
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            start = time.monotonic()
            assert owner.status()['selected']['digest'] == before.digest
            assert time.monotonic() - start < .25
            task.cancel()
            await asyncio.sleep(.01)
            task.cancel()  # Repeated cancellation must still drain the worker.
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert owner.selected_context().digest == before.digest
            assert owner._cache.status()['highest_staged_revision'] == 1
            assert threads and all(name != 'MainThread' for name in threads)
        finally:
            release.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


async def test_native_download_through_actual_station_auth_assignment_and_object_api(api, tmp_path, monkeypatch):
    from src.project_data.paths import ProjectPaths
    from tests.test_receiver_mission_assignment import install
    baseline = review(api)
    install(api.service, baseline['project_id'], api.target, tmp_path, 'actual-station')
    published = publish(api)
    assert published.status_code == 200, published.text
    identity = {'node_uuid': api.target.node_uuid, 'hw_id': 1, 'runtime_mode': 'sitl'}
    identity_file, token_file = tmp_path / 'identity.json', tmp_path / 'native-token'
    identity_file.write_text(json.dumps(identity))
    token_file.write_text(api.drone['token'])
    token_file.chmod(0o600)
    for key, value in {'MDS_NODE_IDENTITY_FILE': str(identity_file), 'MDS_HW_ID': '1', 'MDS_MODE': 'sitl',
        'MDS_LOCAL_ENV_FILE': str(tmp_path / 'no.env'), 'MDS_GCS_API_BASE_URL': 'http://station.test',
        'MDS_GCS_API_TOKEN_FILE': str(token_file)}.items():
        monkeypatch.setenv(key, value)
    paths = ProjectPaths.resolve(code_root=tmp_path / 'code', mode='sitl',
                                 environ={'MDS_DATA_ROOT': str(tmp_path / 'companion')})
    async with CompanionConfigurationPull(paths, identity=identity, process_boot_id=str(uuid4())) as owner:
        await owner._client.aclose()
        owner._client = httpx.AsyncClient(transport=httpx.ASGITransport(app=api.client.app))
        assert (await owner.refresh())['state'] == 'selected'
        context = owner.selected_context()
        assert context.digest == published.json()['projection']['digest']
        for role in ('standard_show', 'custom_show'):
            with context.open_mission_asset(owner._cache.assets, role) as stream:
                assert len(stream.read()) == context.mission_asset(role)['size_bytes']
        assert (await owner.refresh())['state'] == 'unchanged'


async def test_conditional_verification_rechecks_selection_after_hashing(setup, monkeypatch):
    owner, state = await connect(setup)
    async with owner:
        await owner.refresh()
        state['status'] = 304
        verify = owner._verify_selected
        def verify_then_advance():
            checked = verify()
            newer = candidate(state['data'], 2)
            owner._cache.stage(newer)
            owner._cache.select(2, newer.digest, expected_selected_revision=1)
            return checked
        monkeypatch.setattr(owner, '_verify_selected', verify_then_advance)
        assert (await owner.refresh())['state'] == 'invalid_response'
        assert owner.selected_context().revision == 2
