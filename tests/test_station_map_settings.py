from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from api_errors import normalize_validation_errors
from api_routes.auth import create_auth_router
from api_routes.map_settings import MAP_SETTINGS_ROUTE, create_map_settings_router
from auth_runtime import MDSAuthMiddleware
from src.security.auth import AuthService, AuthSettings
from tools.dashboard_public_settings import LAYER, MAPTILER_KEY, MAPTILER_STYLE, PROVIDER, STYLE, TOKEN, read_public_settings


@pytest.fixture
def station_maps(tmp_path, monkeypatch):
    settings = tmp_path / "dashboard.env"
    settings.write_text("# Station\nREACT_APP_GCS_PORT=6010\nREACT_APP_MAPBOX_TOKEN=pk.retained\nOTHER=host-value\n")
    settings.chmod(0o600)
    monkeypatch.setenv("MDS_DASHBOARD_ENV_FILE", str(settings))
    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(tmp_path / "gcs.env"))
    monkeypatch.setenv("MDS_AUTH_ENABLED", "true")
    monkeypatch.setenv("MDS_API_AUTH_ENABLED", "false")
    monkeypatch.setenv("MDS_AUTH_CSRF_ENABLED", "true")
    monkeypatch.setenv("MDS_AUTH_SECURE_COOKIES", "false")
    for key in ("USERS", "SESSION_SECRET", "CSRF_SECRET"):
        monkeypatch.setenv(f"MDS_AUTH_{key}_FILE", str(tmp_path / key.lower()))
    monkeypatch.setenv("MDS_API_TOKENS_FILE", str(tmp_path / "api_tokens"))
    store = AuthService(AuthSettings.from_env()).store
    store.upsert_user("map-admin", password="test-password", role="admin")
    store.upsert_user("map-operator", password="test-password", role="operator")

    app = FastAPI()
    app.add_middleware(MDSAuthMiddleware)
    app.include_router(create_auth_router(None))
    app.include_router(create_map_settings_router())

    @app.exception_handler(RequestValidationError)
    async def validation_errors(_request: Request, error: RequestValidationError):
        return JSONResponse({"detail": normalize_validation_errors(error)}, status_code=422)

    with TestClient(app) as client:
        yield client, settings


def sign_in(client, name="map-admin"):
    login = client.post("/api/v1/auth/login", json={"username": name, "password": "test-password"})
    assert login.status_code == 200
    return {"X-MDS-CSRF-Token": login.json()["csrf_token"]}


def proposed(snapshot, **changes):
    return {
        "revision": snapshot["revision"], "provider": "mapbox", "default_layer": "osm", "mapbox_style": "streets-v12",
        "maptiler_style": "hybrid",
        **changes,
    }


def test_station_map_settings_require_authenticated_admin_and_csrf(station_maps, monkeypatch):
    client, settings = station_maps
    original = settings.read_bytes()
    assert client.get(MAP_SETTINGS_ROUTE).status_code == 401
    operator = sign_in(client, "map-operator")
    assert client.get(MAP_SETTINGS_ROUTE).status_code == 403
    assert client.put(MAP_SETTINGS_ROUTE, json=proposed({"revision": "0" * 64}), headers=operator).status_code == 403
    sign_in(client)
    current = client.get(MAP_SETTINGS_ROUTE)
    assert client.put(MAP_SETTINGS_ROUTE, json=proposed(current.json())).status_code == 403
    client.cookies.clear()
    monkeypatch.setenv("MDS_AUTH_ENABLED", "false")
    assert client.get(MAP_SETTINGS_ROUTE).status_code == 403
    assert settings.read_bytes() == original


def test_station_map_settings_preserve_bindings_and_file_metadata(station_maps):
    client, settings = station_maps
    headers = sign_in(client)
    before = settings.stat()
    current = client.get(MAP_SETTINGS_ROUTE)
    assert current.headers["Cache-Control"] == "no-store"
    assert current.json() == {"revision": current.json()["revision"], "provider": "auto", "default_layer": "esriSatellite",
                              "mapbox_style": "satellite-streets-v12", "maptiler_style": "hybrid", "token_configured": True,
                              "maptiler_key_configured": False, "writable": True}
    assert "pk.retained" not in current.text
    saved = client.put(MAP_SETTINGS_ROUTE, headers=headers, json=proposed(current.json()))
    assert saved.status_code == 200, saved.text
    assert saved.json() == client.get(MAP_SETTINGS_ROUTE).json()
    assert read_public_settings(settings) == {
        TOKEN: "pk.retained", PROVIDER: "mapbox", LAYER: "osm", STYLE: "streets-v12", "REACT_APP_GCS_PORT": "6010",
        MAPTILER_STYLE: "hybrid",
    }
    assert settings.read_text().startswith("# Station\nREACT_APP_GCS_PORT=6010\nREACT_APP_MAPBOX_TOKEN=pk.retained\nOTHER=host-value\n")
    after = settings.stat()
    assert (after.st_uid, after.st_gid, after.st_mode) == (before.st_uid, before.st_gid, before.st_mode)

    cleared = client.put(MAP_SETTINGS_ROUTE, headers=headers, json=proposed(saved.json(), mapbox_token=""))
    assert cleared.status_code == 200
    assert not cleared.json()["token_configured"] and read_public_settings(settings)[TOKEN] == ""
    no_op = client.put(MAP_SETTINGS_ROUTE, headers=headers, json=proposed(cleared.json(), mapbox_token=""))
    assert no_op.json()["revision"] == cleared.json()["revision"]


