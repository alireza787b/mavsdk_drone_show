"""Complete mission input objects share the existing immutable node ledger."""
from copy import deepcopy
import hashlib

import pytest

from src.project_data.contracts import canonical_bytes
from src.project_data.node_cache import build_projection, FleetPlanProjection, NodeConfigCache
from tests.test_project_node_cache import _plan, SCOPE, paths, open_cache, _select
from tests.test_companion_configuration_pull import setup, endpoint


CSV = b't,px,py,pz\n0,0,0,0\n1,0,0,-1\n'


def manifest(role='standard_show', selector=1):
    return {'version': 1, 'assets': {role: {'sha256': hashlib.sha256(CSV).hexdigest(),
        'size_bytes': len(CSV), 'source_revision': 'a' * (32 if role == 'swarm_trajectory' else 64), 'source_generation': 1,
        'selector': selector}}}


def projected(assets, revision=1, schema_version=1):
    return build_projection(**SCOPE, revision=revision, payload=_plan(),
                            schema_version=schema_version, mission_assets=assets)


@pytest.mark.parametrize('schema', [1, 2])
def test_legacy_bytes_unchanged_and_empty_manifest_is_explicit(schema):
    legacy = build_projection(**SCOPE, revision=1, payload=_plan(), schema_version=schema)
    assert 'mission_assets' not in legacy.model_dump()
    assert legacy.digest == hashlib.sha256(canonical_bytes({'schema_version': schema, 'data': legacy.payload})).hexdigest()
    assert FleetPlanProjection.model_validate_json(legacy.model_dump_json()) == legacy
    explicit = projected({'version': 1, 'assets': {}}, schema_version=schema)
    assert explicit.digest != legacy.digest
    assert explicit.model_dump()['mission_assets'] == {'version': 1, 'assets': {}}
    with pytest.raises(ValueError):
        FleetPlanProjection.model_validate({**legacy.model_dump(), 'mission_assets': None})


@pytest.mark.parametrize('change', [
    {'selector': 2}, {'selector': True}, {'size_bytes': 0}, {'size_bytes': 1.0},
    {'source_revision': '../unsafe'}, {'sha256': 'A' * 64}, {'filename': '/etc/passwd'},
])
def test_descriptor_rejects_bad_scope_and_unsupported_fields(change):
    value = manifest()
    value['assets']['standard_show'].update(change)
    with pytest.raises(ValueError):
        projected(value)


def test_role_selectors_and_size_limits_follow_existing_owners():
    assert projected(manifest('swarm_trajectory', 1))
    assert projected(manifest('custom_show', None))
    assert projected(manifest('hover', None))
    for role, selector in [('custom_show', 1), ('hover', 1), ('swarm_trajectory', 2), ('unknown', None)]:
        with pytest.raises(ValueError):
            projected(manifest(role, selector))
    value = manifest('custom_show', None)
    value['assets']['custom_show']['size_bytes'] = 16 * 1024 * 1024 + 1
    with pytest.raises(ValueError):
        projected(value)
    value = manifest()
    value['assets']['hover'] = {**value['assets']['standard_show'], 'selector': None, 'size_bytes': 99}
    with pytest.raises(ValueError):
        projected(value)


def test_manifest_changes_are_included_in_content_digest():
    first = projected(manifest())
    value = manifest()
    value['assets']['standard_show']['source_generation'] += 1
    second = projected(value, revision=2)
    assert first.digest != second.digest
    tampered = first.model_dump()
    tampered['mission_assets'] = value
    with pytest.raises(ValueError):
        FleetPlanProjection.model_validate(tampered)


def test_v2_show_start_map_is_typed_and_legacy_manifest_bytes_remain_exact():
    original = manifest()
    assert projected(original).model_dump()['mission_assets'] == original
    updated = {**original, 'version': 2, 'show_starts': {'1': {'x': 12.0, 'y': -4.0}, '9': {'x': 99.0, 'y': 99.0}}}
    value = projected(updated)
    from src.project_data.native_context import SelectedNativeContext
    from src.drone_config.config_loader import ConfigLoader
    context = SelectedNativeContext.from_projection(value, process_boot_id='consumer', hw_id=1, mode='sitl')
    assert ConfigLoader.load_all_configs(native_context=context) == {1: {'x': 12.0, 'y': -4.0}}
    detached = ConfigLoader.load_all_configs(native_context=context)
    detached[1]['x'] = 999
    assert ConfigLoader.load_all_configs(native_context=context)[1]['x'] == 12.0
    for starts in [{'01': {'x': 0., 'y': 0.}}, {'1': {'x': float('nan'), 'y': 0.}},
                   {'1': {'x': 0., 'y': 0., 'unknown': 1}}, {}]:
        with pytest.raises(ValueError):
            projected({**updated, 'show_starts': starts})
    with pytest.raises(ValueError):
        projected({**original, 'show_starts': None})
    with pytest.raises(ValueError):
        projected({**updated, 'assets': {}})


