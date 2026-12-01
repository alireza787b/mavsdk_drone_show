"""Portable authored Swarm Trajectory resource tests."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4
from zipfile import ZipFile

import pytest

from src.project_data import bundles

from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.contracts import RevisionConflict, canonical_bytes
from src.project_data.service import ProjectService
from src.project_data.swarm_trajectory_resources import RouteNameConflict, save_swarm_trajectory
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


def test_named_route_revision_races_and_workspace_generation(storage, tmp_path):
    catalog, assets, first = storage
    second_catalog = ProjectCatalog(tmp_path / "projects.sqlite3")
    second = ProjectService(second_catalog, assets)
    resource_a, resource_b = str(uuid4()), str(uuid4())

    def race(ids, expected_revision, name=None):
        barrier = Barrier(2, timeout=5)

        def write(service_and_id):
            service, resource_id = service_and_id
            barrier.wait()
            try:
                saved = save_swarm_trajectory(
                    service, "project-a", _payload(name=name or resource_id), resource_id=resource_id,
                    expected_revision=expected_revision,
                    expected_workspace_generation=1, actor="editor",
                )
            except RouteNameConflict:
                return "duplicate name"
            except RevisionConflict:
                return None
            return saved["revision"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(write, zip((first, second), ids)))

    try:
        assert race((resource_a, resource_b), None) == [1, 1]
        assert race((resource_a, resource_b), 1) == [2, 2]
        same_name = race((str(uuid4()), str(uuid4())), None, name=" Shared review ")
        assert same_name.count(1) == 1 and same_name.count("duplicate name") == 1
        same_route = race((resource_a, resource_a), 2)
        assert same_route.count(3) == 1 and same_route.count(None) == 1
        catalog.create_project("Other", project_id="project-b")
        with catalog._transaction():
            _select(catalog._db, "project-b", "test")
            _select(catalog._db, "project-a", "test")
        with pytest.raises(RevisionConflict):
            save_swarm_trajectory(second, "project-a", _payload(), resource_id=resource_b, expected_revision=2,
                                  expected_workspace_generation=1, actor="editor")
        assert first.get_resource("project-a", "swarm-trajectory", resource_id=resource_b)["revision"] == 2
    finally:
        second_catalog.close()


def test_existing_route_can_be_edited_at_the_catalog_limit(storage, monkeypatch):
    _, _, service = storage
    service.save_resource("project-a", "fleet-plan", {"fleet": [], "swarm": [], "origin": None},
                          actor="editor", expected_revision=None)
    monkeypatch.setattr(bundles, "MAX_RESOURCES", 2)
    kwargs = {"expected_workspace_generation": 1, "actor": "editor"}
    save_swarm_trajectory(service, "project-a", _payload(), expected_revision=None, **kwargs)
    with pytest.raises(ValueError, match="at most"):
        save_swarm_trajectory(service, "project-a", _payload(name="Another"), resource_id=str(uuid4()), expected_revision=None,
                              **kwargs)
    assert save_swarm_trajectory(service, "project-a", _payload(), expected_revision=1, **kwargs)["revision"] == 2


def test_combined_manifest_limit_rolls_back_route_and_keeps_project_portable(storage, tmp_path):
    catalog, _, service = storage
    kwargs = {"expected_workspace_generation": 1, "actor": "editor"}
    large = _payload()
    point = large["route"]["waypoints"][1]
    large["route"]["waypoints"] = [dict(point, timeFromStart=float(i)) for i in range(8000)]
    payload_size = len(canonical_bytes(large))
    assert bundles.MAX_MANIFEST_BYTES // 2 < payload_size < bundles.MAX_MANIFEST_BYTES
    save_swarm_trajectory(service, "project-a", large, expected_revision=None, **kwargs)
    second_id = str(uuid4())
    before = catalog.pending_events()
    with pytest.raises(bundles.BundleError, match="manifest exceeds"):
        save_swarm_trajectory(service, "project-a", large | {"name": "Another"}, resource_id=second_id,
                              expected_revision=None, **kwargs)
    assert catalog.pending_events() == before
    assert service.get_resource("project-a", "swarm-trajectory", resource_id=second_id) is None
    backup = tmp_path / "within-limit.zip"
    bundles.export_project(service, "project-a", backup)
    assert bundles.verify_project_bundle(backup)["head_count"] == 1

    # An older writer could persist two large heads without checking aggregate size.
    envelope = service.get_resource("project-a", "swarm-trajectory")["payload"]
    catalog.save_revision("project-a", "swarm-trajectory", envelope, resource_id=second_id,
                          expected_revision=None, **kwargs)
    save_swarm_trajectory(service, "project-a", _payload(), resource_id=second_id, expected_revision=1, **kwargs)
    # The legacy writer also created a duplicate label. Updating either existing
    # identity in place keeps its label. Case-distinct labels are allowed.
    save_swarm_trajectory(service, "project-a", _payload(name="training route"), resource_id=str(uuid4()),
                          expected_revision=None, **kwargs)
    repaired = tmp_path / "repaired.zip"
    bundles.export_project(service, "project-a", repaired)
    assert bundles.verify_project_bundle(repaired)["head_count"] == 3


def test_capacity_matches_writer_at_the_object_size_boundary(storage, tmp_path, monkeypatch):
    _, assets, service = storage
    kwargs = {"expected_workspace_generation": 1, "actor": "editor"}
    source = assets.put(b"x" * 1234)
    source_ref = {"name": "original", "sha256": source.sha256, "size_bytes": source.size_bytes}
    save_swarm_trajectory(service, "project-a", _payload(source=source_ref), expected_revision=None,
                          asset_digests=(source.sha256,), **kwargs)
    route_id = str(uuid4())
    draft = _payload(name="Evening walk – soirée")
    with monkeypatch.context() as normal_save:
        def unexpected(*_args):
            pytest.fail("A small independent route edit read an existing route's object")
        normal_save.setattr(assets, "size", unexpected)
        normal_save.setattr(assets, "open", unexpected)
        save_swarm_trajectory(service, "project-a", draft, resource_id=route_id, expected_revision=None, **kwargs)
    backup = tmp_path / "exact.zip"
    bundles.export_project(service, "project-a", backup)
    with ZipFile(backup) as archive:
        manifest_size = archive.getinfo("manifest.json").file_size
    monkeypatch.setattr(bundles, "MAX_MANIFEST_BYTES", manifest_size)
    # Head/revision digits and digests retain the same encoded widths.
    assert save_swarm_trajectory(service, "project-a", draft, resource_id=route_id,
                                 expected_revision=1, **kwargs)["revision"] == 2
    monkeypatch.setattr(bundles, "MAX_MANIFEST_BYTES", manifest_size - 1)
    with pytest.raises(bundles.BundleError, match="manifest exceeds"):
        save_swarm_trajectory(service, "project-a", draft, resource_id=route_id, expected_revision=2, **kwargs)
