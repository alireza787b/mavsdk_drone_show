from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api_routes.enrollment_project import review_definition, save_enrolled_definition
from schemas import FleetCandidateState
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.service import ProjectService
from src.project_data.workspace import choose_workspace, read_workspace


@pytest.fixture
def setup(tmp_path):
    with closing(ProjectCatalog(tmp_path / "project.sqlite3")) as catalog:
        service = ProjectService(catalog, AssetStore(tmp_path / "assets"))
        project = catalog.create_project("Station")["project_id"]
        row = {"hw_id": 2, "pos_id": 2, "ip": "127.0.1.2", "mavlink_port": 14550,
               "extensions": {"school_team": "North"}}
        service.save_configuration(project, [row], [], None, expected_revision=None, actor="pilot", schema_version=2)
        choose_workspace(service, project, expected_tag=read_workspace(catalog)["etag"], candidate_etag=None, actor="pilot")
        installed = {"hw_id":"6", "pos_id":"6", "ip":"127.0.1.6", "mavlink_port":"14560", "serial_port":"COM7", "baudrate":"115200"}
        deps = SimpleNamespace(get_project_service=lambda create:service, project_mode="sitl", load_config=lambda:[installed])
        candidate = SimpleNamespace(runtime_mode="sitl", hw_id="6", node_uuid="synthetic", candidate_id="six",
            registration_state=FleetCandidateState.ACCEPTED, replacement_target_pos_id="6", replacement_target_hw_id=None)
        yield deps, candidate, installed, service, project


def test_enrolled_aircraft_can_finish_link_once_in_current_project(setup):
    deps, candidate, installed, service, project = setup
    review = review_definition(deps, candidate)
    assert review["state"] == "missing"
    assert save_enrolled_definition(deps, candidate, review["review"], "pilot")["definition"]["mavlink_port"] == 14560
    snapshot = service.get_resource(project, "fleet-plan")
    assert snapshot["payload"]["data"]["fleet"][0]["extensions"] == {"school_team":"North"}
    assert snapshot["revision"] == 2
    review = review_definition(deps, candidate)
    assert save_enrolled_definition(deps, candidate, review["review"], "pilot")["state"] == "defined"
    assert service.get_resource(project, "fleet-plan")["revision"] == 2


def test_stale_or_conflicting_link_preserves_project(setup):
    deps, candidate, installed, service, project = setup
    token = review_definition(deps, candidate)["review"]
    for change in [{"ip":"127.0.1.2"}, {"pos_id":"2"}]:
        original = dict(installed)
        installed.update(change)
        with pytest.raises(HTTPException) as exc:
            save_enrolled_definition(deps,candidate,token,"pilot")
        assert exc.value.status_code == 409
        installed.update(original)
    candidate.runtime_mode = "real"
    with pytest.raises(HTTPException):
        save_enrolled_definition(deps,candidate,token,"pilot")
    assert service.get_resource(project,"fleet-plan")["revision"] == 1


def test_linking_planned_aircraft_preserves_its_settings(setup):
    deps, candidate, installed, service, project = setup
    candidate.hw_id = "2"
    review = review_definition(deps,candidate)
    assert review["definition"]["extensions"]["school_team"] == "North"
    save_enrolled_definition(deps,candidate,review["review"],"pilot")
    assert service.get_resource(project,"fleet-plan")["revision"] == 1


def test_failed_station_write_keeps_previous_fleet_and_propagates(tmp_path, monkeypatch):
    import config
    station = tmp_path / "config.json"
    config.save_config([{"hw_id":1}], str(station))
    def fail(*args):
        raise OSError("full")
    monkeypatch.setattr(config.os, "replace", fail)
    with pytest.raises(OSError, match="full"):
        config.save_config([], str(station))
    assert config.load_config(str(station)) == [{"hw_id":1}]
    assert list(tmp_path.iterdir()) == [station]
