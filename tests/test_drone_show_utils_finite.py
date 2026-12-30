import csv

import pytest

from drone_show_src import utils as mod


def test_clamp_led_happy():
    assert mod.clamp_led_value(128) == 128
    assert mod.clamp_led_value(300) == 255
    assert mod.clamp_led_value(-5) == 0


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), "nan", "nope", None])
def test_clamp_led_rejects_nonfinite(bad):
    assert mod.clamp_led_value(bad) == 0


def test_expected_position_happy(tmp_path, monkeypatch):
    base = tmp_path / "shapes" / "swarm" / "processed"
    base.mkdir(parents=True)
    path = base / "Drone 1.csv"
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["px", "py", "pz", "t"])
        w.writeheader()
        w.writerow({"px": "10.5", "py": "-3.25", "pz": "0", "t": "0"})

    monkeypatch.chdir(tmp_path)
    north, east = mod.get_expected_position_from_trajectory(1, sim_mode=False)
    assert north == 10.5
    assert east == -3.25


@pytest.mark.parametrize("px,py", [("nan", "1"), ("1", "inf"), ("-inf", "2"), ("1e400", "0")])
def test_expected_position_rejects_nonfinite(tmp_path, monkeypatch, px, py):
    base = tmp_path / "shapes" / "swarm" / "processed"
    base.mkdir(parents=True)
    path = base / "Drone 2.csv"
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["px", "py"])
        w.writeheader()
        w.writerow({"px": px, "py": py})

    monkeypatch.chdir(tmp_path)
    assert mod.get_expected_position_from_trajectory(2, sim_mode=False) == (None, None)
