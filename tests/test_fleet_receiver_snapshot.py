from contextlib import closing
import sqlite3

import pytest

from fleet_candidates import FleetCandidateRegistry
from schemas import FleetCandidateAcceptRequest, FleetCandidateAnnounceRequest
from src.project_data.active_station import ActiveStationStore, build_staged_database
from src.project_data.contracts import canonical_bytes


def test_receiver_review_holds_station_address_snapshot_until_release(tmp_path):
    database = tmp_path / "station.sqlite3"
    database.touch()
    build_staged_database(database, "real", [], [])
    station = ActiveStationStore(database, "real")
    registry = FleetCandidateRegistry(tmp_path / "candidates.json", tmp_path / "events.jsonl",
                                      station_store=station)

    def load_fleet():
        return station.read("fleet")

    def save_fleet(rows):
        station.write("fleet", rows)

    address = "192.0.2.101"
    candidate = registry.announce_candidate(
        FleetCandidateAnnounceRequest(node_uuid="companion-a", hw_id="101", runtime_mode="real",
                                      primary_control_ip=address),
        load_config=load_fleet,
    )
    registry.accept_candidate(
        candidate.candidate_id, FleetCandidateAcceptRequest(pos_id=1, mavlink_port=14550),
        load_config=load_fleet, save_config=save_fleet,
        validate_and_process_config=lambda rows: {"updated_config": rows},
    )

    changed_address = "192.0.2.102"
    updated = canonical_bytes([{**load_fleet()[0], "ip": changed_address}]).decode("utf-8")
    with closing(sqlite3.connect(database, isolation_level=None, timeout=0)) as writer:
        with registry.enrolled_receiver("101", runtime_mode="real", load_config=load_fleet) as (_, row):
            assert row["ip"] == address
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE configuration SET payload=? WHERE domain='fleet'", (updated,))
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                writer.execute("COMMIT")
            assert load_fleet()[0]["ip"] == address
        writer.execute("COMMIT")

    with registry.enrolled_receiver("101", runtime_mode="real", load_config=load_fleet) as (_, row):
        assert row["ip"] == changed_address
