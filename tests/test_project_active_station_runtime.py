"""Exercise the GCS configuration facade and ordinary formation editor on SQLite."""
import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config
from api_routes.configuration import create_configuration_router
from api_routes.swarm import create_swarm_router
from formation_watch import FormationWatch, snapshot
from src.project_data.active_station import ActiveStationStore, build_staged_database


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "station.sqlite3"
    path.touch()
    build_staged_database(path, "sitl", [], [{"hw_id": 1, "follow": 0, "label": "A"}])
    selected = ActiveStationStore(path, "sitl")
    monkeypatch.setattr(config, "_ACTIVE_STATION", selected)
    monkeypatch.setattr(config, "SWARM_FILE_PATH", str(tmp_path / "swarm.json"))
    monkeypatch.setattr(config, "CONFIG_FILE_PATH", str(tmp_path / "config.json"))
    return selected


def test_legacy_paths_are_independent_in_sqlite_mode(store, monkeypatch):
    wakes = []
    monkeypatch.setattr("formation_watch.notify_formation_saved", lambda: wakes.append(True))
    config.save_config([{"hw_id": 2}], config.CONFIG_FILE_PATH)
    config.save_swarm([], config.SWARM_FILE_PATH)
    assert config.load_swarm(config.SWARM_FILE_PATH) == [] and not wakes
    assert config.load_config(config.CONFIG_FILE_PATH) == [{"hw_id": 2}]
    assert config.load_config() == []
    assert config.load_swarm()[0]["label"] == "A"
    config.save_config([{"hw_id": 8, "extra": {"group": "blue"}}])
    assert store.read("fleet") == config.load_config()
    assert config.load_config(config.CONFIG_FILE_PATH) == [{"hw_id": 2}]


def test_sqlite_backend_requires_prepared_database(tmp_path, monkeypatch):
    monkeypatch.setenv("MDS_ACTIVE_CONFIG_BACKEND", "sqlite")
    monkeypatch.setenv("MDS_DATA_ROOT", str(tmp_path))
    with pytest.raises(FileNotFoundError):
        config._open_active_station()
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setenv("MDS_ACTIVE_CONFIG_BACKEND", "other")
    with pytest.raises(ValueError, match="MDS_ACTIVE_CONFIG_BACKEND"):
        config._open_active_station()


@pytest.mark.parametrize("backend", ["files", "sqlite"])
def test_roster_put_uses_revision_of_the_rows_reviewed_by_the_editor(store, monkeypatch, backend):
    if backend == "files":
        monkeypatch.setattr(config, "_ACTIVE_STATION", None)
    original = [{"hw_id": 1, "pos_id": 1, "callsign": "North", "maintenance_tag": "N1"}]
    config.save_config(original)
    deps = SimpleNamespace(Params=config.Params, load_config=config.load_config, save_config=config.save_config,
                           validate_and_process_config=lambda rows, mode: {"updated_config": rows},
                           active_station_store=config.active_station_store, log_system_event=lambda *_: None,
                           log_system_error=lambda *_: None)
    app = FastAPI()
    app.include_router(create_configuration_router(deps))
    url = "/api/v1/config/fleet"
    with TestClient(app) as client:
        first = client.get(url)
        assert first.status_code == 200
        review = {"If-Match": first.headers["etag"]}
        newer = [{**original[0], "maintenance_tag": "N2"}]
        config.save_config(newer)
        draft = [{**original[0], "callsign": "West"}]
        assert client.put(url, json=draft, headers=review).status_code == 412
        assert config.load_config() == newer
        latest = client.get(url).headers["etag"]
        assert latest != review["If-Match"]
        assert client.put(url, json=draft, headers={"If-Match": "W/" + latest}).status_code == 412
        merged = [{**newer[0], "callsign": "West"}]
        assert client.put(url, json=merged, headers={"If-Match": latest}).status_code == 200
        assert config.load_config() == merged
        assert client.put(url, json=original).status_code == 200


def test_competing_patch_cannot_erase_newer_metadata(store):
    first = config.load_swarm()
    deps = SimpleNamespace(active_station_store=config.active_station_store, load_swarm=config.load_swarm,
                           save_swarm=config.save_swarm, log_system_event=lambda *_: None)
    app = FastAPI()
    app.include_router(create_swarm_router(deps))

    def racing_save(rows, *, expected):
        other = ActiveStationStore(store.path, store.mode)
        other.write("swarm", [{**first[0], "label": "B"}])
        config.save_swarm(rows, expected=expected)

    with TestClient(app) as client:
        original = client.get("/api/v1/config/swarm")
        url = "/api/v1/config/swarm/assignments/1"
        deps.save_swarm = racing_save
        assert client.patch(url, json={"offset_x": 3}).status_code == 409
        assert store.read("swarm") == [{**first[0], "label": "B"}]
        deps.save_swarm = config.save_swarm
        assert client.patch(url, json={"offset_x": 3}).status_code == 200
        response = client.get("/api/v1/config/swarm", headers={"If-None-Match": original.headers["etag"]})
        assert response.status_code == 200 and response.json()["assignments"][0]["label"] == "B"
        assert client.get("/api/v1/config/swarm", headers={"If-None-Match": response.headers["etag"]}).status_code == 304


@pytest.mark.asyncio
async def test_watch_receives_committed_database_revision_before_poll(store):
    watch = FormationWatch(config.load_swarm, interval=60)
    updated = [{"hw_id": 1, "follow": 0, "offset_x": 4}]
    want = snapshot(updated)["revision"]
    async with asyncio.timeout(3), watch.subscribe() as updates:
        initial = await updates.get()
        assert initial["revision"] != want
        config.save_swarm(updated)
        resource = await updates.get()
        while resource["revision"] != want:
            resource = await updates.get()
    assert ActiveStationStore(store.path, store.mode).read("swarm") == updated
