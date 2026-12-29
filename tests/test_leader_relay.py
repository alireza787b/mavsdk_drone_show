"""Loopback-only leader, station and one peer. No SDK, network discovery or hardware."""
import asyncio
from contextlib import asynccontextmanager, nullcontext
import json
import secrets
import socket
import time

import aiohttp
from fastapi import FastAPI, HTTPException
import pytest
import uvicorn

from smart_swarm_src import leader_relay
from smart_swarm_src.leader_transport import LeaderStateSupervisor
from smart_swarm_src.link_evidence import LinkEvidence
from smart_swarm_src.motion_state_validity import validate_leader_motion_sample
from src import swarm_observation as wire
from src.drone_api_routes import DRONE_SWARM_STATE_ROUTE
from src.endpoint_paths import EndpointPaths
from src.smart_swarm_contract import SwarmLinkObservation
from tests.test_fleet_telemetry_paths import policy as approval
from tests.test_leader_transport import policy, stop
from tests.test_smart_swarm_runtime_boundaries import _valid_global_sample, swarm_runtime, reset_swarm_runtime_state

REVISION = "d" * 64
LEADER = approval().model_copy(update={"primary_ip": "127.0.0.1", "backup_ip": "127.0.0.3"})
PEER = approval().model_copy(update={"hw_id": "2", "node_uuid": "enrolled-2", "primary_ip": "127.0.0.2"})
TARGET = (12, 1, LEADER.primary_ip)
SESSION = ("follower-start", REVISION, "follower-runtime", 4)


def observation():
    now = time.time_ns() // 1_000_000
    mode_stamp = now // 1000 * 1000
    return dict(_valid_global_sample(now), node_uuid=LEADER.node_uuid, runtime_mode="real",
                process_boot_id="leader-boot", source_time_boot_ms=now, stream_seq=now,
                runtime_id="leader-runtime", session_id="leader-start", applied_revision=REVISION,
                source_frame="global_lla_ned",
                capture_activity=dict(swarm_active=True, valid_for_ms=2500, is_armed=True, landed_state=2,
                                      heartbeat_timestamp_ms=mode_stamp, landed_state_timestamp_ms=mode_stamp,
                                      flight_mode=3 << 16))


