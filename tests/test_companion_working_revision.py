"""Verify the revision that actually served survives selection and reboot."""

import asyncio
import errno
import json
import socket
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest

from src.project_data.companion_runtime import CompanionRuntime
from src.project_data.companion_pull import CompanionConfigurationPull
from tests.test_companion_configuration_pull import endpoint, projection, setup
from tests.test_companion_runtime_lifecycle import heartbeat
from tests.test_installed_companion_entry import failure_log, installed_process, port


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
        assert status["native_lifecycle"]["running"] == working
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


async def test_offline_installed_entry_uses_prior_udp_binding_if_desired_port_is_occupied(setup, tmp_path):
    paths, identity, station = setup
    enable_udp = """
import struct
Params.enable_udp_telemetry = True
Params.enable_default_subscriptions = False
Params.GCS_IP = '127.0.0.1'
# Use the existing test wire format while exercising the live socket owner.
Params.telem_struct_fmt = '!5BI8dBIB'
Params.telem_packet_size = struct.calcsize(Params.telem_struct_fmt)
"""

    def publish(revision, udp_port):
        body = projection(revision).payload
        body["fleet"][0]["mavlink_port"] = udp_port
        station["body"] = json.dumps({
            "intent_id": str(uuid4()), "projection": projection(revision, payload=body).model_dump(),
            "operational_adoption": False,
        }).encode()

    async def active_after(index, child, output):
        async with asyncio.timeout(8):
            while True:
                snapshots = [
                    record["body"]["network_info"].get("native_lifecycle", {})
                    for record in station["seen"][index:] if "body" in record
                ]
                active = next((snapshot for snapshot in snapshots if snapshot["state"] == "active"), None)
                if active:
                    return active
                assert child.poll() is None, failure_log(output)
                await asyncio.sleep(.02)

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as busy:
        busy.bind(("127.0.0.1", 0))
        desired_port = busy.getsockname()[1]
        working_port = port(socket.SOCK_DGRAM)
        publish(1, working_port)
        with installed_process(setup, tmp_path, before_entry=enable_udp) as (child, _, output):
            assert (await active_after(0, child, output))["running"]["revision"] == 1

        publish(2, desired_port)
        async with CompanionConfigurationPull(paths, identity=identity, process_boot_id=str(uuid4())) as pull:
            assert (await pull.refresh())["selected"]["revision"] == 2
        station["status"] = 503
        index = len(station["seen"])
        with installed_process(setup, tmp_path, before_entry=enable_udp, prepare_storage=False) as (child, _, output):
            active = await active_after(index, child, output)
            assert active["running"]["revision"] == 1
            assert active["udp_binding"] == {"host": "0.0.0.0", "port": working_port}
            assert active["desired"]["revision"] == active["failed_start"]["revision"] == 2
            assert active["failed_start"]["reason"] == f"UDP port {desired_port} is already in use"
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                with pytest.raises(OSError) as exc:
                    probe.bind(("127.0.0.1", working_port))
                assert exc.value.errno == errno.EADDRINUSE

    index = len(station["seen"])
    with installed_process(setup, tmp_path, before_entry=enable_udp, prepare_storage=False) as (child, _, output):
        active = await active_after(index, child, output)
        assert active["running"]["revision"] == active["desired"]["revision"] == 2
        assert active["udp_binding"] == {"host": "0.0.0.0", "port": desired_port}
        assert "failed_start" not in active


async def test_busy_port_without_a_working_receipt_leaves_native_custody_clean(setup, tmp_path):
    paths, identity, station = setup
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as busy:
        busy.bind(("127.0.0.1", 0))
        async with CompanionConfigurationPull(paths, identity=identity, process_boot_id=str(uuid4())) as pull:
            assert (await pull.refresh())["selected"]["revision"] == 1
            assert pull.status()["last_working"] is None
            payload = projection(2).payload
            payload["fleet"][0]["mavlink_port"] = busy.getsockname()[1]
            station["body"] = json.dumps({
                "intent_id": str(uuid4()), "projection": projection(2, payload=payload).model_dump(),
                "operational_adoption": False,
            }).encode()
            assert (await pull.refresh())["selected"]["revision"] == 2
        with installed_process(setup, tmp_path, before_entry="Params.enable_udp_telemetry = True") as (
            child, _, output,
        ):
            assert await asyncio.to_thread(child.wait, 8) == 1
            assert "Address already in use" in failure_log(output)
        path = paths.mode_root / "node/commands/node-command-1.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute("SELECT generation,state FROM native_run").fetchone() == (None, "clean")