@pytest.mark.parametrize('role,source', [('standard_show', 'latest'), ('standard_show', 'a' * 32),
    ('custom_show', 'package'), ('hover', 'A' * 64), ('swarm_trajectory', 'a' * 64)])
def test_source_revisions_match_existing_role_owner(role, source):
    value = manifest(role, None if role in {'hover', 'custom_show'} else 1)
    value['assets'][role]['source_revision'] = source
    with pytest.raises(ValueError):
        projected(value)


def test_missing_asset_cannot_stage_or_select_and_prior_selection_survives(open_cache):
    cache = open_cache()
    legacy = build_projection(**SCOPE, revision=1, payload=_plan())
    _select(cache, legacy)
    candidate = projected(manifest(), revision=2)
    with pytest.raises((ValueError, FileNotFoundError)):
        cache.stage(candidate)
    assert cache.load_selected() == legacy
    cache.assets.put(CSV)
    receipt = cache.stage(candidate)
    assert cache.stage(candidate) == receipt
    assert cache.select(candidate.revision, candidate.digest, expected_selected_revision=1)['phase'] == 'selected'
    assert cache.load_selected() == candidate


def test_native_owner_guard_is_rechecked_after_bulk_verification(open_cache, monkeypatch):
    from src.project_data.mission_assets import MissionAssets
    cache = open_cache()
    legacy = build_projection(**SCOPE, revision=1, payload=_plan())
    _select(cache, legacy)
    candidate = projected(manifest(), revision=2)
    cache.assets.put(CSV)
    allowed = True
    actual = MissionAssets.verify_objects
    def invalidate(self, store):
        nonlocal allowed
        actual(self, store)
        allowed = False
    def guard():
        if not allowed:
            raise RuntimeError('native owner changed')
    monkeypatch.setattr(MissionAssets, 'verify_objects', invalidate)
    with pytest.raises(RuntimeError, match='owner changed'):
        cache.stage(candidate, require_current=guard)
    assert cache.status()['highest_staged_revision'] == 1
    cache.stage(candidate)
    allowed = True
    with pytest.raises(RuntimeError, match='owner changed'):
        cache.select(2, candidate.digest, expected_selected_revision=1, require_current=guard)
    assert cache.load_selected() == legacy


def test_corrupt_blob_is_rejected_on_retry_selection_and_reopen(open_cache, paths):
    cache = open_cache()
    info = cache.assets.put(CSV)
    candidate = projected(manifest())
    _select(cache, candidate)
    path = cache.assets.root / 'objects' / info.sha256[:2] / info.sha256
    path.chmod(0o600)  # Deliberate external corruption of an immutable object.
    path.write_bytes(b'corrupted')
    with pytest.raises(ValueError):
        cache.stage(candidate)
    with pytest.raises(ValueError):
        cache.select(1, candidate.digest, expected_selected_revision=1)
    with pytest.raises(ValueError):
        NodeConfigCache.open_installed(paths, device_uuid=SCOPE['device_uuid'], hw_id=1,
                                      runtime_mode='sitl', boot_id='reopened')
    # A failed prospective reopen must not supersede the existing healthy owner.
    assert cache.status()['boot_id'] == 'boot-a'


def test_status_does_not_hash_large_objects_or_claim_their_consumption(open_cache, monkeypatch):
    cache = open_cache()
    cache.assets.put(CSV)
    candidate = projected(manifest())
    _select(cache, candidate)
    verify = cache.assets.verify
    open_asset = cache.assets.open
    def metadata_only(digest):
        assert digest != hashlib.sha256(CSV).hexdigest(), 'status hashed mission CSV'
        return verify(digest)
    monkeypatch.setattr(cache.assets, 'verify', metadata_only)
    def open_metadata_only(digest, **kwargs):
        assert digest != hashlib.sha256(CSV).hexdigest(), 'status opened mission CSV'
        return open_asset(digest, **kwargs)
    monkeypatch.setattr(cache.assets, 'open', open_metadata_only)
    assert cache.status()['selected']['digest'] == candidate.digest
    assert cache.status()['consumers'] == {}


def test_wrong_selection_digest_does_not_touch_mission_objects(open_cache, monkeypatch):
    cache = open_cache()
    cache.assets.put(CSV)
    candidate = projected(manifest())
    cache.stage(candidate)
    original = cache.assets.verify
    def checked(digest, **kwargs):
        assert digest != hashlib.sha256(CSV).hexdigest(), 'wrong-digest selection hashed mission object'
        return original(digest, **kwargs)
    monkeypatch.setattr(cache.assets, 'verify', checked)
    from src.project_data.contracts import RevisionConflict
    with pytest.raises(RevisionConflict):
        cache.select(1, 'f' * 64, expected_selected_revision=None)


