"""Unit tests for finite trajectory sample checks in custom show CSV inspect."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from fastapi import HTTPException

import show_management as sm


def _write_csv(path: Path, rows: list[str]) -> None:
    header = "t,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode\n"
    path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")


def test_inspect_custom_show_csv_rejects_non_finite_time(tmp_path: Path) -> None:
    csv_path = tmp_path / "bad_t.csv"
    _write_csv(csv_path, ["inf,0,0,-1,0,0,0,0,0,0,0,0"])
    with pytest.raises(HTTPException) as excinfo:
        sm.inspect_custom_show_csv(str(csv_path))
    assert excinfo.value.status_code == 400
    assert "finite" in str(excinfo.value.detail).lower()


def test_inspect_custom_show_csv_rejects_nan_position(tmp_path: Path) -> None:
    csv_path = tmp_path / "bad_pz.csv"
    _write_csv(csv_path, ["0,0,0,nan,0,0,0,0,0,0,0,0"])
    with pytest.raises(HTTPException) as excinfo:
        sm.inspect_custom_show_csv(str(csv_path))
    assert excinfo.value.status_code == 400


def test_inspect_custom_show_csv_accepts_finite_row(tmp_path: Path) -> None:
    csv_path = tmp_path / "ok.csv"
    _write_csv(csv_path, ["0,1,2,-3,0,0,0,0,0,0,0.5,0", "1,1,2,-4,0,0,0,0,0,0,0.5,0"])
    result = sm.inspect_custom_show_csv(str(csv_path))
    assert result["row_count"] == 2
    assert result["duration_sec"] == 1.0
    assert math.isfinite(result["max_altitude"])
    assert result["max_altitude"] == 4.0


def test_skybrush_stats_skip_non_finite_samples(tmp_path: Path) -> None:
    sky = tmp_path / "skybrush"
    sky.mkdir()
    (sky / "Drone 1.csv").write_text(
        "t [ms],x [m],y [m],z [m]\n"
        '"0",0,0,"1"\n'
        "inf,0,0,inf\n"
        "1000,0,0,nan\n"
        '"2000",0,0,"5"\n'
        "inf,0,0,inf\n",
        encoding="utf-8",
    )
    result = sm.build_show_info_payload(str(sky))
    assert result["duration_ms"] == 2000.0
    assert result["max_altitude"] == 5.0
