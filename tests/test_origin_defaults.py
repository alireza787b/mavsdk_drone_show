import json

import pytest

import config
import origin
from src.project_data.active_station import ActiveStationStore, build_staged_database


def test_load_origin_uses_packaged_sitl_default_when_runtime_missing(tmp_path, monkeypatch):
    runtime_origin = tmp_path / 'origin.json'
    default_origin = tmp_path / 'origin.sitl.default.json'
    default_origin.write_text(
        json.dumps(
            {
                'lat': 35.1,
                'lon': 51.2,
                'alt': 1278.0,
                'alt_source': 'sitl_default',
                'version': 2,
            }
        ),
        encoding='utf-8',
    )

    monkeypatch.setattr(origin, 'origin_file_path', str(runtime_origin))
    monkeypatch.setattr(origin, 'sitl_default_origin_file_path', str(default_origin))
    monkeypatch.setattr(origin.Params, 'sim_mode', True, raising=False)

    loaded = origin.load_origin()

    assert loaded['lat'] == 35.1
    assert loaded['lon'] == 51.2
    assert loaded['alt'] == 1278.0
    assert loaded['alt_source'] == 'sitl_default'
    assert not runtime_origin.exists()


def test_load_origin_prefers_runtime_origin_over_packaged_default(tmp_path, monkeypatch):
    runtime_origin = tmp_path / 'origin.json'
    default_origin = tmp_path / 'origin.sitl.default.json'

    runtime_origin.write_text(
        json.dumps(
            {
                'lat': 36.0,
                'lon': 52.0,
                'alt': 1300.0,
                'alt_source': 'manual',
                'timestamp': '2026-03-26T00:00:00',
                'version': 2,
            }
        ),
        encoding='utf-8',
    )
    default_origin.write_text(
        json.dumps({'lat': 35.1, 'lon': 51.2, 'alt': 1278.0, 'version': 2}),
        encoding='utf-8',
    )

    monkeypatch.setattr(origin, 'origin_file_path', str(runtime_origin))
    monkeypatch.setattr(origin, 'sitl_default_origin_file_path', str(default_origin))
    monkeypatch.setattr(origin.Params, 'sim_mode', True, raising=False)

    loaded = origin.load_origin()

    assert loaded['lat'] == 36.0
    assert loaded['lon'] == 52.0
    assert loaded['alt'] == 1300.0
    assert loaded['alt_source'] == 'manual'
    assert loaded['timestamp'] == '2026-03-26T00:00:00'


@pytest.mark.parametrize(
    "invalid",
    [
        {"lat": float("nan"), "lon": 0.0, "alt": 0.0},
        {"lat": 91.0, "lon": 0.0, "alt": 0.0},
        {"lat": 0.0, "lon": float("inf"), "alt": 0.0},
        {"lat": 0.0, "lon": 0.0, "alt": float("-inf")},
    ],
)
def test_save_origin_rejects_invalid_values_without_writing(tmp_path, monkeypatch, invalid):
    runtime_origin = tmp_path / "origin.json"
    monkeypatch.setattr(origin, "origin_file_path", str(runtime_origin))

    with pytest.raises(ValueError):
        origin.save_origin(invalid)

    assert not runtime_origin.exists()


def test_native_file_conversion_and_edits_preserve_site_metadata(tmp_path, monkeypatch):
    path = tmp_path / "origin.json"
    monkeypatch.setattr(config, "_ACTIVE_STATION", None)
    monkeypatch.setattr(origin, "origin_file_path", str(path))
    extras = {"survey": {"sheets": [4, "B"]}, "notes": "École"}
    path.write_text(json.dumps({"version": 1, "lat": "46", "lon": "5", **extras}))
    loaded = origin.load_origin()
    converted = json.loads(path.read_text())
    assert converted == {**extras, **loaded}
    assert loaded["version"] == 2 and loaded["lat"] == 46 and loaded["alt"] == 0

    origin.save_origin({"lat": 47, "lon": 6, "alt": 5, "alt_source": "drone",
                        "reference_hw_id": "18", "reference_pos_id": 3})
    assert json.loads(path.read_text())["reference_hw_id"] == "18"
    origin.save_origin({"lat": 48, "lon": 7, "alt": 6})
    assert json.loads(path.read_text()) == {**extras, **origin.load_origin()}
    assert origin.load_origin()["lat"] == 48 and "reference_hw_id" not in origin.load_origin()