def test_expected_size_rejects_corrupted_large_object_before_reading(tmp_path, monkeypatch):
    from src.project_data.assets import AssetStore
    store = AssetStore(tmp_path / 'objects')
    info = store.put(CSV)
    path = store.root / 'objects' / info.sha256[:2] / info.sha256
    path.chmod(0o600)
    with path.open('wb') as stream:
        stream.truncate(4 * 1024 * 1024)
    read_sizes = []
    original = store._open_object
    class Observed:
        def __init__(self, stream): self.stream = stream
        def __getattr__(self, name): return getattr(self.stream, name)
        def read(self, size):
            data = self.stream.read(size)
            read_sizes.append(len(data))
            return data
        def __enter__(self): return self
        def __exit__(self, *_): self.stream.close()
    monkeypatch.setattr(store, '_open_object', lambda shard, digest: Observed(original(shard, digest)))
    with pytest.raises(ValueError):
        store.verify(info.sha256, expected_size=len(CSV))
    assert read_sizes == []


def test_native_context_opens_verified_asset_and_returns_detached_descriptor(open_cache):
    from src.project_data.native_context import SelectedNativeContext
    cache = open_cache()
    cache.assets.put(CSV)
    candidate = projected(manifest())
    _select(cache, candidate)
    context = SelectedNativeContext.from_projection(candidate, process_boot_id='consumer', hw_id=1, mode='sitl')
    descriptor = context.mission_asset('standard_show')
    descriptor['size_bytes'] = 999
    assert context.mission_asset('standard_show')['size_bytes'] == len(CSV)
    with context.open_mission_asset(cache.assets, 'standard_show') as stream:
        assert stream.read() == CSV
    assert context.mission_asset('custom_show') is None
    with pytest.raises(LookupError):
        context.open_mission_asset(cache.assets, 'custom_show')
    assert cache.status()['consumers'] == {}


@pytest.mark.asyncio
async def test_manifest_metadata_alone_does_not_create_receiver_binding(tmp_path, monkeypatch):
    import json
    from uuid import uuid4
    from src.project_data.companion_pull import CompanionConfigurationPull
    from tests.test_companion_configuration_pull import projection
    from src.project_data.paths import ProjectPaths
    import httpx
    identity = {'node_uuid': 'node-a', 'hw_id': 1, 'runtime_mode': 'real'}
    local = tmp_path / 'identity.json'
    local.write_text(json.dumps(identity))
    monkeypatch.setenv('MDS_NODE_IDENTITY_FILE', str(local))
    monkeypatch.setenv('MDS_LOCAL_ENV_FILE', str(tmp_path / 'absent.env'))
    monkeypatch.setenv('MDS_GCS_API_BASE_URL', 'http://station.invalid')
    monkeypatch.setenv('MDS_MODE', 'real')
    monkeypatch.setenv('MDS_HW_ID', '1')
    old = projection()
    value = build_projection(**{key: getattr(old, key) for key in (
        'deployment_id', 'project_id', 'device_uuid', 'incarnation', 'hw_id', 'runtime_mode',
        'revision', 'payload', 'schema_version')}, mission_assets=manifest(selector=8))
    paths = ProjectPaths.resolve(code_root=tmp_path / 'code', mode='real', environ={'MDS_DATA_ROOT': str(tmp_path / 'data')})
    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield canonical_bytes({'intent_id': str(uuid4()), 'projection': value.model_dump(), 'operational_adoption': False})
    async with CompanionConfigurationPull(paths, identity=identity, process_boot_id=str(uuid4())) as pull:
        response = httpx.Response(200, stream=Body())
        received = await pull._receive(response)
        assert received.projection == value
        assert pull.selected_context() is None
        assert not (paths.mode_root / 'node/config-cache.sqlite3').exists()


@pytest.mark.asyncio
async def test_managed_reopen_hashes_off_loop_and_cancel_releases_owner(setup, monkeypatch):
    import asyncio
    import threading
    from uuid import uuid4
    from src.project_data.companion_pull import CompanionConfigurationPull
    from src.project_data.mission_assets import MissionAssets
    paths, identity, _ = setup
    scope = {**SCOPE, 'device_uuid': identity['node_uuid'], 'runtime_mode': 'real'}
    cache = NodeConfigCache(paths, **scope, boot_id='provisioning')
    candidate = build_projection(**scope, revision=1, payload=_plan(), mission_assets=manifest())
    cache.assets.put(CSV)
    _select(cache, candidate)
    cache.close()
    entered, release = threading.Event(), threading.Event()
    original = MissionAssets.verify_objects
    on_loop = []
    def slow(self, store):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        entered.set()
        release.wait(2)
        return original(self, store)
    monkeypatch.setattr(MissionAssets, 'verify_objects', slow)
    task = asyncio.create_task(CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=str(uuid4())))
    assert await asyncio.to_thread(entered.wait, 2)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert on_loop == [False]
    async with await CompanionConfigurationPull.create(paths, identity=identity, process_boot_id=str(uuid4())) as reopened:
        assert reopened.selected_context().digest == candidate.digest
