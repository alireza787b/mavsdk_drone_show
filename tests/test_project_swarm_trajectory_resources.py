"""Portable authored Swarm Trajectory resource tests."""

import pytest

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict
from src.project_data.service import ProjectService
from src.project_data.swarm_trajectory_resources import save_swarm_trajectory
from src.project_data.swarm_trajectory_schema import validate_swarm_trajectory_payload
from src.project_data.workspace import _select


def _payload(**changes):
    payload = {
        "name": "Training route",
        "route": {
            "format": "planner-v1",
            "waypoints": [
                {"latitude": 35, "longitude": 51, "altitude": 100, "timeFromStart": 0,
                 "name": "launch", "futureField": {"kept": True}},
                {"latitude": 35.0001, "longitude": 51.0002, "altitude": 102, "timeFromStart": 2},
            ],
        },
        "layout": None,
        "source": None,
        "outputs": {"processed": [], "plots": [], "session": None},
        "summary": {"waypoint_count": 2},
    }
    payload.update(changes)
    return payload


@pytest.fixture
def storage(tmp_path):
    catalog = ProjectCatalog(tmp_path / "projects.sqlite3")
    assets = AssetStore(tmp_path / "assets")
    catalog.create_project("Portable route", project_id="project-a")
    with catalog._transaction():
        _select(catalog._db, "project-a", "test")
    yield catalog, assets, ProjectService(catalog, assets)
    catalog.close()


def test_route_contract_preserves_future_waypoint_fields_and_normalizes_numbers():
    result = validate_swarm_trajectory_payload(_payload())
    first = result["route"]["waypoints"][0]
    assert first["latitude"] == 35.0
    assert first["timeFromStart"] == 0.0
    assert first["futureField"] == {"kept": True}


def test_route_contract_accepts_legacy_time_alias_without_losing_route_fields():
    payload = _payload()
    del payload["route"]["waypoints"][0]["timeFromStart"]
    payload["route"]["waypoints"][0]["time"] = 0
    assert validate_swarm_trajectory_payload(payload)["route"]["waypoints"][0]["timeFromStart"] == 0.0


@pytest.mark.parametrize("route", [
    {"format": "planner-v1", "waypoints": []},
    {"format": "planner-v1", "waypoints": [
        {"latitude": 0, "longitude": 0, "altitude": 10**400, "timeFromStart": 0},
    ]},
    {"format": "planner-v1", "waypoints": [
        {"latitude": 0, "longitude": 0, "altitude": 10, "timeFromStart": 2},
        {"latitude": 0, "longitude": 0, "altitude": 10, "timeFromStart": 1},
    ]},
    {"format": "planner-v1", "waypoints": [
        {"latitude": 91, "longitude": 0, "altitude": 10, "timeFromStart": 0},
    ]},
])
def test_route_contract_rejects_missing_or_unsafe_waypoints(route):
    with pytest.raises(ValueError):
        validate_swarm_trajectory_payload(_payload(route=route))


def test_project_service_round_trips_source_and_generated_artifacts(storage):
    catalog, assets, service = storage
    source = assets.put(b"latitude,longitude,altitude\n35,51,100\n")
    processed = assets.put(b"processed route")
    payload = _payload(
        source={"name": "route.csv", "sha256": source.sha256, "size_bytes": source.size_bytes},
        outputs={
            "processed": [{"name": "leader.csv", "sha256": processed.sha256, "size_bytes": processed.size_bytes}],
            "plots": [], "session": None,
        },
    )
    saved = save_swarm_trajectory(
        service, "project-a", payload, expected_revision=None,
        expected_workspace_generation=1, actor="operator-a",
        asset_digests=(source.sha256, processed.sha256),
    )
    assert saved["domain"] == "swarm-trajectory"
    assert service.get_resource("project-a", "swarm-trajectory")["payload"]["data"] == validate_swarm_trajectory_payload(payload)
    assert catalog.audit("project-a")[0]["domain"] == "swarm-trajectory"


def test_direct_save_requires_reviewed_project_generation(storage):
    _, _, service = storage
    with pytest.raises(RevisionConflict):
        service.save_resource("project-a", "swarm-trajectory", _payload(), expected_revision=None, actor="operator")
    assert service.get_resource("project-a", "swarm-trajectory") is None
