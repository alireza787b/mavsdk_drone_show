"""ConfigLoader first trajectory waypoint must reject non-finite px/py."""
import json
from pathlib import Path

import pytest

from src.drone_config.config_loader import ConfigLoader


def _point_loader_at(monkeypatch, tmp_path: Path, config_name: str = "config.json"):
    import src.drone_config.config_loader as cl

    monkeypatch.setattr(cl.Params, "config_file_name", str(tmp_path / config_name), raising=False)
    monkeypatch.setattr(cl.Params, "sim_mode", False, raising=False)
    monkeypatch.setattr(cl, "__file__", str(tmp_path / "src" / "drone_config" / "config_loader.py"))


def _write_config(tmp_path: Path, pos_id: int):
    (tmp_path / "config.json").write_text(json.dumps({"drones": [{"pos_id": pos_id}]}))


def _write_traj(tmp_path: Path, pos_id: int, px, py):
    path = tmp_path / "shapes" / "swarm" / "processed" / f"Drone {pos_id}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"t,px,py,pz\n0,{px},{py},0\n")
    return path


@pytest.mark.parametrize("px,py", [("inf", "0"), ("0", "nan"), ("nan", "inf")])
def test_load_all_configs_rejects_nonfinite_first_waypoint(tmp_path, monkeypatch, px, py):
    _point_loader_at(monkeypatch, tmp_path)
    _write_config(tmp_path, 1)
    _write_traj(tmp_path, 1, px, py)

    result = ConfigLoader.load_all_configs()

    assert 1 not in result
    assert result.get(1) != {"x": 0.0, "y": 0.0}
    assert (tmp_path / "shapes" / "swarm" / "processed" / "Drone 1.csv").exists()


def test_load_all_configs_keeps_genuine_zero_origin(tmp_path, monkeypatch):
    _point_loader_at(monkeypatch, tmp_path)
    _write_config(tmp_path, 7)
    _write_traj(tmp_path, 7, "0", "0.0")

    result = ConfigLoader.load_all_configs()

    assert result[7] == {"x": 0.0, "y": 0.0}


def test_load_all_configs_keeps_finite_first_waypoint(tmp_path, monkeypatch):
    _point_loader_at(monkeypatch, tmp_path)
    _write_config(tmp_path, 42)
    _write_traj(tmp_path, 42, "1.5", "-2.25")

    result = ConfigLoader.load_all_configs()

    assert result[42]["x"] == pytest.approx(1.5)
    assert result[42]["y"] == pytest.approx(-2.25)
    assert (tmp_path / "shapes" / "swarm" / "processed" / "Drone 42.csv").exists()


def test_missing_waypoint_is_not_an_origin(tmp_path, monkeypatch):
    _point_loader_at(monkeypatch, tmp_path)
    _write_config(tmp_path, 7)
    assert ConfigLoader.load_all_configs() == {}
