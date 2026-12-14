"""Managed pull ownership and scheduler/API admission meet at one short lock."""
import asyncio
from dataclasses import replace
import json
import threading
from uuid import uuid4
from unittest.mock import Mock

import httpx
import pytest

from src.drone_api_server import DroneAPIServer
from src.drone_setup import DroneSetup
from src.project_data.companion_runtime import CompanionRuntime
from src.project_data.native_context import SelectedNativeContext
from src.node_command_history import NodeCommandHistory
from src.project_data.paths import ProjectPaths
from tests.conftest import SyncASGITestClient
from tests.test_companion_configuration_pull import endpoint, projection, setup
from tests.test_companion_runtime_lifecycle import heartbeat
from tests.test_receiver_configuration import prepared
from tests.test_receiver_configuration_api import api, headers


def save(state, rev):
    proposal = projection(rev)
    state["body"] = json.dumps({"intent_id": str(uuid4()), "projection": proposal.model_dump(),
                                "operational_adoption": False}).encode()
    return proposal


def native(runtime, mock_params, *, bind_loop=True):
    config = runtime.configuration()
    history = NodeCommandHistory(config.hw_id)
    server = DroneAPIServer(mock_params, config, command_history=history,
                            project_paths=runtime.paths, native_admission=runtime.native_admission)
    setup_owner = DroneSetup(mock_params, config, api_server=server)
    config.drone_setup = setup_owner
    if bind_loop:
        setup_owner.bind_mission_event_loop()
    runtime.native_started(config)
    return setup_owner, server


async def test_native_command_waits_for_the_working_receipt(setup, heartbeat, monkeypatch, mock_params):
    from src.drone_communicator import DroneCommunicator
    from src.params import Params

    paths, identity, _ = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        history = NodeCommandHistory(config.hw_id)
        server = DroneAPIServer(mock_params, config, command_history=history,
                                project_paths=paths, native_admission=runtime.native_admission)
        server.set_drone_communicator(DroneCommunicator(config, Params, runtime.drones))
        body = {"mission_type": 101, "command_id": "during-native-start"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app),
                                     base_url="http://companion") as client:
            response = await client.post("/api/v1/drone/commands", json=body)
            assert response.status_code == 503
            assert response.json()["detail"] == "Companion configuration unavailable; command was not accepted"
            assert history.get(body["command_id"]) is None

            runtime.native_started(config)
            response = await client.post("/api/v1/drone/commands", json=body)
            assert response.json()["status"] == "accepted"
            assert history.get(body["command_id"]) is not None


@pytest.mark.asyncio
async def test_midtransfer_binding_and_newer_selection_fence_only_the_captured_candidate(
    setup, heartbeat, monkeypatch, mock_params,
):
    paths, identity, station = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        desired = save(station, 2)
        await runtime.refresh()
        save(station, 3)
        prepared = SelectedNativeContext.from_projection(desired, process_boot_id=config.native_context.process_boot_id,
                                                         hw_id=1, mode="real")
        station.update(blocked=True, entered=threading.Event(), release=threading.Event())
        fetch = asyncio.create_task(runtime.refresh())
        try:
            assert await asyncio.to_thread(station["entered"].wait, 2)
            scheduler, api = native(runtime, mock_params)
            stop = threading.Event()
            epoch = api._launch_preparation_store.epoch
            # This exact candidate already matches; the pre-binding pull is
            # the only work preventing its admission.
            assert runtime.pending_candidate() == prepared
            assert not await scheduler.try_fence_idle_commands(stop, candidate=prepared)
            assert not api.commands_fenced
            assert api._launch_preparation_store.epoch == epoch
        finally:
            station["release"].set()
            await fetch
        latest = runtime.pending_candidate()
        assert latest.revision == 3
        assert not await scheduler.try_fence_idle_commands(stop, candidate=prepared)
        assert not await scheduler.try_fence_idle_commands(stop, candidate=replace(latest, process_boot_id=str(uuid4())))
        different = latest.payload
        different["fleet"][0]["callsign"] = "different content at same revision"
        wrong_digest = SelectedNativeContext.from_projection(
            projection(latest.revision, payload=different), process_boot_id=latest.process_boot_id, hw_id=1, mode="real")
        assert wrong_digest.digest != latest.digest
        assert not await scheduler.try_fence_idle_commands(stop, candidate=wrong_digest)
        assert not await scheduler.try_fence_idle_commands(stop)
        assert not api.commands_fenced
        assert api._launch_preparation_store.epoch == epoch
        with monkeypatch.context() as m:
            for reader in ("selected_context", "status"):
                m.setattr(runtime._pull, reader, Mock(side_effect=AssertionError("storage lookup during idle claim")))
            assert await scheduler.try_fence_idle_commands(stop, candidate=latest)
        assert api._launch_preparation_store.epoch == epoch + 1
        before = len(station["seen"])
        save(station, 4)
        after = await runtime.refresh()
        assert len(station["seen"]) == before
        assert after["selected"]["revision"] == 3
        assert after["constructed"]["revision"] == 1
        assert after["consumers"] == {}