def test_maptiler_configuration_keeps_mapbox_and_only_exposes_public_keys(station_maps):
    client, settings = station_maps
    headers = sign_in(client)
    current = client.get(MAP_SETTINGS_ROUTE).json()
    saved = client.put(MAP_SETTINGS_ROUTE, headers=headers,
                       json=proposed(current, provider="maptiler", maptiler_key="PublicFixture123", maptiler_style="outdoor-v2"))
    assert saved.status_code == 200 and saved.json()["maptiler_key_configured"] and saved.json()["token_configured"]
    assert "PublicFixture123" not in saved.text
    assert read_public_settings(settings)[MAPTILER_KEY] == "PublicFixture123"
    assert read_public_settings(settings)[TOKEN] == "pk.retained"
    invalid = client.put(MAP_SETTINGS_ROUTE, headers=headers,
                         json=proposed(saved.json(), maptiler_key="PublicFixture123_privatepart"))
    assert invalid.status_code == 422 and "privatepart" not in invalid.text
    assert read_public_settings(settings)[MAPTILER_KEY] == "PublicFixture123"


def test_station_map_settings_redact_tokens_and_reject_stale_writes(station_maps):
    client, settings = station_maps
    headers = sign_in(client)
    current = client.get(MAP_SETTINGS_ROUTE).json()
    for updates in ({"mapbox_token": "sk.secret-input"}, {"sk.secret-input": "arbitrary"}, {"provider": "sk.secret-input"}):
        rejected = client.put(MAP_SETTINGS_ROUTE, headers=headers, json=proposed(current, **updates))
        assert rejected.status_code == 422 and "sk.secret-input" not in rejected.text
    with settings.open("a") as fixture:
        fixture.write("REACT_APP_DRONE_PORT=7700\n")
    before = settings.read_bytes()
    assert client.put(MAP_SETTINGS_ROUTE, headers=headers, json=proposed(current)).status_code == 409
    assert settings.read_bytes() == before


def test_station_map_settings_only_one_concurrent_writer_matches(station_maps):
    client, _ = station_maps
    headers = sign_in(client)
    current = client.get(MAP_SETTINGS_ROUTE).json()

    def update(layer):
        return client.put(MAP_SETTINGS_ROUTE, headers=headers, json=proposed(current, default_layer=layer))

    with ThreadPoolExecutor(max_workers=2) as workers:
        attempts = list(workers.map(update, ["osm", "openTopoMap"]))
    assert sorted(result.status_code for result in attempts) == [200, 409]
    assert client.get(MAP_SETTINGS_ROUTE).json() == next(result.json() for result in attempts if result.is_success)


def test_station_map_settings_do_not_replace_read_only_or_redirected_bindings(station_maps, monkeypatch):
    client, settings = station_maps
    headers = sign_in(client)
    original = settings.read_bytes()
    settings.chmod(0o400)
    current = client.get(MAP_SETTINGS_ROUTE).json()
    assert not current["writable"]
    assert client.put(MAP_SETTINGS_ROUTE, headers=headers, json=proposed(current)).status_code == 409

    linked = settings.parent / "linked.env"
    linked.symlink_to(settings)
    monkeypatch.setenv("MDS_DASHBOARD_ENV_FILE", str(linked))
    assert not client.get(MAP_SETTINGS_ROUTE).json()["writable"]
    assert client.put(MAP_SETTINGS_ROUTE, headers=headers, json=proposed(current)).status_code == 409

    monkeypatch.setenv("MDS_GCS_SYSTEM_CONFIG", str(settings))
    assert client.get(MAP_SETTINGS_ROUTE).status_code == 409
    assert linked.is_symlink() and settings.read_bytes() == original
