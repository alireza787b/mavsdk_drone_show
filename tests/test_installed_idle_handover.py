"""Use the fixed launcher, kernel locks and sockets for an idle Save handoff."""
import asyncio
from contextlib import closing
import json
import socket
import sqlite3
import threading
from uuid import uuid4

import httpx
import pytest

from src.project_data.paths import ProjectPaths
from tests.test_companion_configuration_pull import endpoint, projection, setup
from tests.test_installed_companion_entry import failure_log, installed_process, port
from tests.test_receiver_configuration import prepared
from tests.test_receiver_configuration_api import api, headers


_UDP = """
import struct
Params.enable_udp_telemetry = True
Params.enable_default_subscriptions = False
Params.GCS_IP = '127.0.0.1'
Params.telem_struct_fmt = '!5BI8dBIB'
Params.telem_packet_size = struct.calcsize(Params.telem_struct_fmt)
"""

_HELD_REQUEST = """
import asyncio
from pathlib import Path
from fastapi import Depends
from src.drone_api_server import DroneAPIServer

setup_routes = DroneAPIServer.setup_routes
def with_held_request(self):
    setup_routes(self)

    @self.app.get('/test/held-request', dependencies=[Depends(self._admit_native_request)])
    async def hold_request():
        Path('request-admitted').touch()
        async with asyncio.timeout(12):
            while not Path('request-released').exists():
                await asyncio.sleep(.025)
        return {'completed': True}

DroneAPIServer.setup_routes = with_held_request
"""


def publish(station, revision, udp_port, **fields):
    payload = projection(revision).payload
    payload["fleet"][0].update(mavlink_port=udp_port, **fields)
    desired = projection(revision, payload=payload)
    station["body"] = json.dumps({
        "intent_id": str(uuid4()), "projection": desired.model_dump(),
        "operational_adoption": False,
    }).encode()
    return desired


async def presence(station, child, output, match, *, start=0):
    async with asyncio.timeout(12):
        while True:
            for record in reversed(station["seen"][start:]):
                native = record.get("body", {}).get("network_info", {}).get("native_lifecycle", {})
                if native.get("state") == "active" and match(native):
                    return native
            assert child.poll() is None, failure_log(output)
            await asyncio.sleep(.025)


def receipts(paths):
    path = paths.mode_root / "node/config-cache.sqlite3"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(
            "SELECT phase,revision,boot_id FROM cache_receipts WHERE phase IN ('handover','running') ORDER BY receipt_id"
        ).fetchall()


@pytest.mark.parametrize("failure", [None, "exec", "readback"])
async def test_real_idle_handoff_keeps_process_identity_and_recovers_failure(setup, tmp_path, failure):
    paths, _, station = setup
    working_port = port(socket.SOCK_DGRAM)
    fixture = _UDP
    if failure == "exec":
        fixture += """
import errno, os
from pathlib import Path
original_exec = os.execve
def fail_selected(file, args, env):
    marker = Path('injected-exec-failure')
    if '_MDS_HANDOVER_RECEIPT' in env and not marker.exists():
        marker.touch()
        raise OSError(errno.ENOEXEC, 'injected exec failure')
    return original_exec(file, args, env)
os.execve = fail_selected
"""
    elif failure == "readback":
        fixture += """
import os
from src.project_data.companion_runtime import CompanionRuntime
if '_MDS_HANDOVER_RECEIPT' in os.environ:
    def reject_readback(*args, **kwargs):
        raise ValueError('injected candidate readback failure')
    CompanionRuntime.native_started = reject_readback
"""
    publish(station, 1, working_port)
    with installed_process(setup, tmp_path, before_entry=fixture, configure_exec=True) as (child, _, output):
        previous = await presence(station, child, output, lambda s: s["running"]["revision"] == 1)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as busy:
            busy.bind(("127.0.0.1", 0))
            desired_port = busy.getsockname()[1]
            publish(station, 2, desired_port)
            pending = await presence(station, child, output, lambda s: "pending_reason" in s)
            assert pending["generation"] == previous["generation"]
            assert pending["udp_binding"]["port"] == working_port
            assert [(phase, rev) for phase, rev, _ in receipts(paths)] == [("running", 1)]
        if failure == "readback":
            assert await asyncio.to_thread(child.wait, 10) == 1
            assert "injected candidate readback failure" in failure_log(output)
            assert [(phase, rev) for phase, rev, _ in receipts(paths)] == [
                ("running", 1), ("handover", 2),
            ]
        elif failure == "exec":
            active = await presence(station, child, output, lambda s: "failed_start" in s)
            assert active["running"]["revision"] == 1 and active["desired"]["revision"] == 2
            assert active["failed_start"]["revision"] == 2
            assert active["udp_binding"]["port"] == working_port
        else:
            active = await presence(station, child, output, lambda s: s["running"]["revision"] == 2)
            assert active["udp_binding"]["port"] == desired_port
        if failure == "readback":
            assert_clean(paths, previous["generation"])
        else:
            assert_active(paths, child, active, previous["generation"], 1 if failure else 2)
            if failure == "exec":
                publish(station, 3, desired_port, callsign="corrected")
                corrected = await presence(station, child, output, lambda s: s["running"]["revision"] == 3)
                assert corrected["udp_binding"]["port"] == desired_port
                assert corrected["generation"] != active["generation"]
                assert [(phase, rev) for phase, rev, _ in receipts(paths)][-2:] == [
                    ("handover", 3), ("running", 3),
                ]

    if failure == "readback":
        station["status"] = 503
        start = len(station["seen"])
        with installed_process(setup, tmp_path, before_entry=fixture, configure_exec=True, prepare_storage=False) as (
            child, _, output,
        ):
            active = await presence(station, child, output, lambda s: "failed_start" in s, start=start)
            assert active["running"]["revision"] == 1 and active["desired"]["revision"] == 2
            assert_active(paths, child, active, previous["generation"], 1)