@pytest.mark.parametrize("damaged", [b'{"lat":', b'\xff', b'[]'])
def test_explicit_file_save_repairs_malformed_document(tmp_path, monkeypatch, damaged):
    path = tmp_path / "origin.json"
    monkeypatch.setattr(config, "_ACTIVE_STATION", None)
    monkeypatch.setattr(origin, "origin_file_path", str(path))
    path.write_bytes(damaged)
    origin.save_origin({"lat": 0, "lon": 0, "alt": 2})
    assert json.loads(path.read_bytes()) == origin.load_origin()
    assert origin.load_origin()["alt"] == 2


def test_delayed_file_conversion_preserves_newer_operator_save(tmp_path, monkeypatch):
    path = tmp_path / "origin.json"
    monkeypatch.setattr(config, "_ACTIVE_STATION", None)
    monkeypatch.setattr(origin, "origin_file_path", str(path))
    path.write_text('{"lat":46,"lon":5,"survey":"A"}')
    native_save = origin._save_file_origin

    def save_after_edit(data, *, migrating=None):
        if migrating is not None:
            origin.save_origin({"lat": 47, "lon": 6})
        native_save(data, migrating=migrating)

    monkeypatch.setattr(origin, "_save_file_origin", save_after_edit)
    origin.load_origin()
    assert origin.load_origin()["lat"] == 47
    assert json.loads(path.read_text())["survey"] == "A"


@pytest.mark.parametrize("mode", ["real", "sitl"])
def test_sqlite_origin_ignores_checkout_override_and_preserves_metadata(tmp_path, monkeypatch, mode):
    old_file = tmp_path / "origin.json"
    old_file.write_text('{"lat":45,"lon":4}')
    fallback_file = tmp_path / "origin.sitl.default.json"
    fallback_file.write_text('{"lat":46,"lon":5,"version":2}')
    monkeypatch.setattr(origin, "origin_file_path", str(old_file))
    monkeypatch.setattr(origin, "sitl_default_origin_file_path", str(fallback_file))
    monkeypatch.setattr(origin.Params, "sim_mode", mode == "sitl")
    path = tmp_path / "station.sqlite3"
    path.touch()
    build_staged_database(path, mode, [], [])
    store = ActiveStationStore(path, mode)
    monkeypatch.setattr(config, "_ACTIVE_STATION", store)
    fallback = origin.load_origin()
    assert fallback["lat"] == (46 if mode == "sitl" else "")
    assert store.read_origin() is None
    store.write_origin({
        "lat": 14, "lon": 2, "alt": 0, "alt_source": "manual", "version": 2,
        "reference_hw_id": "18", "reference_pos_id": 3, "reference_position_timestamp_ms": 1700000000000,
        "survey_notes": {"sheet": 8}, "timestamp": "2026-03-26T00:00:00+00:00",
    })
    assert origin.load_origin()["reference_hw_id"] == "18"
    origin.save_origin({"lat": 0, "lon": 0, "alt": 4})
    installed = ActiveStationStore(path, mode).read_origin()
    assert installed["survey_notes"] == {"sheet": 8}
    assert not any(key.startswith("reference_") for key in installed)
    assert installed["lat"] == 0 and installed["alt"] == 4
    assert old_file.read_text() == '{"lat":45,"lon":4}'

    path.unlink()
    with pytest.raises(FileNotFoundError):
        origin.load_origin()
