import asyncio
from types import SimpleNamespace

import httpx
import pytest

from fleet_git_poll import poll_git_reports
from src.drone_api_routes import DRONE_GIT_STATUS_ROUTE
from src.endpoint_paths import identity_headers
from src.enrollment_endpoints import ServiceIdentity
from tests.test_fleet_telemetry_paths import BACKUP, PREFERRED, TARGET, policy


@pytest.mark.asyncio
async def test_reports_are_bounded_identity_checked_and_yield_as_they_arrive():
    release = asyncio.Event()
    first = asyncio.Event()
    active = peak = 0
    reports = {}

    async def serve(request):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        ident = request.url.host.split("-")[-1]
        try:
            if ident == "0":
                await release.wait()
            if ident == "2":
                raise httpx.ConnectError("no link")
            return httpx.Response(200, json={"hw_id": "other" if ident == "3" else ident, "status": "clean"})
        finally:
            active -= 1

    def publish(hw, started, report):
        reports[hw] = report
        first.set()

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        targets = [{"hw_id": str(i), "ip": f"node-{i}"} for i in range(100)]
        poll = asyncio.create_task(poll_git_reports(client, targets, port=80, timeout=2,
                                                    concurrency=4, publish=publish))
        try:
            await asyncio.wait_for(first.wait(), timeout=2)
            assert "0" not in reports
        finally:
            release.set()
            await poll

    assert 1 < peak <= 4
    assert len(reports) == 100
    assert reports["2"] == reports["3"] == {"status": "unknown"}
    assert reports["0"]["last_check"] > 0


@pytest.mark.asyncio
@pytest.mark.parametrize('consumer', ['background', 'sync-verification'])
@pytest.mark.parametrize('scenario', ['verified', 'foreign', 'retired'])
async def test_production_git_consumers_bind_and_verify_the_approved_aircraft(monkeypatch, consumer, scenario):
    import app_fastapi as app
    import node_http

    background = app.BackgroundServices()
    background.running = True
    background.git_poll_interval = 0
    background.drones = [TARGET]
    approved = policy()
    current = approved
    calls = []
    port = app.Params.drone_api_port
    source = SimpleNamespace(get=lambda hw, ip: current if (hw, ip) == ('1', PREFERRED) else None)
    monkeypatch.setattr(node_http, '_source', source)
    monkeypatch.setattr(node_http, '_port', port)
    monkeypatch.setattr(app, 'git_status_data_all_drones', {})

    async def serve(request):
        nonlocal current
        calls.append(request.url.host)
        assert request.method == 'GET' and request.url.path == DRONE_GIT_STATUS_ROUTE and request.url.port == port
        assert request.headers['x-mds-target-uuid'] == approved.node_uuid
        assert request.headers['x-mds-target-hw-id'] == '1' and request.headers['x-mds-target-mode'] == 'real'
        if request.url.host == PREFERRED:
            raise httpx.ConnectError('preferred unavailable')
        background.running = False
        if scenario == 'retired':
            current = policy('c', '192.0.2.3')
        uuid = approved.node_uuid if scenario != 'foreign' else 'other-board'
        identity = ServiceIdentity(hw_id='1', node_uuid=uuid, runtime_mode='real', process_boot_id='serving-1')
        report = {'hw_id': '1', 'status': 'clean', 'branch': 'main', 'commit': '123abcdef',
                  'commits_ahead': 0, 'commits_behind': 0, 'uncommitted_changes': []}
        return httpx.Response(200, json=report, headers=identity_headers(identity))

    client = httpx.AsyncClient
    monkeypatch.setattr(app.httpx, 'AsyncClient', lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(serve)))
    if consumer == 'background':
        await asyncio.wait_for(background._poll_git_status(), timeout=1)
    else:
        verified, remaining = await app._verify_sync_targets([TARGET], 'main', '123abcdef',
                                                              timeout_sec=.12, poll_interval_sec=.15)
        assert (verified, remaining) == ((['1'], []) if scenario == 'verified' else ([], ['1']))
    assert calls == [PREFERRED, BACKUP]
    report = app.git_status_data_all_drones.get('1', {})
    if scenario == 'verified':
        assert report['status'] == 'clean' and report['commit'] == '123abcdef' and report['last_check'] > 0
    else:
        assert 'commit' not in report