def assert_clean(paths, previous_generation):
    db = paths.mode_root / "node/commands/node-command-1.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        generation, state = connection.execute("SELECT generation,state FROM native_run").fetchone()
    assert state == "clean" and generation != previous_generation


def assert_active(paths, child, active, previous_generation, running_revision):
    assert active["generation"] != previous_generation
    assert set(active["verified_consumers"]) == {"fleet", "swarm", "udp"}
    db = paths.mode_root / "node/commands/node-command-1.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as connection:
        generation, containment = connection.execute(
            "SELECT generation,containment FROM native_run WHERE state='active'"
        ).fetchone()
    assert generation == active["generation"] and json.loads(containment)["pid"] == child.pid
    assert [(phase, rev) for phase, rev, _ in receipts(paths)] == [
        ("running", 1), ("handover", 2), ("running", running_revision),
    ]
    assert child.poll() is None


async def test_authenticated_project_save_execs_to_the_new_configuration(api, tmp_path, monkeypatch):
    import uvicorn
    from fastapi import Request
    from api_routes.projects import create_project_router

    app = api.client.app
    app.include_router(create_project_router(api.deps))
    station = {"seen": []}

    @app.post("/api/v1/fleet/heartbeats")
    async def heartbeat(request: Request):
        station["seen"].append({"body": await request.json()})
        return {"accepted": True}

    project = api.service.catalog.list_projects()[0]["project_id"]
    route = f"/api/v1/system/projects/{project}/configuration"

    def save(callsign, udp_port):
        # The installed station fleet owns transport. The project Save owns
        # the callsign, and publication composes the two sources.
        fleet = api.station.read("fleet")
        fleet[0]["mavlink_port"] = udp_port
        api.station.write("fleet", fleet)
        loaded = api.client.get(route, headers=headers(api.admin))
        assert loaded.status_code == 200
        data = loaded.json()["configuration"]["payload"]["data"]
        data["fleet"][0]["callsign"] = callsign
        saved = api.client.put(route, headers={**headers(api.admin), "If-Match": loaded.headers["etag"]},
                               json={**data, "schema_version": 2})
        assert saved.status_code == 200, saved.text

    initial_port = port(socket.SOCK_DGRAM)
    save("Initial", initial_port)
    identity_file, token_file = tmp_path / "identity.json", tmp_path / "token"
    identity_file.write_text(json.dumps(api.query))
    token_file.write_text(api.drone["token"])
    paths = ProjectPaths.resolve(code_root=tmp_path / "code", mode="sitl",
                                 environ={"MDS_DATA_ROOT": str(tmp_path / "data")})
    with socket.socket() as gcs:
        gcs.bind(("127.0.0.1", 0))
        for key, value in {
            "MDS_MODE": "sitl", "MDS_HW_ID": "1",
            "MDS_GCS_API_BASE_URL": f"http://127.0.0.1:{gcs.getsockname()[1]}",
            "MDS_NODE_IDENTITY_FILE": str(identity_file), "MDS_GCS_API_TOKEN_FILE": str(token_file),
            "MDS_LOCAL_ENV_FILE": str(tmp_path / "empty.env"),
        }.items():
            monkeypatch.setenv(key, value)
        station_server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning"))
        thread = threading.Thread(target=station_server.run, kwargs={"sockets": [gcs]}, daemon=True)
        thread.start()
        try:
            async with asyncio.timeout(5):
                while not station_server.started:
                    await asyncio.sleep(.025)
            with installed_process((paths, api.query, station), tmp_path, configure_exec=True,
                                   before_entry=_UDP + _HELD_REQUEST) as (
                child, api_port, output,
            ):
                initial = await presence(station, child, output, lambda s: True)
                assert initial["udp_binding"]["port"] == initial_port
                desired_port = port(socket.SOCK_DGRAM)
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{api_port}", timeout=12) as client:
                    held = asyncio.create_task(client.get("/test/held-request"))
                    try:
                        async with asyncio.timeout(4):
                            while not (tmp_path / "request-admitted").exists():
                                await asyncio.sleep(.025)
                        save("Saved through GCS", desired_port)
                        pending = await presence(station, child, output,
                            lambda s: s["desired"]["revision"] > initial["desired"]["revision"])
                        assert pending["generation"] == initial["generation"]
                        assert pending["udp_binding"]["port"] == initial_port
                        assert receipts(paths)[-1][1] == initial["running"]["revision"]
                    finally:
                        (tmp_path / "request-released").touch()
                        assert (await held).json() == {"completed": True}
                active = await presence(station, child, output,
                    lambda s: s["running"]["revision"] > initial["running"]["revision"])
                assert active["generation"] != initial["generation"]
                assert active["udp_binding"]["port"] == desired_port
                rows = receipts(paths)
                assert [phase for phase, _, _ in rows] == ["running", "handover", "running"]
                assert rows[-1][1] == active["desired"]["revision"]
        finally:
            station_server.should_exit = True
            await asyncio.to_thread(thread.join, 5)
            assert not thread.is_alive()
