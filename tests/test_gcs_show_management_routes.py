import time
import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api_routes.show_management import create_show_management_router
from functions.drone_show_metrics import DroneShowMetrics
from process_formation import run_formation_process
from show_management import generate_custom_show_preview, inspect_custom_show_csv, resolve_show_plot_path
from src.project_data.assets import AssetStore
from src.project_data.catalog import ProjectCatalog
from src.project_data.service import ProjectService
from src.project_data.workspace import choose_workspace, read_workspace
from src.params import Params


class _DummyMetricsEngine:
    def __init__(self, processed_dir):
        self.processed_dir = processed_dir

    def calculate_comprehensive_metrics(self):
        return {"basic_metrics": {"drone_count": 1}}

    def save_metrics_to_file(self, *args, **kwargs):
        return None

    def load_drone_data(self):
        return True

    def calculate_safety_metrics(self):
        return {"safety_status": "SAFE", "collision_warnings_count": 0}


class _DummyCommandTracker:
    def __init__(self, commands=None):
        self.commands = commands or []

    async def get_active_commands(self):
        return [command for command in self.commands if command.get("phase") != "terminal"]

    async def get_recent(self, limit=50, status_filter=None, mission_filter=None):
        rows = self.commands
        if mission_filter:
            rows = [row for row in rows if row.get("mission_type") in mission_filter]
        return rows[:limit]


def _make_deps():
    return SimpleNamespace(
        BASE_DIR="/tmp/mds-show-tests",
        Params=SimpleNamespace(GIT_AUTO_PUSH=False),
        METRICS_AVAILABLE=True,
        DroneShowMetrics=_DummyMetricsEngine,
        skybrush_dir="/tmp/mds-show-tests/skybrush",
        processed_dir="/tmp/mds-show-tests/processed",
        plots_directory="/tmp/mds-show-tests/plots",
        shapes_dir="/tmp/mds-show-tests/shapes",
        allowed_file=lambda filename: filename.lower().endswith(".zip"),
        run_formation_process=lambda *args, **kwargs: {"success": True},
        clear_show_directories=lambda base_dir: None,
        git_operations=lambda base_dir, message: {"success": True, "message": "ok"},
        zip_directory=lambda source_dir, output_prefix: f"{output_prefix}.zip",
        log_system_event=lambda *args, **kwargs: None,
        log_system_warning=lambda *args, **kwargs: None,
        log_system_error=lambda *args, **kwargs: None,
        datetime=datetime,
        _inspect_custom_show_csv=None,
        _generate_custom_show_preview=None,
        _load_saved_metrics_if_current=lambda: None,
        _refresh_saved_show_metrics=lambda: {"basic_metrics": {"drone_count": 1}},
        get_command_tracker=lambda: _DummyCommandTracker(),
        load_config=lambda: [],
        telemetry_data_all_drones={},
    )


def test_show_management_router_registers_expected_routes():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_show_management_router(deps))

    routes = {route.path for route in app.routes}

    assert "/api/v1/shows/skybrush/import" in routes
    assert "/api/v1/shows/skybrush/archives/source" in routes
    assert "/api/v1/shows/skybrush/archives/raw" in routes
    assert "/api/v1/shows/skybrush/archives/processed" in routes
    assert "/api/v1/shows/skybrush" in routes
    assert "/api/v1/shows/skybrush/workspace" in routes
    assert "/api/v1/shows/operation/status" in routes
    assert "/api/v1/shows/custom" in routes
    assert "/api/v1/shows/custom/import" in routes
    assert "/api/v1/shows/custom/source" in routes
    assert "/api/v1/shows/skybrush/metrics" in routes
    assert "/api/v1/shows/skybrush/metrics/snapshot" in routes
    assert "/api/v1/shows/skybrush/safety-report" in routes
    assert "/api/v1/shows/skybrush/validation" in routes
    assert "/api/v1/shows/skybrush/deployments" in routes
    assert "/api/v1/shows/skybrush/plots" in routes
    assert "/api/v1/shows/skybrush/plots/{filename}" in routes
    assert "/api/v1/shows/custom/preview" in routes
    assert "/import-show" not in routes
    assert "/download-raw-show" not in routes
    assert "/download-processed-show" not in routes
    assert "/get-show-info" not in routes
    assert "/get-custom-show-info" not in routes
    assert "/import-custom-show" not in routes
    assert "/get-comprehensive-metrics" not in routes
    assert "/get-safety-report" not in routes
    assert "/validate-trajectory" not in routes
    assert "/deploy-show" not in routes
    assert "/get-show-plots" not in routes
    assert "/get-show-plots/{filename}" not in routes
    assert "/get-custom-show-image" not in routes
    source = app.openapi()["paths"]["/api/v1/shows/skybrush/archives/source"]["get"]
    assert source["responses"]["200"]["content"]["application/zip"]["schema"]["format"] == "binary"
    custom_source = app.openapi()["paths"]["/api/v1/shows/custom/source"]["get"]
    assert custom_source["responses"]["200"]["content"]["text/csv"]["schema"]["format"] == "binary"


