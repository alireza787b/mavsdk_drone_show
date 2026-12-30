import pytest

import actions


def test_local_rel_alt_happy_path(monkeypatch):
    monkeypatch.setattr(
        actions,
        "_get_local_drone_state_snapshot",
        lambda timeout=1.0: {"position_alt": 120.5},
    )
    monkeypatch.setattr(
        actions,
        "_get_local_home_position_snapshot",
        lambda timeout=1.0: {"altitude": 100.0},
    )
    assert actions._get_local_relative_altitude_snapshot() == pytest.approx(20.5)


@pytest.mark.parametrize(
    "pos_alt, home_alt",
    [
        (float("nan"), 100.0),
        (120.0, float("nan")),
        (float("inf"), 100.0),
        (120.0, float("-inf")),
        ("nan", 100.0),
        (None, 100.0),
        (120.0, None),
        ("nope", 100.0),
    ],
)
def test_local_rel_alt_rejects_bad(monkeypatch, pos_alt, home_alt):
    monkeypatch.setattr(
        actions,
        "_get_local_drone_state_snapshot",
        lambda timeout=1.0: {"position_alt": pos_alt},
    )
    monkeypatch.setattr(
        actions,
        "_get_local_home_position_snapshot",
        lambda timeout=1.0: {"altitude": home_alt},
    )
    assert actions._get_local_relative_altitude_snapshot() is None


def test_local_rel_alt_missing_snapshots(monkeypatch):
    monkeypatch.setattr(actions, "_get_local_drone_state_snapshot", lambda timeout=1.0: None)
    monkeypatch.setattr(
        actions, "_get_local_home_position_snapshot", lambda timeout=1.0: {"altitude": 1.0}
    )
    assert actions._get_local_relative_altitude_snapshot() is None
