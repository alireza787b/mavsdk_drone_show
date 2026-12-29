"""Committed station data reaches accepted offline receivers without aircraft calls."""
import asyncio
import threading

from tests.test_receiver_configuration import prepared  # noqa: F401
from tests.test_receiver_configuration_api import api  # noqa: F401


async def wait_for(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(.01)


async def test_startup_publishes_offline_receiver_then_saved_change(api):
    from receiver_publication_worker import ReceiverPublicationWorker
    worker = ReceiverPublicationWorker(api.deps, authenticated=True)
    assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 0
    await worker.start()
    try:
        await wait_for(lambda: worker.status()['completed'] == 1)
        assert worker.status()['receivers'] == {'1':'available'}
        assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 1
        api.station.write_origin({'lat':35.0,'lon':-120.0,'alt':25.0,'version':2})
        worker.notify()
        await wait_for(lambda: worker.status()['completed'] == 2)
        assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 2
        worker.notify()
        await wait_for(lambda: worker.status()['completed'] == 3)
        assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 2
    finally:
        await worker.close()


async def test_notifications_during_copy_coalesce_without_losing_latest_state(api, monkeypatch):
    from receiver_publication_worker import ReceiverPublicationWorker
    import receiver_publication_worker as owner
    started, release = threading.Event(), threading.Event()
    original = owner.reconcile_receivers
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(3)
        return original(*args, **kwargs)
    monkeypatch.setattr(owner, 'reconcile_receivers', slow)
    worker = ReceiverPublicationWorker(api.deps, authenticated=True)
    await worker.start()
    try:
        await wait_for(started.is_set)
        api.station.write_origin({'lat':35.0,'lon':-120.0,'alt':26.0,'version':2})
        for _ in range(20):
            worker.notify()
        release.set()
        await wait_for(lambda: worker.status()['completed'] == 2)
        await asyncio.sleep(.05)
        assert worker.status()['completed'] == 2
        assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 1
    finally:
        release.set()
        await worker.close()


async def test_shutdown_drains_owned_storage_before_return(api, monkeypatch):
    from receiver_publication_worker import ReceiverPublicationWorker
    import receiver_publication_worker as owner
    started, release, completed = threading.Event(), threading.Event(), threading.Event()
    original = owner.reconcile_receivers
    def slow(*args, **kwargs):
        started.set()
        assert release.wait(3)
        result = original(*args, **kwargs)
        completed.set()
        return result
    monkeypatch.setattr(owner, 'reconcile_receivers', slow)
    worker = ReceiverPublicationWorker(api.deps, authenticated=True)
    await worker.start()
    await wait_for(started.is_set)
    closing = asyncio.create_task(worker.close())
    await asyncio.sleep(.03)
    assert not closing.done()
    release.set()
    await closing
    assert completed.is_set()
    assert worker.status()['state'] == 'stopped'
    worker.notify()
    await asyncio.sleep(.03)
    assert worker.status()['completed'] == 1


async def test_two_receivers_share_generation_and_one_conflict_does_not_block_peer(api):
    from receiver_publication_worker import ReceiverPublicationWorker
    from schemas import FleetCandidateAcceptRequest, FleetCandidateAnnounceRequest
    candidate = api.registry.announce_candidate(FleetCandidateAnnounceRequest(
        node_uuid='node-two', hw_id='2', runtime_mode='sitl', primary_control_ip='192.0.2.12'),
        machine_token_id=api.other['id'], load_config=api.deps.load_config)
    api.registry.accept_candidate(candidate.candidate_id,
        FleetCandidateAcceptRequest(pos_id=2, ip='192.0.2.12', mavlink_port=14551),
        load_config=api.deps.load_config, save_config=lambda values: api.station.write('fleet', values),
        validate_and_process_config=lambda values, *args, **kwargs: {'updated_config':values})
    worker = ReceiverPublicationWorker(api.deps, authenticated=True)
    await worker.start()
    try:
        await wait_for(lambda: worker.status()['completed'] == 1)
        assert worker.status()['receivers'] == {'1':'available', '2':'available'}
        generations = api.service.catalog._db.execute('SELECT generation FROM configuration_delivery_intents').fetchall()
        assert [row[0] for row in generations] == [1,1]
        # Revocation cannot create another grant, or prevent the other receiver's update.
        from src.security.auth import build_auth_service
        build_auth_service().store.revoke_token(api.drone['id'])
        api.station.write_origin({'lat':35.0,'lon':-120.0,'alt':27.0,'version':2})
        worker.notify()
        await wait_for(lambda: worker.status()['completed'] == 2)
        assert worker.status()['receivers'] == {'1':'review_required', '2':'available'}
        assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 3
    finally:
        await worker.close()


async def test_real_project_save_prepares_assignment_before_aircraft_reconnect(api):
    from api_routes.projects import create_project_router
    from receiver_publication_worker import ReceiverPublicationWorker
    from tests.test_receiver_configuration_api import headers
    api.client.app.include_router(create_project_router(api.deps))
    worker = ReceiverPublicationWorker(api.deps, authenticated=True)
    api.deps.configuration_publication = worker
    await worker.start()
    try:
        await wait_for(lambda: worker.status()['completed'] == 1)
        project = api.service.catalog.list_projects()[0]['project_id']
        route = f'/api/v1/system/projects/{project}/configuration'
        loaded = api.client.get(route, headers=headers(api.admin))
        assert loaded.status_code == 200, loaded.text
        data = loaded.json()['configuration']['payload']
        data['data']['fleet'][0]['callsign'] = 'Saved through normal editor'
        request = {**data['data'], 'schema_version':data['schema_version']}
        saved = api.client.put(route, headers={**headers(api.admin), 'If-Match':loaded.headers['etag']}, json=request)
        assert saved.status_code == 200, saved.text
        await wait_for(lambda: worker.status()['completed'] == 2)
        assignment = api.service.catalog._db.execute('SELECT resource_revision FROM configuration_assignments ORDER BY generation DESC LIMIT 1').fetchone()
        assert assignment[0] == saved.json()['configuration']['revision']
        assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 2
    finally:
        await worker.close()


async def test_completed_background_processing_wakes_offline_publication(api, monkeypatch):
    from receiver_publication_worker import ReceiverPublicationWorker
    from functions import swarm_trajectory_service as processing
    worker = ReceiverPublicationWorker(api.deps, authenticated=True)
    await worker.start()
    try:
        await wait_for(lambda: worker.status()['completed'] == 1)
        # Substitute only CPU generation; the authoritative commit and publication are real.
        def process(**kwargs):
            api.station.write_origin({'lat':35.0,'lon':-120.0,'alt':28.0,'version':2})
            return {'message':'fixture generation complete'}
        monkeypatch.setattr(processing, 'process_trajectories_payload', process)
        processing.create_processing_job_payload(station_service=api.service, on_complete=worker.notify)
        await wait_for(lambda: worker.status()['completed'] == 2)
        assert api.service.catalog._db.execute('SELECT COUNT(*) FROM configuration_delivery_intents').fetchone()[0] == 2
    finally:
        await worker.close()


async def test_station_edit_invalidates_snapshot_synchronously_and_stale_copy_cannot_restore_it(api, monkeypatch):
    import receiver_publication_worker as owner
    worker = owner.ReceiverPublicationWorker(api.deps, authenticated=True)
    await worker.start()
    started, release = threading.Event(), threading.Event()
    original = owner.reconcile_receivers
    calls = 0

    def blocked(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            result = original(*args, **kwargs)
            started.set()
            assert release.wait(3)
            return result
        assert release.wait(3)
        return original(*args, **kwargs)

    try:
        await wait_for(lambda: worker.status()['completed'] == 1)
        assert worker.snapshot()['current'] is True
        assert worker.snapshot()['assignments']['1']['projection']['digest']
        monkeypatch.setattr(owner, 'reconcile_receivers', blocked)
        worker.notify()
        assert worker.snapshot()['current'] is False
        await wait_for(started.is_set)
        api.station.write_origin({'lat': 0.0, 'lon': 0.0, 'alt': 30.0, 'version': 2})
        worker.notify()
        assert worker.snapshot()['assignments'] == {}
        release.set()
        await wait_for(lambda: worker.status()['completed'] >= 3)
        assert worker.snapshot()['current'] is True
        assert worker.snapshot()['assignments']['1']['projection']['payload']['origin']['alt'] == 30
    finally:
        release.set()
        await worker.close()