def test_show_management_router_metrics_snapshot_does_not_refresh():
    deps = _make_deps()
    refresh_calls = []
    deps._load_saved_metrics_if_current = lambda: {"basic_metrics": {"drone_count": 2}}

    def fail_refresh(*args, **kwargs):
        refresh_calls.append((args, kwargs))
        raise AssertionError("snapshot route must not refresh metrics")

    deps._refresh_saved_show_metrics = fail_refresh
    app = FastAPI()
    app.include_router(create_show_management_router(deps))

    with TestClient(app) as client:
        response = client.get("/api/v1/shows/skybrush/metrics/snapshot")

    assert response.status_code == 200
    payload = response.json()
    assert payload["available"] is True
    assert payload["snapshot_only"] is True
    assert payload["cache_current"] is True
    assert payload["metrics"]["basic_metrics"]["drone_count"] == 2
    assert refresh_calls == []


def test_show_management_router_metrics_snapshot_reports_missing_cache_without_refresh():
    deps = _make_deps()
    refresh_calls = []
    deps._load_saved_metrics_if_current = lambda: None

    def fail_refresh(*args, **kwargs):
        refresh_calls.append((args, kwargs))
        raise AssertionError("snapshot route must not refresh metrics")

    deps._refresh_saved_show_metrics = fail_refresh
    app = FastAPI()
    app.include_router(create_show_management_router(deps))

    with TestClient(app) as client:
        response = client.get("/api/v1/shows/skybrush/metrics/snapshot")

    assert response.status_code == 200
    payload = response.json()
    assert payload["available"] is False
    assert payload["snapshot_only"] is True
    assert payload["cache_current"] is False
    assert "No current cached SkyBrush metrics snapshot" in payload["detail"]
    assert refresh_calls == []


def test_show_workspace_returns_empty_snapshot_without_imported_package():
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_show_management_router(deps))

    with TestClient(app) as client:
        response = client.get("/api/v1/shows/skybrush/workspace")

    assert response.status_code == 200
    payload = response.json()
    assert payload["package"]["available"] is False
    assert payload["plots"]["filenames"] == []