def valid(sample):
    return validate_leader_motion_sample(sample, expected_hw_id=1, use_local_ned=False,
        now_epoch_ms=time.time_ns() // 1_000_000, max_source_age_sec=1.5).valid


@pytest.fixture
def grants(monkeypatch, tmp_path):
    path = tmp_path / "grants.json"
    monkeypatch.setattr(wire, "KEY_FILE", path)
    routes = [dict(follower="3", leader="1", via=via, source_key=secrets.token_hex(32),
                   relay_key=secrets.token_hex(32)) for via in ("gcs", "2")]

    def install(identity):
        rows = [dict(r) for r in routes if identity in (r["leader"], r["follower"], r["via"])]
        for row in rows:
            if identity == row["leader"]:
                row.pop("relay_key")
            elif identity == row["via"]:
                row.pop("source_key")
        path.write_text(json.dumps(dict(identity=identity, routes=rows)))
        path.chmod(0o600)
        return wire.load_grants(identity)
    return install


def test_relay_requires_private_local_role_keys_and_distinct_hops(grants):
    assert wire.load_grants("3") == ()
    row, peer = grants("3")
    wire.KEY_FILE.chmod(0o644)
    assert wire.load_grants("3") == ()
    wire.KEY_FILE.chmod(0o600)
    assert not wire.load_grants("1")
    assert row.source_key not in repr(row)
    for malformed in (dict(via="1"), dict(via="3"), dict(via="other"), dict(via="2", relay_key=row.source_key)):
        wire.KEY_FILE.write_text(json.dumps(dict(identity="3", routes=[row.model_dump() | malformed])))
        assert wire.load_grants("3") == ()
    assert not grants("gcs")[0].source_key
    assert not grants(peer.via)[0].source_key


@asynccontextmanager
async def serve(app, host="127.0.0.1", port=0):
    with socket.socket() as sock:
        sock.bind((host, port))
        server = uvicorn.Server(uvicorn.Config(app, loop="asyncio", lifespan="off", log_level="error"))
        server.capture_signals = nullcontext
        running = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(3):
                while not server.started:
                    await asyncio.sleep(.01)
            yield sock.getsockname()[1]
        finally:
            server.should_exit = True
            await running


@pytest.mark.parametrize("total_loss", [False, True])
async def test_real_13035ms_outage_through_signed_latest_reads(grants, monkeypatch, swarm_runtime, total_loss):
    native, gcs, peer = FastAPI(), FastAPI(), FastAPI()
    outage = None
    relay_online = True
    paths, receipts = [], []
    observer = LinkEvidence(SESSION[0])

    def sample():
        if total_loss and outage is not None:
            raise HTTPException(503)
        return observation()

    @native.get(DRONE_SWARM_STATE_ROUTE)
    async def direct():
        if outage is not None:
            raise HTTPException(503)
        return sample()

    def lookup(hw):
        return {"1": LEADER, "2": PEER}[str(hw)]

    def accept(data, source):
        if not swarm_runtime.apply_leader_state_sample(data, source):
            return False
        receipts.append(time.monotonic())
        return True

    def observe(event):
        observer.transport_event(event)
        if event.startswith("path_"):
            paths.append(event)

    grants("1")
    wire.install_observation_route(native, "1", lookup, lambda: port, sample=sample)
    grants("gcs")
    wire.install_observation_route(gcs, "gcs", lambda hw: lookup(hw) if relay_online else None, lambda: port)
    grants("2")
    wire.install_observation_route(peer, "2", lookup, lambda: port, serving_identity=lambda: PEER)
    try:
        async with serve(native) as port, serve(gcs) as station, serve(peer, "127.0.0.2", port):
            monkeypatch.setattr(leader_relay, "gcs_api_url", lambda route: f"http://127.0.0.1:{station}{route}")
            monkeypatch.setattr(leader_relay, "gcs_auth_headers", lambda: {})
            supervisor = LeaderStateSupervisor(lambda: TARGET, asyncio.Event(), accept,
                policy(port=port, stream_enabled=False, request_timeout=1, poll_interval=1/3, sample_idle_timeout=1.5),
                observe=observe, follower_id=3, endpoint_policy=lookup, validate_sample=valid,
                relay_grants=grants("3"), relay_session=lambda: SESSION)
            task = asyncio.create_task(supervisor.run())
            try:
                async with asyncio.timeout(3):
                    while not receipts:
                        await asyncio.sleep(.01)
                outage = time.monotonic()
                baseline = dict(swarm_runtime.LEADER_STATE)
                await asyncio.sleep(6)
                relay_online = False
                while (remaining := outage + 13.035 - time.monotonic()) > 0:
                    await asyncio.sleep(remaining)
                elapsed = time.monotonic() - outage
                assert elapsed >= 13.035
                outage = None
                fields = observer.fields(hw_id=3, leader_hw_id=1, leader=swarm_runtime.LEADER_STATE,
                                         own={}, source_limit=1.5, hard_limit=5)
                current = SwarmLinkObservation.current(fields, hw_id=3, follow=1,
                    now_ms=fields["observed_at_ms"], session_id=SESSION[0])
                if total_loss:
                    assert paths == ["path_preferred"]
                    assert current["state"] == "missing" and current["heading_age_ms"] >= 13035
                    assert swarm_runtime.LEADER_STATE == baseline
                else:
                    assert paths == ["path_preferred", "path_gcs", "path_peer/2"]
                    assert current["connection_path"] == "peer" and current["relay_hw_id"] == "2"
                    assert current["state"] == "fresh" and current["transport"] == "http-relay"
                    assert current["path_changed_at_ms"] > baseline["received_at_ms"]
                    assert max(b - a for a, b in zip(receipts, receipts[1:])) < 1.5
                before = receipts[-1]
                async with asyncio.timeout(3):
                    while receipts[-1] == before or paths[-1] != "path_preferred":
                        await asyncio.sleep(.01)
                assert swarm_runtime.LEADER_STATE["transport"] == "http-fallback"
            finally:
                await stop(task)
    finally:
        observer.close()


@pytest.mark.parametrize("change", ["deadline", "target", "approval", "peer", "session", "takeover",
                                     "process_boot_id", "session_id", "runtime_id", "applied_revision",
                                     "source_frame", "node_uuid", "hw_id", "runtime_mode", "stream_seq",
                                     "source_time_boot_ms", "attitude_timestamp_ms", "global_position_timestamp_ms",
                                     "frozen", "stale_activity"])
async def test_relay_cannot_replace_the_direct_source_or_retimestamp_data(grants, swarm_runtime, monkeypatch, change):
    target, context = TARGET, SESSION
    endpoints = {"1": LEADER, "2": PEER}
    owner = LeaderStateSupervisor(lambda: target, asyncio.Event(), swarm_runtime.apply_leader_state_sample,
                                 policy(request_timeout=.2), endpoint_policy=lambda hw: endpoints[str(hw)],
                                 validate_sample=valid)
    paths = EndpointPaths(LEADER)
    grant = grants("3")[1]
    relay = owner._relay = leader_relay.RelayRecovery(owner, target, paths, lambda: context, [grant])
    first = observation()
    assert owner._offer(TARGET, first, "ws", paths, LEADER.primary_ip)
    latest = dict(swarm_runtime.LEADER_STATE)
    relay.last_direct -= 1

    async def read(*args, **kwargs):
        nonlocal target, context
        assert kwargs["headers"] == {}  # No station token on an aircraft link.
        data = dict(first, stream_seq=first["stream_seq"] + 1,
                    global_position_timestamp_ms=first["global_position_timestamp_ms"] + 20,
                    attitude_timestamp_ms=first["attitude_timestamp_ms"] + 20)
        if change == "approval":
            endpoints["1"] = LEADER.model_copy(update={"revision": "c" * 64})
        elif change == "peer":
            endpoints["2"] = PEER.model_copy(update={"revision": "c" * 64})
        elif change == "session":
            context = (*SESSION[:-1], 5)
        elif change == "takeover":
            context = None
        elif change == "target":
            target = (13, *TARGET[1:])
        elif change == "deadline":
            await asyncio.sleep(.21)
        elif change == "frozen":
            return first
        elif change == "stale_activity":
            data["capture_activity"] = dict(first["capture_activity"], valid_for_ms=0)
        elif change in ("stream_seq", "source_time_boot_ms", "attitude_timestamp_ms", "global_position_timestamp_ms"):
            data[change] = first[change] - 1
        else:
            data[change] = "changed"
        return data

    monkeypatch.setattr(leader_relay, "read_observation", read)
    await relay.read(grant)
    assert swarm_runtime.LEADER_STATE == latest and relay.via is None


async def test_read_only_request_proofs_no_chain_and_no_replay(grants, monkeypatch):
    native, relay = FastAPI(), FastAPI()
    seen = []
    grants("1")
    wire.install_observation_route(native, "1", lambda _: None, lambda: port, sample=observation)
    grants("gcs")
    wire.install_observation_route(relay, "gcs", lambda _: LEADER, lambda: port)

    @native.middleware("http")
    async def inspect(request, call_next):
        assert request.method == "GET" and request.url.path == wire.OBSERVATION_ROUTE
        response = await call_next(request)
        if response.status_code == 200:
            assert not request.headers.get(wire.RELAY) and not request.headers.get("Authorization")
            seen.append(request.headers[wire.REQUEST])
        return response

    grant = grants("3")[0]
    async with serve(native) as port, serve(relay) as station, aiohttp.ClientSession() as client:
        url = wire.observation_url("127.0.0.1", station)
        async with client.get(url) as response:
            assert response.status == 403
        async with client.post(url) as response:
            assert response.status == 405
        async with client.get(wire.observation_url("127.0.0.1", port)) as response:
            assert response.status != 200
        assert not seen

        real_fetch = wire._fetch
        sent = {}

        async def fetch(client, address, headers, timeout):
            if address == url:
                sent.update(headers)
            return await real_fetch(client, address, headers, timeout)

        monkeypatch.setattr(wire, "_fetch", fetch)
        result = await wire.read_observation(client, url, grant, session="current", revision=REVISION,
            approval=LEADER.revision, timeout=1, headers={"Authorization": "Bearer station-only"})
        assert result["hw_id"] == 1 and len(seen) == 1
        async with client.get(url, headers=sent) as response:
            assert response.status == 403
        async with client.get(wire.observation_url("127.0.0.1", port), headers=sent) as response:
            assert response.status != 200
        assert len(seen) == 1


@pytest.mark.parametrize("change", ["corrupt_source", "corrupt_relay", "changed_data", "new_nonce"])
async def test_follower_requires_both_proofs_on_the_original_bytes(grants, monkeypatch, change):
    grant = grants("3")[0]

    async def fetch(client, url, headers, timeout):
        challenge = headers[wire.REQUEST]
        body = json.dumps(observation()).encode()
        if change == "new_nonce":
            challenge += " "
        proofs = {
            wire.SOURCE: wire._proof(grant.source_key, b"source-reply", challenge, body),
            wire.RELAY: wire._proof(grant.relay_key, b"relay-reply", challenge, body),
        }
        if change == "changed_data":
            body = b"{}"
            proofs[wire.RELAY] = wire._proof(grant.relay_key, b"relay-reply", challenge, body)
        elif change.startswith("corrupt"):
            proofs[wire.RELAY if change == "corrupt_relay" else wire.SOURCE] = ""
        return body, proofs

    monkeypatch.setattr(wire, "_fetch", fetch)
    with pytest.raises(ValueError):
        await wire.read_observation(None, "", grant, session="current", revision=REVISION,
                                    approval=LEADER.revision, timeout=1, headers={})


def test_native_sample_only_identifies_the_active_controller():
    from types import SimpleNamespace
    from tests.test_drone_communicator import build_drone_config
    from src.drone_communicator import DroneCommunicator
    from src.drone_api_server import DroneAPIServer

    config = build_drone_config(follow_value=0)
    node = DroneCommunicator(config, SimpleNamespace(enable_default_subscriptions=False), {})
    context = dict(session_id="start", runtime_id="runtime", applied_revision=REVISION)
    for active in (True, False):
        node._swarm_assignment_cache.install_runtime(dict(active=active, **context))
        sample = DroneAPIServer._serialize_swarm_state_payload(node.get_swarm_state())
        assert {k: sample[k] for k in context} == (context if active else dict.fromkeys(context))


async def test_redirect_cannot_change_leader_destination():
    from aiohttp import web
    from src.drone_api_routes import DRONE_WS_SWARM_STATE_ROUTE

    contacted = []
    rejected = asyncio.Event()

    async def redirect(_):
        raise web.HTTPFound("/unapproved")

    async def redirected(_):
        contacted.append(True)
        return web.json_response(observation())

    app = web.Application()
    app.router.add_get(DRONE_WS_SWARM_STATE_ROUTE, redirect)
    app.router.add_get("/unapproved", redirected)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, LEADER.primary_ip, 0).start()
        supervisor = LeaderStateSupervisor(lambda: TARGET, asyncio.Event(), lambda *_: True,
            policy(port=runner.addresses[0][1], http_enabled=False, connect_timeout=1),
            endpoint_policy=lambda _: LEADER,
            observe=lambda reason: rejected.set() if reason == "ws_ClientConnectionError" else None)
        task = asyncio.create_task(supervisor.run())
        try:
            await asyncio.wait_for(rejected.wait(), 2)
            assert not contacted
        finally:
            await stop(task)
    finally:
        await runner.cleanup()


def test_relay_attitude_can_advance_between_native_telemetry_ticks(swarm_runtime):
    first = observation()
    assert swarm_runtime.apply_leader_state_sample(first, "ws")
    position_time = swarm_runtime.LEADER_STATE["update_time"]
    new_heading = dict(first, attitude_timestamp_ms=first["attitude_timestamp_ms"] + 20, yaw_deg=45.)
    assert swarm_runtime.apply_leader_state_sample(new_heading, "http-relay")
    assert swarm_runtime.LEADER_STATE["update_time"] == position_time
    assert swarm_runtime.LEADER_STATE["yaw"] == 45.
    assert not swarm_runtime.apply_leader_state_sample(new_heading, "http-relay")
