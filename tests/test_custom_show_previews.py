"""Custom preview regeneration is image-only; both themes preserve path colors."""
import hashlib
import os
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image

from api_routes.show_management import create_show_management_router
import show_management
from show_management import (
    build_custom_show_info_payload, custom_show_preview_path, generate_custom_show_preview,
    import_custom_show_csv, inspect_custom_show_csv, refresh_custom_show_preview,
)

CSV = b't,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode\n0,0,0,0,0,0,0,0,0,0,0,70\n1,2,1,-5,0,0,0,0,0,0,0,70\n'
OFFSET_CSV = (
    b't,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode\n'
    b'4,11,-7,5,0,0,0,0,0,0,0,70\n'
    b'5,11,-7,1,3,4,12,0,0,0,0,70\n'
    b'6.5,14,-3,2,3,0,0,0,0,0,0,70\n'
)


def test_custom_path_metrics_use_actual_samples_and_legacy_fields_stay_compatible(tmp_path):
    def preview(_points, filename):
        with open(filename, "wb") as image:
            image.write(b"placeholder")

    imported = import_custom_show_csv(shapes_dir=str(tmp_path), filename="offset.csv", content=OFFSET_CSV,
                                      inspect_custom_show_csv_func=inspect_custom_show_csv,
                                      generate_custom_show_preview_func=preview)
    app = FastAPI()
    app.include_router(create_show_management_router(SimpleNamespace(shapes_dir=str(tmp_path))))
    response = TestClient(app).get("/api/v1/shows/custom")
    assert response.status_code == 200, response.text
    info = response.json()
    for payload in (imported, info):
        assert payload["row_count"] == 3
        assert payload["duration_sec"] == 6.5
        assert payload["max_altitude"] == 0.0
        assert payload["path_count"] == 1
        assert payload["elapsed_duration_sec"] == 2.5
        assert payload["max_height_above_start_m"] == 4.0
        assert payload["max_distance_from_start_m"] == 5.83
        assert payload["max_speed_m_s"] == 13.0
        assert "drone_count" not in payload and "min_fleet_separation_m" not in payload
    assert info["sha256"] == hashlib.sha256(OFFSET_CSV).hexdigest()


def test_custom_info_reuses_summary_and_refreshes_for_atomic_replacement(tmp_path, monkeypatch):
    active = tmp_path / "active.csv"
    active.write_bytes(OFFSET_CSV)
    original = show_management._inspect_custom_show_stream
    scans = []

    def inspect(*args, **kwargs):
        scans.append(kwargs["include_points"])
        return original(*args, **kwargs)

    monkeypatch.setattr(show_management, "_inspect_custom_show_stream", inspect)
    first = build_custom_show_info_payload(str(tmp_path))
    assert first == build_custom_show_info_payload(str(tmp_path))
    assert scans == [False]

    same_size_replacement = OFFSET_CSV.replace(b"6.5,14,-3,2", b"6.5,18,-3,2")
    replacement = tmp_path / "replacement.csv"
    replacement.write_bytes(same_size_replacement)
    old_time = active.stat().st_mtime_ns
    os.utime(replacement, ns=(old_time, old_time))
    replacement.replace(active)
    second = build_custom_show_info_payload(str(tmp_path))
    assert second["sha256"] == hashlib.sha256(same_size_replacement).hexdigest()
    assert second["max_distance_from_start_m"] == 8.6
    assert scans == [False, False]


def test_custom_info_retries_an_external_replacement_without_caching_mixed_metadata(tmp_path, monkeypatch):
    active = tmp_path / "active.csv"
    active.write_bytes(OFFSET_CSV)
    original = show_management._inspect_custom_show_stream
    replacement = tmp_path / "replacement.csv"
    replacement.write_bytes(CSV)

    def inspect_and_replace(*args, **kwargs):
        summary = original(*args, **kwargs)
        if replacement.exists():
            replacement.replace(active)
        return summary

    monkeypatch.setattr(show_management, "_inspect_custom_show_stream", inspect_and_replace)
    with pytest.raises(HTTPException) as rejected:
        build_custom_show_info_payload(str(tmp_path))
    assert rejected.value.status_code == 409
    current = build_custom_show_info_payload(str(tmp_path))
    assert current["sha256"] == hashlib.sha256(CSV).hexdigest()
    assert current["row_count"] == 2


