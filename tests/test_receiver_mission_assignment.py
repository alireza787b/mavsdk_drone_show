"""Show-only changes belong to the same immutable assignment journal as fleet data."""
from copy import deepcopy
from uuid import uuid4

import pytest

from src.project_data import show_installation as standard, custom_show_installation as custom
from src.project_data.contracts import RevisionConflict
from src.project_data.receiver_configuration import ReceiverConfigurationStore
from src.project_data.show_resources import save_show_package, read_show_package
from src.project_data.custom_show_resources import save_custom_show, read_custom_show
from src.project_data.station_mission_assets import snapshot_installed_shows
from tests.test_receiver_configuration import prepared
from tests.test_project_show_resources import staged_package, staged_custom_show, _skybrush_action, _station_action


def install(service, project, target, root, name):
    package = staged_package(root, name, slots=(7, 2))
    old = read_show_package(service, project)
    save_show_package(service, project, **package, expected_revision=old['revision'] if old else None,
        expected_workspace_generation=target.workspace_generation, actor='operator')
    legacy = root / 'legacy-standard'
    _skybrush_action(service, legacy, standard.review_installation(service, legacy))
    other = read_custom_show(service, project)
    save_custom_show(service, project, **staged_custom_show(root, name + '-custom'),
        expected_revision=other['revision'] if other else None,
        expected_workspace_generation=target.workspace_generation, actor='operator')
    custom_legacy = root / 'legacy-custom'
    _station_action(service, custom_legacy, custom.review_installation(service, custom_legacy))
    return legacy, custom_legacy


def prepare(fixture, basis, source):
    service, project, target = fixture
    return ReceiverConfigurationStore(service).prepare(target=target, project_id=project,
        resource_revision=1, expected_generation=basis, actor='operator', mission_source_digest=source)


def source(fixture):
    return snapshot_installed_shows(fixture[0], hw_id=1, pos_id=7).selection_digest


def test_manifest_is_immutable_and_old_review_cannot_silently_publish_new_sources(prepared, tmp_path):
    service, project, target = prepared
    install(service, project, target, tmp_path, 'first')
    first_source = source(prepared)
    first = prepare(prepared, None, first_source)
    assert first['projection']['mission_assets']['assets']['standard_show']['selector'] == 7
    assert prepare(prepared, None, first_source) == first
    store = ReceiverConfigurationStore(service)
    install(service, project, target, tmp_path, 'second')
    assert store.current(target) == first  # Installed pointers cannot rewrite a published intent.
    with pytest.raises(RevisionConflict):
        prepare(prepared, 1, first_source)
    second = prepare(prepared, 1, source(prepared))
    assert second['projection']['revision'] == 2
    assert second['projection']['digest'] != first['projection']['digest']
    assert store.current(target) == second
    history = store.deployments.history()
    assert [row['mission_source_digest'] for row in history] == [source(prepared), first_source]


def test_missing_review_source_cannot_drop_installed_assets(prepared, tmp_path):
    service, project, target = prepared
    install(service, project, target, tmp_path, 'first')
    with pytest.raises(RevisionConflict):
        prepare(prepared, None, None)
    assert ReceiverConfigurationStore(service).deployments.current_configuration() is None


def test_effective_position_selects_the_matching_installed_object(prepared, tmp_path):
    service, project, target = prepared
    install(service, project, target, tmp_path, 'first')
    planned = service.get_resource(project, 'fleet-plan')['payload']
    effective = deepcopy(planned)
    effective['data']['fleet'][0]['pos_id'] = 2
    effective['data']['fleet'][1]['pos_id'] = 7
    selected = source(prepared)
    first = prepare(prepared, None, selected)
    store = ReceiverConfigurationStore(service)
    next_intent = store.prepare(target=target, project_id=project, resource_revision=1,
        expected_generation=1, actor='operator', mission_source_digest=selected, effective_configuration=effective)
    assets = next_intent['projection']['mission_assets']['assets']
    assert next_intent['projection']['payload']['fleet'][0]['pos_id'] == 2
    assert assets['standard_show']['selector'] == 2
    assert assets['standard_show']['sha256'] != first['projection']['mission_assets']['assets']['standard_show']['sha256']
    assert assets['custom_show'] == first['projection']['mission_assets']['assets']['custom_show']
    assert store.current(target) == next_intent
    assert service.get_resource(project, 'fleet-plan')['payload'] == planned


def test_package_rollback_does_not_revive_an_old_peer_grant(prepared, tmp_path):
    service, project, target = prepared
    legacy, custom_legacy = install(service, project, target, tmp_path, 'first')
    first = prepare(prepared, None, source(prepared))
    store = ReceiverConfigurationStore(service)
    peer = target.model_copy(update={'hw_id': 2, 'candidate_id': 'sitl:peer',
        'node_uuid': str(uuid4()), 'endpoint': '192.0.2.12'})
    peer_first = store.prepare(target=peer, project_id=project, resource_revision=1,
        expected_generation=1, actor='operator', mission_source_digest=source(prepared))
    install(service, project, target, tmp_path, 'second')
    prepare(prepared, 1, source(prepared))
    assert store.current(peer) is None
    _skybrush_action(service, legacy, standard.review_installation(service, legacy), 'rollback')
    _station_action(service, custom_legacy, custom.review_installation(service, custom_legacy), 'rollback')
    third = prepare(prepared, 2, source(prepared))
    assert third['projection']['revision'] == 3
    assert third['projection']['mission_assets']['assets']['standard_show']['sha256'] == first['projection']['mission_assets']['assets']['standard_show']['sha256']
    assert store.current(peer) is None
    peer_third = store.prepare(target=peer, project_id=project, resource_revision=1,
        expected_generation=3, actor='operator', mission_source_digest=source(prepared))
    assert peer_third['intent_id'] != peer_first['intent_id']


def test_receiver_replacement_preserves_other_grants_only_for_same_source(prepared, tmp_path):
    service, project, target = prepared
    install(service, project, target, tmp_path, 'first')
    first = prepare(prepared, None, source(prepared))
    store = ReceiverConfigurationStore(service)
    peer = target.model_copy(update={'hw_id': 2, 'candidate_id': 'sitl:peer',
        'node_uuid': str(uuid4()), 'endpoint': '192.0.2.12'})
    store.prepare(target=peer, project_id=project, resource_revision=1,
        expected_generation=1, actor='operator', mission_source_digest=source(prepared))
    replacement = peer.model_copy(update={'candidate_id': 'sitl:replacement', 'node_uuid': str(uuid4())})
    store.prepare(target=replacement, project_id=project, resource_revision=1,
        expected_generation=1, actor='operator', mission_source_digest=source(prepared))
    assert store.current(target) == first
    with pytest.raises(RevisionConflict):
        store.current(peer)


def test_install_during_snapshot_cannot_advance_assignment(prepared, tmp_path, monkeypatch):
    from src.project_data import receiver_configuration as module
    service, project, target = prepared
    install(service, project, target, tmp_path, 'first')
    reviewed = source(prepared)
    actual = snapshot_installed_shows
    def switching(*args, **kwargs):
        pinned = actual(*args, **kwargs)
        install(service, project, target, tmp_path, 'changed')
        return pinned
    monkeypatch.setattr(module, 'snapshot_installed_shows', switching)
    with pytest.raises(RevisionConflict):
        prepare(prepared, None, reviewed)
    assert ReceiverConfigurationStore(service).deployments.current_configuration() is None