def test_show_operation_status_prefers_latest_active_command_and_normalizes_telemetry_age():
    now_ms = int(time.time() * 1000)
    command = {
        "command_id": "show-1",
        "mission_type": 1,
        "mission_name": "DRONE_SHOW_FROM_CSV",
        "target_drones": ["1", "2"],
        "phase": "in_progress",
        "status": "executing",
        "outcome": None,
        "updated_at": now_ms,
        "progress": {"stage": "executing", "label": "Show in progress", "completed": 0},
    }
    deps = _make_deps()
    deps.get_command_tracker = lambda: _DummyCommandTracker([command])
    deps.load_config = lambda: [{"hw_id": "1"}, {"hw_id": "2"}]
    deps.telemetry_data_all_drones = {
        "1": {"timestamp": time.time(), "state": "HOLD", "is_armed": True, "battery_remaining_percent": 87},
        "2": {"heartbeat_last_seen": now_ms - 1000, "state": "OFFBOARD", "is_armed": True, "battery_remaining_percent": 82},
    }
    app = FastAPI()
    app.include_router(create_show_management_router(deps))

    with TestClient(app) as client:
        response = client.get("/api/v1/shows/operation/status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["phase"] == "executing"
    assert payload["state"] == "active"
    assert payload["target_drone_ids"] == ["1", "2"]
    assert all(row["telemetry_fresh"] for row in payload["fleet"])


def test_show_management_router_get_show_info_uses_live_directory_after_router_creation(tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_show_management_router(deps))

    live_skybrush = tmp_path / "skybrush"
    live_skybrush.mkdir(parents=True, exist_ok=True)
    (live_skybrush / "Drone 1.csv").write_text(
        "t [ms],x [m],y [m],z [m],yaw [deg]\n0,0,0,0,0\n60000,1,1,5,0\n",
        encoding="utf-8",
    )
    deps.skybrush_dir = str(live_skybrush)

    with TestClient(app) as client:
        response = client.get("/api/v1/shows/skybrush")

    assert response.status_code == 200
    assert response.json()["drone_count"] == 1
    assert response.json()["max_altitude"] == 5.0


def test_show_management_router_get_custom_show_info_uses_live_directory_after_router_creation(tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_show_management_router(deps))

    live_shapes = tmp_path / "shapes"
    live_shapes.mkdir(parents=True, exist_ok=True)
    (live_shapes / "active.csv").write_text(
        "t,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode\n0,0,0,-0,0,0,0,0,0,0,0,70\n",
        encoding="utf-8",
    )
    (live_shapes / "trajectory_plot.png").write_bytes(b"png")
    deps.shapes_dir = str(live_shapes)

    with TestClient(app) as client:
        response = client.get("/api/v1/shows/custom")

    assert response.status_code == 200
    assert response.json()["exists"] is True
    assert response.json()["preview_exists"] is True
    assert response.json()["sha256"] == hashlib.sha256((live_shapes / "active.csv").read_bytes()).hexdigest()


def test_show_operation_filters_custom_and_skybrush_history_without_changing_fleet():
    deps = _make_deps()
    deps.load_config = lambda: [{"hw_id": "1"}, {"hw_id": "2"}]
    commands = [
        {"command_id": "skybrush", "mission_type": 1, "target_drones": ["1"], "phase": "terminal", "outcome": "completed"},
        {"command_id": "custom", "mission_type": 3, "target_drones": ["2"], "phase": "in_progress", "progress": {"stage": "executing"}},
    ]
    deps.get_command_tracker = lambda: _DummyCommandTracker(commands)
    app = FastAPI()
    app.include_router(create_show_management_router(deps))
    with TestClient(app) as client:
        custom = client.get("/api/v1/shows/operation/status?mission_type=3")
        normal = client.get("/api/v1/shows/operation/status?mission_type=1")
        invalid = client.get("/api/v1/shows/operation/status?mission_type=2")
    assert custom.status_code == normal.status_code == 200
    assert custom.json()["command_id"] == "custom"
    assert custom.json()["operation_target_ids"] == ["2"]
    assert normal.json()["command_id"] == "skybrush"
    assert len(custom.json()["fleet"]) == 2
    assert invalid.status_code == 422


def test_show_management_router_get_show_plot_uses_live_directory_after_router_creation(tmp_path):
    deps = _make_deps()
    app = FastAPI()
    app.include_router(create_show_management_router(deps))

    live_plots = tmp_path / "plots"
    live_plots.mkdir(parents=True, exist_ok=True)
    (live_plots / "combined_drone_paths.jpg").write_bytes(b"jpg")
    deps.plots_directory = str(live_plots)

    with TestClient(app) as client:
        response = client.get("/api/v1/shows/skybrush/plots/combined_drone_paths.jpg")

    assert response.status_code == 200
    assert response.content == b"jpg"


def test_resolve_show_plot_path_rejects_path_traversal(tmp_path):
    plots_dir = tmp_path / "plots"
    plots_dir.mkdir(parents=True, exist_ok=True)

    with pytest.raises(HTTPException) as exc_info:
        resolve_show_plot_path(str(plots_dir), "../secret.jpg")

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Plot image not found"


_SKYBRUSH = "/api/v1/shows/skybrush"
_SOURCE_CSV = (
    "Time [msec],x [m],y [m],z [m],Red,Green,Blue\n"
    "0,0,0,0,255,0,0\n600,0,0,1,255,0,0\n"
    "1200,1,1,1,255,0,0\n1800,1,1,0,255,0,0\n"
)


@pytest.fixture
def project_show_client(tmp_path):
    deps = _make_deps()
    deps.BASE_DIR = str(tmp_path / "legacy")
    deps.shapes_dir = str(tmp_path / "legacy" / "shapes")
    deps.skybrush_dir = str(tmp_path / "legacy" / "skybrush")
    deps.processed_dir = str(tmp_path / "legacy" / "processed")
    deps.plots_directory = str(tmp_path / "legacy" / "plots")
    deps.run_formation_process = run_formation_process
    deps.DroneShowMetrics = DroneShowMetrics
    deps._inspect_custom_show_csv = inspect_custom_show_csv
    deps._generate_custom_show_preview = generate_custom_show_preview
    deps.Params = Params
    deps.active_station_store = object
    catalog = ProjectCatalog(tmp_path / "data" / "projects.sqlite3")
    service = ProjectService(catalog, AssetStore(tmp_path / "data" / "assets"))
    deps.get_project_service = lambda: service

    app = FastAPI()

    @app.middleware("http")
    async def fixture_auth(request, call_next):
        request.state.mds_auth_context = {"role": request.headers.get("x-test-role", "admin"), "username": "test-admin"}
        return await call_next(request)

    app.include_router(create_show_management_router(deps))
    try:
        with TestClient(app) as client:
            yield client, deps, service
    finally:
        catalog.close()


def _select_show_project(service, name, pos_id=2):
    fleet = [{"hw_id": 7, "pos_id": pos_id, "ip": "192.0.2.7", "mavlink_port": 14557, "callsign": "Lead"}]
    configuration = {"schema_version": 1, "data": {"fleet": fleet, "swarm": [], "origin": None}}
    imported = service.import_snapshot(name, [{"domain": "fleet-plan", "payload": configuration, "assets": []}],
                                       actor="test-admin")
    project = imported["project"]
    state = choose_workspace(service, project["project_id"], expected_tag=read_workspace(service.catalog)["etag"],
                             candidate_etag=None, actor="test-admin")
    return {"project_id": project["project_id"], "expected_workspace_generation": state["generation"],
            "expected_revision": 0}


def test_project_show_routes_stage_preview_and_download_without_station_files(project_show_client, tmp_path):
    client, deps, service = project_show_client
    empty = client.get(f"{_SKYBRUSH}/workspace?view=design").json()
    assert empty["source"] == "project"
    assert empty["project_id"] is None and empty["show_revision"] is None
    assert empty["package"]["available"] is False

    cas = _select_show_project(service, "Day show")
    ready = client.get(f"{_SKYBRUSH}/workspace?view=design").json()
    assert ready["project_id"] == cas["project_id"]
    assert ready["workspace_generation"] == cas["expected_workspace_generation"]
    assert ready["show_revision"] is None

    archive = BytesIO()
    with ZipFile(archive, "w") as source:
        source.writestr("nested/Drone 2.csv", _SOURCE_CSV)
    files = {"file": ("Day show.zip", archive.getvalue(), "application/zip")}
    assert client.post(f"{_SKYBRUSH}/import", files=files).status_code == 428
    imported = client.post(f"{_SKYBRUSH}/import?view=design", files=files, data=cas)
    assert imported.status_code == 200, imported.text
    receipt = imported.json()
    assert receipt["files_processed"] == 1
    assert receipt["drones_configured"] == 0
    assert receipt["operational_adoption"] is False
    assert receipt["show_revision"] == 1
    assert not (tmp_path / "legacy").exists()

    design = client.get(f"{_SKYBRUSH}/workspace?view=design").json()
    assert design["package"]["filename"] == "Day show.zip"
    assert design["package"]["position_ids"] == ["2"]
    assert design["package"]["slots"] == [{"pos_id": 2, "hw_id": 7, "callsign": "Lead"}]
    assert design["metrics"]["available"] is True
    assert design["metrics"]["metrics"]["safety_metrics"]["min_distance_details"] is None
    params = {"view": "design", "project_id": cas["project_id"], "show_revision": receipt["show_revision"]}
    downloadable = client.get(f"{_SKYBRUSH}/archives/source", params=params)
    assert downloadable.content == archive.getvalue()
    assert downloadable.headers["content-type"] == "application/zip"
    denied = client.get(f"{_SKYBRUSH}/archives/source", params=params, headers={"x-test-role": "viewer"})
    assert denied.status_code == 403
    raw = client.get(f"{_SKYBRUSH}/archives/raw", params=params)
    with ZipFile(BytesIO(raw.content)) as result:
        assert result.namelist() == ["Drone 2.csv"]
        assert result.read("Drone 2.csv").decode() == _SOURCE_CSV
    processed = client.get(f"{_SKYBRUSH}/archives/processed", params=params)
    with ZipFile(BytesIO(processed.content)) as result:
        assert result.read("Drone 2.csv").startswith(b"idx,t,px,py,pz,")
    for filename in design["plots"]["variants"]["combined_drone_paths.jpg"].values():
        plot = client.get(f"{_SKYBRUSH}/plots/{filename}", params=params)
        assert plot.status_code == 200
        assert plot.content.startswith(b"\xff\xd8")
    assert client.get(f"{_SKYBRUSH}/plots/unknown.jpg", params=params).status_code == 404
    assert client.get(f"{_SKYBRUSH}/archives/source?view=design").status_code == 428

    bad = client.post(f"{_SKYBRUSH}/import", data={**cas, "expected_revision": 1},
                      files={"file": ("bad.zip", b"bad", "application/zip")})
    assert bad.status_code == 400
    assert client.get(f"{_SKYBRUSH}/archives/source", params=params).content == archive.getvalue()
    assert client.post(f"{_SKYBRUSH}/import", files=files, data=cas).status_code == 409

    station = client.get(f"{_SKYBRUSH}/workspace").json()
    assert station["source"] == "station"
    assert station["package"]["available"] is False
    assert station["plots"]["filenames"] == []
    assert client.get(f"{_SKYBRUSH}/workspace?view=design", headers={"x-test-role": "operator"}).status_code == 403

    for directory in (Path(deps.skybrush_dir), Path(deps.processed_dir)):
        directory.mkdir(parents=True)
        (directory / "Drone 23.csv").write_text(_SOURCE_CSV, encoding="utf-8")
    assert client.get(f"{_SKYBRUSH}/workspace").json()["package"]["position_ids"] == ["23"]
    assert client.get(f"{_SKYBRUSH}/workspace?view=design").json()["package"]["position_ids"] == ["2"]

    def select_other_project_during_processing(*_args, **_kwargs):
        _select_show_project(service, "Other show")
        return {"success": True}

    deps.run_formation_process = select_other_project_during_processing
    deps.METRICS_AVAILABLE = False
    superseded = client.post(f"{_SKYBRUSH}/import", files=files, data={**cas, "expected_revision": 1})
    assert superseded.status_code == 409
    assert "during processing" in superseded.json()["detail"]
    assert client.get(f"{_SKYBRUSH}/archives/source", params=params).status_code == 409
    assert client.post(f"{_SKYBRUSH}/import", files=files, data={**cas, "expected_revision": 1}).status_code == 409

    deps.active_station_store = lambda: None
    assert client.get(f"{_SKYBRUSH}/workspace?view=design").json()["source"] == "station"
    assert client.get(f"{_SKYBRUSH}/archives/raw", params=params).status_code == 409
    assert client.post(f"{_SKYBRUSH}/import", files=files, data=cas).status_code == 409
    assert client.get(f"{_SKYBRUSH}/workspace").json()["package"]["position_ids"] == ["23"]


def test_skybrush_station_install_routes_pin_files_and_rollback(project_show_client):
    from utils import zip_directory

    client, deps, service = project_show_client
    deps.zip_directory = zip_directory
    route = f"{_SKYBRUSH}/installation"
    cas = _select_show_project(service, "Station theatre")
    archive = BytesIO()
    with ZipFile(archive, "w") as package:
        package.writestr("source/Drone 2.csv", _SOURCE_CSV)
    saved = client.post(f"{_SKYBRUSH}/import", data=cas,
                        files={"file": ("Festival.zip", archive.getvalue(), "application/zip")})
    assert saved.status_code == 200, saved.text
    # Model an existing partial station and require explicit repair before replacing it.
    raw = Path(deps.skybrush_dir)
    raw.mkdir(parents=True)
    (raw / "Drone 8.csv").write_text(_SOURCE_CSV)
    assert client.get(route).status_code == 409
    (raw / "Drone 8.csv").unlink()

    def change(review, action):
        keys = ("project_id", "workspace_generation", "show_revision", "station_revision")
        return {"action": action, **{key: review[key] for key in keys}}

    assert client.get(route, headers={"x-test-role": "viewer"}).status_code == 403
    baseline = client.get(route)
    assert baseline.status_code == 200 and baseline.headers["cache-control"] == "no-store"
    reviewed = baseline.json()
    assert reviewed["station"] is None and reviewed["project"]["drone_count"] == 1
    install = change(reviewed, "install")
    assert client.post(route, json=install, headers={"x-test-role": "operator"}).status_code == 403
    assert client.post(route, json={**install, "workspace_generation": True}).status_code == 422
    receipt = client.post(route, json=install)
    assert receipt.status_code == 200, receipt.text
    assert receipt.json()["matches"] and receipt.json()["previous"] is None and receipt.json()["can_rollback"]
    assert client.post(route, json=install).status_code == 409

    workspace = client.get(f"{_SKYBRUSH}/workspace").json()
    assert workspace["package"]["position_ids"] == ["2"] and workspace["package"]["filename"] == "Festival.zip"
    pin = workspace["package"]["content_revision"]
    assert workspace["package"]["original_available"] and workspace["plots"]["revision"] == pin
    assert client.get(_SKYBRUSH).json()["duration_ms"] == 1800
    original = client.get(f"{_SKYBRUSH}/archives/source")
    assert original.content == archive.getvalue()
    assert client.get(f"{_SKYBRUSH}/archives/source", headers={"x-test-role": "operator"}).status_code == 403
    with ZipFile(BytesIO(client.get(f"{_SKYBRUSH}/archives/raw").content)) as download:
        assert download.read("Drone 2.csv").decode() == _SOURCE_CSV
    with ZipFile(BytesIO(client.get(f"{_SKYBRUSH}/archives/processed").content)) as download:
        assert download.read("Drone 2.csv").startswith(b"idx,t,px,py,pz,")
    plots = client.get(f"{_SKYBRUSH}/plots").json()
    assert plots["revision"] == pin
    url = f"{_SKYBRUSH}/plots/{plots['filenames'][0]}"
    assert client.get(url, params={"revision": "superseded"}).status_code == 409
    assert client.get(url, params={"revision": pin}).content.startswith(b"\xff\xd8")
    # A saved report stays readable even when the optional calculation engine is offline.
    deps.METRICS_AVAILABLE = False
    metrics = client.get(f"{_SKYBRUSH}/metrics/snapshot").json()
    assert metrics["available"] and metrics["metrics"]["basic_metrics"]["drone_count"] == 1
    assert client.get(f"{_SKYBRUSH}/metrics").json() == metrics["metrics"]

    reverted = client.post(route, json=change(receipt.json(), "rollback"))
    assert reverted.status_code == 200 and reverted.json()["station"] is None
    assert client.get(f"{_SKYBRUSH}/workspace").json()["package"]["available"] is False
    assert client.get(f"{_SKYBRUSH}/archives/source").status_code == 404
    assert client.get(url, params={"revision": pin}).status_code == 409
    for kind in ("raw", "processed"):
        assert client.get(f"{_SKYBRUSH}/archives/{kind}").status_code == 404
    assert client.get(f"{_SKYBRUSH}/metrics/snapshot").json()["available"] is False
    assert client.get(f"{_SKYBRUSH}/metrics").status_code == 404
    assert not list(raw.iterdir())
    deps.active_station_store = lambda: None
    assert client.get(route).status_code == 409


_CUSTOM_SHOW = "/api/v1/shows/custom"
_CUSTOM_CSV = (
    b"\xef\xbb\xbft,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode\r\n"
    b"10,3,4,-5,0,0,0,0,0,0,0,70\r\n"
    b"12,6,8,-5,3,4,0,0,0,0,0,70\r\n"
    b"14,3,4,-11,0,0,-2,0,0,0,0,70\r\n"
)


def test_custom_project_show_routes_guard_station_csv_and_serve_pinned_artifacts(project_show_client):
    client, deps, service = project_show_client
    design_url = f"{_CUSTOM_SHOW}?view=design"
    import_url = f"{_CUSTOM_SHOW}/import?view=design"
    empty = client.get(design_url).json()
    assert empty["source"] == "project" and empty["exists"] is False
    assert empty["project_id"] is None and empty["show_revision"] is None and empty["workspace_generation"] == 0
    assert client.get(_CUSTOM_SHOW).status_code == 404

    cas = _select_show_project(service, "Custom planning project")
    selected = client.get(design_url).json()
    assert selected["project_id"] == cas["project_id"] and selected["exists"] is False
    assert selected["workspace_generation"] == cas["expected_workspace_generation"]

    station_dir = Path(deps.shapes_dir)
    station_dir.mkdir(parents=True)
    active_csv = station_dir / "active.csv"
    active_csv.write_bytes(_CUSTOM_CSV.replace(b"14,3,4,-11", b"18,3,4,-15"))
    station_preview = station_dir / "trajectory_plot.png"
    station_preview.write_bytes(b"station preview")
    active_snapshot = {path.name: path.read_bytes() for path in station_dir.iterdir()}
    station_info = client.get(_CUSTOM_SHOW).json()
    assert station_info["filename"] == "active.csv" and station_info["duration_sec"] == 18

    files = {"file": ("Custom rehearsal path.csv", _CUSTOM_CSV, "text/csv")}
    assert client.post(f"{_CUSTOM_SHOW}/import", files=files, data=cas).status_code == 428
    assert client.post(import_url, files=files).status_code == 428
    assert client.post(import_url, files=files, data=cas, headers={"x-test-role": "operator"}).status_code == 403
    saved = client.post(import_url, files=files, data=cas)
    assert saved.status_code == 200, saved.text
    receipt = saved.json()
    assert receipt["source"] == "project" and receipt["show_revision"] == 1
    assert receipt["operational_adoption"] is False and "stored_as" not in receipt

    planned = client.get(design_url).json()
    assert planned["exists"] is True and planned["filename"] == "Custom rehearsal path.csv"
    assert planned["sha256"] == receipt["sha256"] == hashlib.sha256(_CUSTOM_CSV).hexdigest()
    assert planned["preview_themes"] == {"light": True, "dark": True}
    assert planned["path_count"] == 1 and planned["row_count"] == 3
    assert planned["elapsed_duration_sec"] == 4 and planned["duration_sec"] == 14
    assert planned["max_height_above_start_m"] == planned["max_distance_from_start_m"] == 6
    assert planned["max_speed_m_s"] == 5

    pins = {"view": "design", "project_id": cas["project_id"], "show_revision": 1}
    assert client.get(f"{_CUSTOM_SHOW}/source", params={"view": "design"}).status_code == 428
    assert client.get(f"{_CUSTOM_SHOW}/source", params=pins, headers={"x-test-role": "viewer"}).status_code == 403
    source = client.get(f"{_CUSTOM_SHOW}/source", params=pins)
    assert source.status_code == 200 and source.content == _CUSTOM_CSV
    assert source.headers["content-type"].startswith("text/csv")
    pictures = []
    for theme in ("light", "dark"):
        response = client.get(f"{_CUSTOM_SHOW}/preview", params={**pins, "theme": theme})
        assert response.status_code == 200 and response.headers["content-type"] == "image/png"
        assert response.content.startswith(b"\x89PNG\r\n\x1a\n")
        pictures.append(response.content)
    assert pictures[0] != pictures[1]
    assert client.post(f"{_CUSTOM_SHOW}/preview", params=pins).status_code == 409
    assert client.get(f"{_CUSTOM_SHOW}/preview").content == active_snapshot[station_preview.name]
    assert client.get(_CUSTOM_SHOW).json() == station_info
    assert {path.name: path.read_bytes() for path in station_dir.iterdir()} == active_snapshot

    bad = client.post(import_url, data={**cas, "expected_revision": 1},
                      files={"file": ("bad.csv", b"invalid\n", "text/csv")})
    assert bad.status_code == 400
    assert client.get(f"{_CUSTOM_SHOW}/source", params=pins).content == _CUSTOM_CSV
    assert client.post(import_url, files=files, data=cas).status_code == 409

    def select_other_project_during_render(points, preview_path):
        generate_custom_show_preview(points, preview_path)
        _select_show_project(service, "Other Custom Show project")

    deps._generate_custom_show_preview = select_other_project_during_render
    superseded = client.post(import_url, files=files, data={**cas, "expected_revision": 1})
    assert superseded.status_code == 409 and "during processing" in superseded.json()["detail"]
    assert client.get(f"{_CUSTOM_SHOW}/preview", params=pins).status_code == 409
    assert client.get(f"{_CUSTOM_SHOW}/source", params=pins).status_code == 409
    deps.active_station_store = lambda: None
    file_design = client.get(design_url).json()
    assert file_design["source"] == "station" and file_design["filename"] == "active.csv"
    assert client.get(f"{_CUSTOM_SHOW}/preview", params=pins).status_code == 409
    assert client.get(f"{_CUSTOM_SHOW}/source", params=pins).status_code == 409
    assert client.post(import_url, files=files, data=cas).status_code == 409
    assert client.get(f"{_CUSTOM_SHOW}/preview?view=design").content == active_snapshot[station_preview.name]
    assert {path.name: path.read_bytes() for path in station_dir.iterdir()} == active_snapshot


def test_reviewed_install_and_rollback_read_the_actual_station_copy(project_show_client):
    client, deps, service = project_show_client
    cas = _select_show_project(service, "Station copy")
    legacy = _CUSTOM_CSV.replace(b"14,3,4,-11", b"18,3,4,-15")
    original = Path(deps.shapes_dir) / "active.csv"
    original.parent.mkdir(parents=True)
    original.write_bytes(legacy)
    source = {"file": ("event.csv", _CUSTOM_CSV, "text/csv")}
    assert client.post(f"{_CUSTOM_SHOW}/import?view=design", files=source, data=cas).status_code == 200
    route = f"{_CUSTOM_SHOW}/installation"

    def request_for(review, action):
        return {key: review[key] for key in ("project_id", "workspace_generation", "show_revision", "station_revision")} | {"action": action}

    assert client.get(route, headers={"x-test-role": "viewer"}).status_code == 403
    review_response = client.get(route)
    assert review_response.status_code == 200 and review_response.headers["cache-control"] == "no-store"
    review = review_response.json()
    assert (review["project"]["duration_sec"], review["station"]["duration_sec"]) == (4, 8)
    install = request_for(review, "install")
    assert client.post(route, json=install, headers={"x-test-role": "operator"}).status_code == 403
    assert client.post(route, json={**install, "workspace_generation": True}).status_code == 422
    assert client.get(_CUSTOM_SHOW).json()["sha256"] == hashlib.sha256(legacy).hexdigest()

    response = client.post(route, json=install)
    assert response.status_code == 200, response.text
    applied = response.json()
    assert applied["matches"] and applied["can_rollback"] and applied["previous"] == review["station"]
    assert client.post(route, json=install).status_code == 409
    info = client.get(_CUSTOM_SHOW).json()
    assert info["sha256"] == hashlib.sha256(_CUSTOM_CSV).hexdigest()
    assert info["elapsed_duration_sec"] == 4 and info["preview_regeneration_available"] is False
    for theme in ("light", "dark"):
        preview = client.get(f"{_CUSTOM_SHOW}/preview", params={"theme": theme})
        planned = client.get(f"{_CUSTOM_SHOW}/preview", params={
            "view": "design", "project_id": review["project_id"], "show_revision": review["show_revision"], "theme": theme,
        })
        assert preview.status_code == planned.status_code == 200 and preview.content == planned.content
    assert client.post(f"{_CUSTOM_SHOW}/preview").status_code == 409

    restored = client.post(route, json=request_for(applied, "rollback"))
    assert restored.status_code == 200 and restored.json()["station"] == review["station"]
    assert client.get(_CUSTOM_SHOW).json()["sha256"] == hashlib.sha256(legacy).hexdigest()
    assert client.get(f"{_CUSTOM_SHOW}/preview").status_code == 404
    assert original.read_bytes() == legacy
    deps.active_station_store = lambda: None
    assert client.get(route).status_code == 409
    assert client.post(route, json=install).status_code == 409
    assert client.get(_CUSTOM_SHOW).status_code == 200


def test_station_review_waits_for_the_complete_legacy_preview_pair(project_show_client, monkeypatch):
    import os

    client, deps, service = project_show_client
    legacy = Path(deps.shapes_dir)
    legacy.mkdir(parents=True)
    (legacy / "active.csv").write_bytes(_CUSTOM_CSV)
    published_light, finish, review_started = Event(), Event(), Event()
    replace = os.replace

    def pause_after_light(source, destination):
        replace(source, destination)
        if Path(destination) == legacy / "trajectory_plot.png":
            published_light.set()
            assert finish.wait(10)

    def get_service():
        review_started.set()
        return service

    monkeypatch.setattr("show_management.os.replace", pause_after_light)
    route = f"{_CUSTOM_SHOW}/installation"
    with ThreadPoolExecutor(max_workers=2) as pool:
        refresh = pool.submit(client.post, f"{_CUSTOM_SHOW}/preview")
        try:
            assert published_light.wait(10)
            monkeypatch.setattr(deps, "get_project_service", get_service)
            in_flight = pool.submit(client.get, route)
            assert review_started.wait(10)
            with pytest.raises(TimeoutError):
                in_flight.result(timeout=0.15)
        finally:
            finish.set()
        assert refresh.result(timeout=10).status_code == 200
        reviewed = in_flight.result(timeout=10)
    latest = client.get(route)
    assert reviewed.status_code == latest.status_code == 200
    assert reviewed.json()["station_revision"] == latest.json()["station_revision"]


def test_custom_show_design_on_empty_file_station_returns_importable_state(project_show_client):
    client, deps, _ = project_show_client
    deps.active_station_store = lambda: None
    result = client.get(f"{_CUSTOM_SHOW}?view=design")
    assert result.status_code == 200
    assert result.json()["source"] == "station" and result.json()["exists"] is False
    assert client.get(_CUSTOM_SHOW).status_code == 404
    assert not Path(deps.shapes_dir).exists()

    response = client.post(f"{_CUSTOM_SHOW}/import?view=design",
                           files={"file": ("Local path.csv", _CUSTOM_CSV, "text/csv")})
    assert response.status_code == 200, response.text
    assert response.json()["stored_as"] == "active.csv"
    assert (Path(deps.shapes_dir) / "active.csv").read_bytes() == _CUSTOM_CSV


def test_show_processing_rejects_concurrent_requests_before_waypoint_parsing(project_show_client, monkeypatch):
    from project_custom_show import inspect_custom_show_path

    client, _, service = project_show_client
    cas = _select_show_project(service, "Custom concurrency project")
    import_url = f"{_CUSTOM_SHOW}/import?view=design"
    upload = {"file": ("Local path.csv", _CUSTOM_CSV, "text/csv")}
    entered, resume = Event(), Event()

    def paused_parser(*args, **kwargs):
        assert not entered.is_set(), "A concurrent import reached waypoint parsing"
        entered.set()
        assert resume.wait(10)
        return inspect_custom_show_path(*args, **kwargs)

    monkeypatch.setattr("project_custom_show.inspect_custom_show_path", paused_parser)
    with ThreadPoolExecutor(max_workers=1) as worker:
        in_flight = worker.submit(client.post, import_url, files=upload, data=cas)
        try:
            assert entered.wait(10)
            assert client.post(import_url, files=upload, data=cas).status_code == 429
            assert client.post(f"{_CUSTOM_SHOW}/preview").status_code == 429
            assert client.post(f"{_SKYBRUSH}/import", data=cas,
                               files={"file": ("other show.zip", b"zip", "application/zip")}).status_code == 429
            assert client.get(f"{_CUSTOM_SHOW}?view=design").json()["exists"] is False
        finally:
            resume.set()
        saved = in_flight.result(timeout=20)

    assert saved.status_code == 200, saved.text
    assert client.post(f"{_CUSTOM_SHOW}/preview").status_code == 404