def test_custom_preview_uses_the_same_relative_axes_as_its_metrics(tmp_path, monkeypatch):
    active = tmp_path / "active.csv"
    active.write_bytes(OFFSET_CSV)
    inspected = inspect_custom_show_csv(str(active))

    def check_axes(figure, *_args, **_kwargs):
        path, height = figure.axes
        assert list(path.lines[0].get_xdata()) == [0, 0, 4]
        assert list(path.lines[0].get_ydata()) == [0, 0, 3]
        assert list(height.lines[0].get_xdata()) == [0, 1, 2.5]
        assert list(height.lines[0].get_ydata()) == [0, 4, 3]

    monkeypatch.setattr("functions.plot_drone_paths.save_plot_variants", check_axes)
    generate_custom_show_preview(inspected["points"], str(tmp_path / "preview.png"))


def test_custom_info_distinguishes_unknown_speed_from_zero(tmp_path):
    active = tmp_path / "active.csv"
    active.write_bytes(CSV.splitlines(keepends=True)[0] + b'4,11,-7,5,1.5e308,1.5e308,1.5e308,0,0,0,0,70\n')
    info = build_custom_show_info_payload(str(tmp_path))
    assert info["max_speed_m_s"] is None
    assert info["elapsed_duration_sec"] == info["max_height_above_start_m"] == info["max_distance_from_start_m"] == 0.0


def test_custom_trajectory_rejects_nonfinite_samples(tmp_path):
    active = tmp_path / "active.csv"
    active.write_bytes(OFFSET_CSV.replace(b"4,11,-7,5", b"4,nan,-7,5"))
    with pytest.raises(HTTPException, match="finite") as rejected:
        inspect_custom_show_csv(str(active))
    assert rejected.value.status_code == 400

def test_import_and_refresh_preserve_source_and_generate_both_themes(tmp_path):
    result = import_custom_show_csv(shapes_dir=str(tmp_path / 'shapes'),
        filename='example.csv', content=CSV,
        inspect_custom_show_csv_func=inspect_custom_show_csv,
        generate_custom_show_preview_func=generate_custom_show_preview)
    shapes = tmp_path / 'shapes'
    assert result['success']
    before = (shapes / 'active.csv').stat()
    assert refresh_custom_show_preview(str(shapes))['preview_themes'] == {'light': True, 'dark': True}
    assert (shapes / 'active.csv').read_bytes() == CSV
    assert (shapes / 'active.csv').stat().st_mtime_ns == before.st_mtime_ns
    info = build_custom_show_info_payload(str(shapes))
    assert info['sha256'] == hashlib.sha256(CSV).hexdigest()
    assert info['preview_themes'] == {'light': True, 'dark': True}
    light, dark = [np.asarray(Image.open(custom_show_preview_path(str(shapes), theme)).convert('RGB')) for theme in ('light', 'dark')]
    assert light.shape == dark.shape
    assert light[5, 5].mean() > 230 and dark[5, 5].mean() < 50
    for pixels in (light, dark):
        # Blue path stays blue; no image inversion or semantic recoloring.
        assert np.any(np.all(pixels == [37, 99, 235], axis=-1))

def test_preview_routes_are_explicit_and_theme_input_is_bounded(tmp_path):
    (tmp_path / 'active.csv').write_bytes(CSV)
    app = FastAPI()
    app.include_router(create_show_management_router(SimpleNamespace(shapes_dir=str(tmp_path))))
    client = TestClient(app)
    assert client.get('/api/v1/shows/custom/preview?theme=dark').status_code == 404
    assert not (tmp_path / 'trajectory_plot.png').exists()  # GET never writes.
    assert client.get('/api/v1/shows/custom/preview?theme=../active.csv').status_code == 422
    assert client.post('/api/v1/shows/custom/preview', json={}).status_code == 200
    for theme in ('light', 'dark'):
        response = client.get('/api/v1/shows/custom/preview', params={'theme': theme})
        assert response.status_code == 200 and response.headers['content-type'] == 'image/png'
    (tmp_path / 'active.csv').unlink()
    assert client.post('/api/v1/shows/custom/preview', json={}).status_code == 404