@pytest.mark.asyncio
async def test_pull_after_claim_linearizes_with_http_and_selection(setup, heartbeat, monkeypatch, mock_params):
    paths, identity, station = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        scheduler, api = native(runtime, mock_params, bind_loop=False)
        save(station, 2)
        await runtime.refresh()
        prepared = runtime.pending_candidate()
        save(station, 3)
        before = len(station["seen"])
        claiming, attempting = threading.Event(), threading.Event()
        invalidate = api._launch_preparation_store.invalidate
        def at_claim():
            claiming.set()
            assert attempting.wait(3)
            return invalidate()
        monkeypatch.setattr(api._launch_preparation_store, "invalidate", at_claim)
        begin = runtime.native_admission.begin
        def enter_pull(**kwargs):
            attempting.set()
            return begin(**kwargs)
        monkeypatch.setattr(runtime.native_admission, "begin", enter_pull)
        # The pull runs on its owner loop. The scheduler binds its own thread's loop.
        async def submit_claim():
            scheduler.bind_mission_event_loop()
            return await scheduler.try_fence_idle_commands(threading.Event(), candidate=prepared)
        claim = asyncio.create_task(asyncio.to_thread(asyncio.run, submit_claim()))
        try:
            assert await asyncio.to_thread(claiming.wait, 3)
            result = await runtime.refresh()
        finally:
            attempting.set()
            assert await claim
        assert result["selected"]["revision"] == 2 and len(station["seen"]) == before
        response = await asyncio.to_thread(SyncASGITestClient(api.app).post, "/api/v1/drone/commands",
                                           json={"mission_type": 0, "command_id":"after-fence"})
        assert response.status_code == 503 and "was not accepted" in response.json()["detail"]
        assert api._command_history.get("after-fence") is None


@pytest.mark.asyncio
async def test_interrupted_selection_and_installed_stop_preserve_command_authority(
    setup, heartbeat, monkeypatch, mock_params,
):
    paths, identity, station = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    installed_stop = asyncio.Event()
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4()), stop=installed_stop) as runtime:
        await runtime.refresh()
        scheduler, api = native(runtime, mock_params)
        save(station, 2)
        await runtime.refresh()
        prepared = runtime.pending_candidate()
        stop = threading.Event()
        epoch = api._launch_preparation_store.epoch
        save(station, 3)
        install = runtime._pull._install
        def fail_after_select(*args):
            assert install(*args) == "selected"
            raise OSError("failure after durable selection")
        with monkeypatch.context() as m:
            m.setattr(runtime._pull, "_install", fail_after_select)
            with pytest.raises(OSError, match="after durable selection"):
                await runtime.refresh()
        assert not await scheduler.try_fence_idle_commands(stop, candidate=prepared)
        assert not await scheduler.try_fence_idle_commands(stop, candidate=runtime.pending_candidate())
        await runtime.refresh()
        corrected = runtime.pending_candidate()
        installed_stop.set()
        assert not await scheduler.try_fence_idle_commands(stop, candidate=corrected)
        assert not api.commands_fenced and api._launch_preparation_store.epoch == epoch


