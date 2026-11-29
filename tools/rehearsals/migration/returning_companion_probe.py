"""Compare an enrolled node's local metadata with the active fleet over loopback HTTP."""

import os
from functools import partial
from pathlib import Path
import sys
import time

# This isolated interpreter uses only the staged installation and the rehearsal helpers.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from enrollment_launcher_probe import CANDIDATES, PORT, _request, main


def inspect_return(software, scratch, admin, identity, edit):
    fleet_url = "/api/v1/config/fleet"
    hw_id = int(identity["hw_id"])
    if edit:
        # No companion reader or heartbeat exists during the station edit.
        rows = admin("GET", fleet_url)
        next(row for row in rows if int(row["hw_id"]) == hw_id)["callsign"] = edit["callsign"]
        admin("PUT", fleet_url, rows)

    station = next(row for row in admin("GET", fleet_url) if int(row["hw_id"]) == hw_id)
    os.chdir(scratch / "companion")
    os.environ.update(MDS_MODE=identity["runtime_mode"], MDS_LOCAL_ENV_FILE=str(scratch / "local.env"))
    sys.path.insert(0, str(software))
    from src.drone_config import ConfigLoader, DroneConfig
    from src.params import Params
    assert Params.runtime_mode == identity["runtime_mode"] and Params.offline_config and not Params.config_url
    companion = DroneConfig({}, hw_id=hw_id)
    boot_row = dict(companion.config)
    machine = partial(_request, token=(scratch / "companion-token").read_text())
    reported_address = "192.0.2.88"
    record = machine("POST", CANDIDATES + "/announce", {**identity, "primary_control_ip": reported_address})
    stamp = time.time_ns() // 1_000_000
    endpoint_report = {
        **identity,
        "observed_at_ms": stamp,
        "addresses": [{"interface": "eth0", "network": "lan", "ip": reported_address}],
    }
    packet = {
        "hw_id": identity["hw_id"],
        "pos_id": companion.pos_id,
        "ip": reported_address,
        "runtime_mode": identity["runtime_mode"],
        "timestamp": stamp,
        "network_info": {"enrollment_endpoints": endpoint_report},
    }
    assert machine("POST", "/api/v1/fleet/heartbeats", packet)["accepted"] is True
    candidates = admin("GET", CANDIDATES + "?include_inactive=true")["candidates"]
    returned = next(row for row in candidates if row["candidate_id"] == record["candidate_id"])
    heartbeats = admin("GET", "/api/v1/fleet/heartbeats")["heartbeats"]
    observed = next(row for row in heartbeats if int(row["hw_id"]) == hw_id)
    assert observed["ip"] == reported_address
    assert returned["endpoint_observation_supported"] and returned["heartbeat_status"] == "online"
    assert returned["registration_state"] == "accepted"
    assert returned["primary_control_ip"] == station["ip"] != reported_address
    assert admin("GET", fleet_url) == [station]
    assert companion.config == boot_row == ConfigLoader.read_config(hw_id)

    # This pre-existing URL loader sends no station credential. A rejected
    # fetch must not replace the last complete cache or claim a fresh read.
    cache_path = Path("online_config.json")
    cache_before = cache_path.read_bytes()
    assert ConfigLoader.fetch_online_config(f"http://127.0.0.1:{PORT}{fleet_url}", str(cache_path), hw_id) is None
    assert cache_path.read_bytes() == cache_before
    return {
        "candidate": record["candidate_id"],
        "selected_address": returned["primary_control_ip"],
        "reported_address": observed["ip"],
        "station": station,
        "companion_at_start": boot_row,
        "companion_after_heartbeat": companion.config,
        "legacy_url_cache_preserved": True,
    }


if __name__ == "__main__":
    main(inspect_return)
