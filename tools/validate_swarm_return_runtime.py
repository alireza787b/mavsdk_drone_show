#!/usr/bin/env python3
"""Validate Swarm Return for an already airborne, tracking SITL formation."""
from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from smart_swarm_src.utils import transform_body_to_nea
from src.enums import Mission
from src.params import Params
from src.smart_swarm_contract import normalize_topology, topology_revision
from src.swarm_return_guard import horizontal_offset
from tools.runtime_validation_support import (
    ValidationApiClient, fetch_and_require_sitl_runtime, parse_csv_drone_ids,
)

ROUTE = "/api/v1/swarm/runtime/swarm-return"
FIELDS = ("time_ms", "phase", "hw_id", "latitude", "longitude", "altitude_msl_m",
          "flight_mode", "is_armed", "landed_state", "source_timestamp_ms", "yaw",
          "smart_swarm_active", "last_control_command_id")


def _touchdown_errors(preview, members, telemetry):
    """Measure leader error from launch and follower error from saved relative offsets."""
    errors = {}
    for hw in preview["target_drone_ids"]:
        row = telemetry[hw]
        if hw == preview["leader_hw_id"]:
            launch = preview["leader_destination"]
            target = (0., 0.)
            reference = (launch["latitude"], launch["longitude"])
        else:
            member = members[hw]
            parent = telemetry[member["follow"]]
            reference = (parent["position_lat"], parent["position_long"])
            target = (member["offset_x"], member["offset_y"])
            if member["frame"] == "body":
                target = transform_body_to_nea(*target, parent["yaw"])
        actual = horizontal_offset(row["position_lat"], row["position_long"], *reference)
        errors[hw] = math.dist(actual, target)
        if not errors[hw] <= preview["radius_m"]:
            raise RuntimeError(f"H{hw}: touchdown outside the formation tolerance")
    return errors


def monitor_return(client, ids, output, *, timeout=None):
    """One actuation request; missing receipts recover only by identity lookup."""
    fetch_and_require_sitl_runtime(client.base_url, client=client)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    preview = client.post_json(ROUTE + "/preview", {"target_drone_ids": ids})
    leader = preview.get("leader_hw_id")
    launch = preview.get("leader_destination") or {}
    if (preview.get("target_drone_ids") != ids or leader not in ids
            or preview.get("destination") != "formation_at_leader_launch"
            or launch.get("source") != "launch_reference"
            or not -90 <= launch.get("latitude", math.nan) <= 90
            or not -180 <= launch.get("longitude", math.nan) <= 180):
        raise RuntimeError("Return preview changed the reviewed aircraft or destination")
    assignments = client.get_json("/api/v1/config/swarm")["assignments"]
    members = {member["hw_id"]: member for member in normalize_topology(assignments)}
    if (topology_revision(assignments) != preview["revision"] or members[leader]["follow"] != "0"
            or any(members[hw]["follow"] not in ids for hw in ids if hw != leader)):
        raise RuntimeError("The reviewed formation changed or a required reference is missing")
    if timeout is None:
        # Observe the operation, its separate fallback and a final receipt poll.
        timeout = (preview["max_duration_sec"] + Params.PRECISION_MOVE_DEFAULT_TIMEOUT_SEC
                   + Params.COMMAND_TRACKING_ACTION_BUFFER_SEC)
    request = {"target_drone_ids": ids, "plan_id": preview["plan_id"],
               "idempotency_key": "swarm-return-validation-" + str(uuid.uuid4())}
    (output / "review.json").write_text(json.dumps({"preview": preview, "request": request, "assignments": assignments}, indent=2) + "\n")
    # Save the identity before submitting so a lost reply cannot justify replay.
    try:
        job = client.post_json(ROUTE, request)
    except RuntimeError as exc:
        job = None
        (output / "submission-unconfirmed.txt").write_text(str(exc) + "\n")
    deadline = time.monotonic() + timeout
    last_phase = None
    with (output / "telemetry.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        while time.monotonic() < deadline:
            if not job:
                job = client.get_json(ROUTE + "?idempotency_key=" + request["idempotency_key"])
            else:
                job = client.get_json(ROUTE + "/" + job["return_id"])
            if job.get("target_drone_ids") != ids or job.get("idempotency_key") != request["idempotency_key"]:
                raise RuntimeError("Return observation changed operation identity or scope")
            (output / "latest.json").write_text(json.dumps(job, indent=2) + "\n")
            if job["state"] != last_phase:
                print(job["state"], flush=True)
                last_phase = job["state"]
            telemetry = client.get_json("/api/v1/fleet/telemetry")["telemetry"]
            for hw in ids:
                row = telemetry.get(hw, {})
                writer.writerow(dict(zip(FIELDS, (
                    int(time.time()*1000), job["state"], hw, row.get("position_lat"),
                    row.get("position_long"), row.get("position_alt"), row.get("flight_mode"),
                    row.get("is_armed"), row.get("landed_state"), row.get("global_position_timestamp_ms"),
                    row.get("yaw"), row.get("smart_swarm_active"), row.get("last_control_command_id"),
                ))))
            stream.flush()
            if job["state"] not in {"returning", "landing", "fallback"}:
                if job["state"] != "completed" or set(job.get("landed_hw_ids", [])) != set(ids):
                    raise RuntimeError("Return did not complete: " + str(job.get("message", job["state"])))
                issued = [(step["mission_type"], step["target_drone_ids"]) for step in job["commands"]]
                land = (Mission.LAND.value, ids)
                if issued not in [[land], [(Mission.PRECISION_MOVE.value, [leader]), land]]:
                    raise RuntimeError("Unexpected commands or recipients during formation return")
                # Command callbacks can beat the next ordinary telemetry poll.
                if any(telemetry.get(hw, {}).get("is_armed") is not False
                       or telemetry.get(hw, {}).get("landed_state") != 1 for hw in ids):
                    time.sleep(0.25)
                    continue
                errors = _touchdown_errors(preview, members, telemetry)
                result = {"passed": True, "return_id": job["return_id"], "targets": ids,
                          "touchdown_error_m": errors, "final": job,
                          "position_evidence": "PX4 estimates; independent simulator truth is a separate receipt"}
                (output / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
                return result
            time.sleep(0.25)
    raise RuntimeError("Return observation deadline expired; inspect the saved receipt before another action")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gcs-url", default="http://127.0.0.1:5030")
    parser.add_argument("--drone-ids", required=True, help="Exact airborne cluster hardware IDs, comma separated")
    parser.add_argument("--api-token-file", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--timeout", type=float, help="Override the reviewed duration plus fallback observation time")
    args = parser.parse_args()
    if args.timeout is not None and not 0 < args.timeout < float("inf"):
        parser.error("--timeout must be positive")
    client = ValidationApiClient(args.gcs_url, bearer_token_file=args.api_token_file)
    ids = list(map(str, parse_csv_drone_ids(args.drone_ids)))
    try:
        monitor_return(client, ids, args.output_dir, timeout=args.timeout)
    except (RuntimeError, ValueError, KeyError) as exc:
        args.output_dir.mkdir(parents=True, exist_ok=True)
        (args.output_dir / "failed.json").write_text(json.dumps({"passed": False, "error": str(exc)}, indent=2) + "\n")
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
