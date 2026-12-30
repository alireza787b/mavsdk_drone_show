import pytest

from src.swarm_runtime_state import (
    InvalidSwarmOffset,
    build_runtime_swarm_assignment,
    read_runtime_swarm_assignment,
    write_runtime_swarm_assignment,
)


def test_runtime_swarm_assignment_round_trip(monkeypatch, tmp_path):
    path = tmp_path / "smart_swarm_assignment.json"
    monkeypatch.setenv("MDS_SWARM_RUNTIME_ASSIGNMENT_PATH", str(path))

    assignment = {
        "hw_id": 3,
        "follow": 2,
        "offset_x": 8.0,
        "offset_y": 6.0,
        "offset_z": 0.0,
        "frame": "body",
    }

    write_runtime_swarm_assignment(assignment)

    assert read_runtime_swarm_assignment() == assignment


def test_runtime_swarm_assignment_empty_payload_returns_none(monkeypatch, tmp_path):
    path = tmp_path / "smart_swarm_assignment.json"
    monkeypatch.setenv("MDS_SWARM_RUNTIME_ASSIGNMENT_PATH", str(path))

    write_runtime_swarm_assignment(None)

    assert read_runtime_swarm_assignment() is None


def test_build_runtime_swarm_assignment_canonicalizes_types():
    assignment = build_runtime_swarm_assignment(
        "3",
        {
            "follow": "2",
            "offset_x": "8.5",
            "offset_y": 6,
            "offset_z": None,
            "frame": "BODY",
        },
    )

    assert assignment == {
        "hw_id": 3,
        "follow": 2,
        "offset_x": 8.5,
        "offset_y": 6.0,
        "offset_z": 0.0,
        "frame": "body",
    }


def test_build_runtime_swarm_assignment_force_follow_overrides_source():
    assignment = build_runtime_swarm_assignment(
        3,
        {
            "follow": 1,
            "offset_x": 25.0,
            "offset_y": 0.0,
            "offset_z": 15.0,
            "frame": "body",
        },
        force_follow=0,
    )

    assert assignment["follow"] == 0
    assert assignment["offset_x"] == 25.0


def test_build_runtime_swarm_assignment_rejects_nonfinite_offsets():
    with pytest.raises(InvalidSwarmOffset) as exc_info:
        build_runtime_swarm_assignment(
            9,
            {
                "follow": 1,
                "offset_x": float("inf"),
                "offset_y": "nan",
                "offset_z": "-inf",
                "frame": "ned",
            },
        )

    assert exc_info.value.field == "offset_x"


def test_invalid_offset_does_not_replace_previous_assignment(monkeypatch, tmp_path):
    path = tmp_path / "smart_swarm_assignment.json"
    monkeypatch.setenv("MDS_SWARM_RUNTIME_ASSIGNMENT_PATH", str(path))
    previous = build_runtime_swarm_assignment(
        9,
        {"follow": 1, "offset_x": 8.0, "offset_y": 6.0, "offset_z": 1.5, "frame": "ned"},
    )
    write_runtime_swarm_assignment(previous)

    with pytest.raises(InvalidSwarmOffset) as exc_info:
        build_runtime_swarm_assignment(
            9,
            {"follow": 1, "offset_x": 8.0, "offset_y": "nan", "offset_z": 1.5, "frame": "ned"},
        )

    assert exc_info.value.field == "offset_y"
    assert read_runtime_swarm_assignment() == previous


def test_build_runtime_swarm_assignment_accepts_deliberate_zero_offsets():
    assignment = build_runtime_swarm_assignment(
        4,
        {"follow": 2, "offset_x": 0, "offset_y": 0.0, "offset_z": "0", "frame": "body"},
    )

    assert assignment["offset_x"] == 0.0
    assert assignment["offset_y"] == 0.0
    assert assignment["offset_z"] == 0.0
    assert assignment["follow"] == 2


def test_build_runtime_swarm_assignment_keeps_finite_mixed_offsets():
    assignment = build_runtime_swarm_assignment(
        1,
        {"offset_x": 1.25, "offset_y": "0", "offset_z": -3.5, "frame": "body"},
    )
    assert assignment["offset_x"] == 1.25
    assert assignment["offset_y"] == 0.0
    assert assignment["offset_z"] == -3.5


@pytest.mark.parametrize("bad", ["bad", False, float("-inf")])
def test_invalid_vertical_offset_is_not_zero(bad):
    with pytest.raises(InvalidSwarmOffset, match="offset_z"):
        build_runtime_swarm_assignment(2, {"follow": 1, "offset_z": bad})
