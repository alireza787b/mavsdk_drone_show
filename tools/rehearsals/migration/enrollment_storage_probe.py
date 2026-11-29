"""Start the real registry once in an isolated station software snapshot."""

import json
import os
from pathlib import Path
import sys


def main():
    software, backing, action, control_ip, mode = sys.argv[1:]
    software = Path(software)
    runtime = software / "runtime_data"
    assert os.statvfs(software).f_flag & os.ST_RDONLY
    assert not os.statvfs(runtime).f_flag & os.ST_RDONLY
    assert not (software / ".git").exists()
    assert runtime.samefile(backing)

    sys.path[:0] = [str(software / "gcs-server"), str(software)]
    from fleet_candidates import get_fleet_candidate_registry
    from schemas import FleetCandidateAcceptRequest, FleetCandidateAnnounceRequest

    registry = get_fleet_candidate_registry()
    assert registry.state_path == runtime / "fleet_candidates.json"
    assert registry.events_path == runtime / "fleet_candidate_events.jsonl"

    # Exercise registry enrollment without bringing up the GCS, aircraft or a
    # separate fleet configuration writer. This fixture represents its roster.
    fleet = [] if action == "seed" else [{"hw_id": 18, "pos_id": 18, "ip": control_ip}]

    def announce(hw_id, address):
        return registry.announce_candidate(
            FleetCandidateAnnounceRequest(
                runtime_mode=mode, node_uuid=f"rehearsal-node-{hw_id}",
                hw_id=hw_id, primary_control_ip=address,
            ),
            load_config=lambda: fleet,
        )

    if action == "seed":
        node = announce(18, "192.0.2.18")
        announce(18, "198.51.100.18")
        registry.accept_candidate(
            node.candidate_id,
            FleetCandidateAcceptRequest(pos_id=18, ip=control_ip, mavlink_port=14550),
            load_config=lambda: fleet,
            save_config=lambda updated: fleet.extend(updated),
            validate_and_process_config=lambda rows: {"updated_config": rows},
        )
        assert fleet[0]["ip"] == control_ip
    elif action == "append":
        announce(19, "192.0.2.19")
    else:
        assert action == "read"

    records = registry.list_candidates(load_config=lambda: fleet, include_inactive=True, runtime_mode=mode)
    print(json.dumps({record.candidate_id: record.model_dump(mode="json") for record in records}))


if __name__ == "__main__":
    main()
