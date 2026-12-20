"""Verify the revision that actually served survives selection and reboot."""

import asyncio
import json
import socket
import sqlite3
from contextlib import closing
from uuid import uuid4

import httpx
import pytest

from src.project_data.companion_runtime import CompanionRuntime
from src.project_data.companion_pull import CompanionConfigurationPull
from tests.test_companion_configuration_pull import endpoint, projection, setup
from tests.test_companion_runtime_lifecycle import heartbeat
from tests.test_installed_companion_entry import failure_log, installed_process


async def test_running_revision_survives_a_save_during_startup_and_offline_reopen(
    setup, heartbeat, monkeypatch,
):
    paths, identity, station = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    boot = str(uuid4())
    async with CompanionRuntime(paths, identity=identity, process_boot_id=boot) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        assert runtime.status()["last_working"] is None

        # A newer Save can arrive while native consumers start from the first revision.
        station["body"] = json.dumps({
            "intent_id": str(uuid4()), "projection": projection(2).model_dump(),
            "operational_adoption": False,
        }).encode()
        await runtime.refresh()
        runtime.native_started(config)
        runtime.native_started(config)
        status = runtime.status()
        working = {"revision": 1, "digest": config.native_context.digest, "boot_id": boot}
        assert status["last_working"] == working
        assert status["native_lifecycle"]["running"] == {**working, "scope": status["scope"]}
        assert status["native_lifecycle"]["verified_consumers"] == ["fleet", "swarm"]
        assert status["native_lifecycle"]["desired"]["revision"] == 2
        assert status["pending_activation"]
        rows = [row for row in runtime._pull._cache.receipts() if row["phase"] == "running"]
        assert len(rows) == 1

    station["status"] = 503
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as offline:
        status = await offline.refresh()
        assert status["selected"]["revision"] == 2
        assert status["last_working"] == working
        assert not status["native_started"]
        assert offline.configuration().native_context.revision == 2


async def test_mismatched_native_slot_never_records_a_working_revision(setup, heartbeat, monkeypatch):
    paths, identity, _ = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        monkeypatch.setattr(type(config), "pos_id", property(lambda _: 999))
        with pytest.raises(ValueError, match="native fleet or swarm readback"):
            runtime.native_started(config)
        assert runtime.status()["last_working"] is None
        heartbeat.install_configuration.assert_not_called()


async def test_equivalent_selected_bytes_keep_the_serving_revision_without_pending_activation(
    setup, heartbeat, monkeypatch,
):
    paths, identity, station = setup
    monkeypatch.setattr("src.drone_config.Params.runtime_mode", "real")
    async with CompanionRuntime(paths, identity=identity, process_boot_id=str(uuid4())) as runtime:
        await runtime.refresh()
        config = runtime.configuration()
        runtime.native_started(config)
        station["body"] = json.dumps({
            "intent_id": str(uuid4()),
            "projection": projection(2, payload=projection().payload).model_dump(),
            "operational_adoption": False,
        }).encode()
        status = await runtime.refresh()
        assert status["selected"]["revision"] == 2
        assert status["selected"]["digest"] == status["last_working"]["digest"]
        assert status["last_working"]["revision"] == 1
        assert status["pending_activation"] is False
        assert runtime.pending_candidate() is None
        heartbeat.install_configuration.assert_called_once()


async def test_offline_native_http_start_ignores_occupied_legacy_fleet_port(setup, tmp_path):
    paths, identity, station = setup
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as busy:
        busy.bind(("127.0.0.1", 0))
        candidate = projection(2)
        payload = candidate.payload
        payload["fleet"][0]["mavlink_port"] = busy.getsockname()[1]
        station["body"] = json.dumps({
            "intent_id": str(uuid4()), "projection": projection(2, payload=payload).model_dump(),
            "operational_adoption": False,
        }).encode()
        async with CompanionConfigurationPull(paths, identity=identity, process_boot_id=str(uuid4())) as pull:
            assert (await pull.refresh())["selected"]["revision"] == 2
        station["status"] = 503
        with installed_process(setup, tmp_path) as (child, api, output):
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{api}", timeout=1) as client:
                async with asyncio.timeout(7):
                    while True:
                        try:
                            result = await client.get("/api/v1/drone/state")
                            if result.status_code == 200:
                                break
                        except httpx.ConnectError:
                            pass
                        assert child.poll() is None, failure_log(output)
                        await asyncio.sleep(.025)
                assert result.json()["pos_id"] == 9
            async with asyncio.timeout(3):
                while True:
                    observations = [row["body"]["network_info"].get("native_lifecycle", {})
                                    for row in station["seen"] if "body" in row]
                    active = next((row for row in reversed(observations) if row.get("state") == "active"), None)
                    if active is not None and active.get("delivery_state") == "station_unavailable":
                        break
                    await asyncio.sleep(.02)
            assert active["running"]["revision"] == active["selected"]["revision"] == 2
            assert active["desired"] is None


async def test_busy_native_http_port_does_not_record_an_unstarted_revision(setup, tmp_path):
    paths, _, _ = setup
    with installed_process(setup, tmp_path, occupied_api=True) as (child, _, output):
        assert await asyncio.to_thread(child.wait, 8) == 1, failure_log(output)
        assert "address already in use" in failure_log(output).lower()
    path = paths.mode_root / "node/config-cache.sqlite3"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT COUNT(*) FROM cache_receipts WHERE phase='running'").fetchone()[0] == 0