@pytest.mark.asyncio
async def test_operator_save_during_registered_pull_updates_the_candidate_at_next_selection(
    api, tmp_path, heartbeat, monkeypatch, mock_params,
):
    from api_routes.projects import create_project_router
    from tests.test_launch_preparation_http import _command

    api.client.app.include_router(create_project_router(api.deps))
    project = api.service.catalog.list_projects()[0]["project_id"]
    route = f"/api/v1/system/projects/{project}/configuration"
    def save_label(label):
        loaded = api.client.get(route, headers=headers(api.admin))
        assert loaded.status_code == 200
        data = loaded.json()["configuration"]["payload"]["data"]
        data["fleet"][0]["callsign"] = label
        saved = api.client.put(route, headers={**headers(api.admin), "If-Match": loaded.headers["etag"]},
                               json={**data, "schema_version": 2})
        assert saved.status_code == 200, saved.text
    identity = api.query
    identity_file = tmp_path / "installed-node.json"
    identity_file.write_text(json.dumps(identity))
    token_file = tmp_path / "machine-token"
    token_file.write_text(api.drone["token"])
    for key, value in {
        "MDS_MODE":"sitl", "MDS_HW_ID":"1", "MDS_GCS_API_BASE_URL":"http://127.0.0.1:7777",
        "MDS_NODE_IDENTITY_FILE":str(identity_file), "MDS_GCS_API_TOKEN_FILE":str(token_file),
        "MDS_LOCAL_ENV_FILE":str(tmp_path / "empty.env"),
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "sitl")
    paths = ProjectPaths.resolve(code_root=tmp_path / "node-code", mode="sitl",
                                environ={"MDS_DATA_ROOT": str(tmp_path / "node-data")})
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime._pull._client.aclose()
        runtime._pull._client = httpx.AsyncClient(transport=httpx.ASGITransport(app=api.client.app))
        assert (await runtime.refresh())["state"] == "selected"
        scheduler, node = native(runtime, mock_params)
        save_label("first edit")
        assert (await runtime.refresh())["state"] == "selected"
        pending = runtime.pending_candidate()
        assert pending.fleet_entry()["callsign"] == "first edit"
        save_label("transfer in progress")
        entered, finish = asyncio.Event(), asyncio.Event()
        receive = runtime._pull._receive
        async def hold_response(response):
            assert response.status_code == 200
            entered.set()
            await finish.wait()
            return await receive(response)
        stop = threading.Event()
        epoch = node._launch_preparation_store.epoch
        with monkeypatch.context() as m:
            m.setattr(runtime._pull, "_receive", hold_response)
            transferring = asyncio.create_task(runtime.refresh())
            try:
                await asyncio.wait_for(entered.wait(), 3)
                save_label("second edit")
                assert not await scheduler.try_fence_idle_commands(stop, candidate=pending)
                # A normal preflight rejection consumes its command ID; a fenced submit could not.
                rejected = await asyncio.to_thread(SyncASGITestClient(node.app).post, "/api/v1/drone/commands",
                                                   json=_command(command_id="while-saving"))
                assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
                assert node._command_history.get("while-saving")["phase"] == "rejected"
                assert node._launch_preparation_store.epoch == epoch
            finally:
                finish.set()
                await transferring
        during = runtime.pending_candidate()
        assert during.fleet_entry()["callsign"] == "transfer in progress"
        assert (await runtime.refresh())["state"] == "selected"
        current = runtime.pending_candidate()
        assert current.fleet_entry()["callsign"] == "second edit"
        assert current.revision > during.revision > pending.revision
        assert not await scheduler.try_fence_idle_commands(stop, candidate=during)
        assert not await scheduler.try_fence_idle_commands(stop, candidate=pending)
        assert await scheduler.try_fence_idle_commands(stop, candidate=current)
        assert runtime.status()["constructed"]["revision"] < pending.revision
