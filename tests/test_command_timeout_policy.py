import os
import sys
from enum import Enum

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "gcs-server"))

from command_timeout_policy import estimate_command_tracking_timeout_ms
from src.enums import Mission
from src.flight_timeout_utils import calculate_takeoff_tracking_timeout
from src.params import resolve_gcs_git_sync_verify_timeout_sec


class _MockParams:
    COMMAND_TRACKING_DEFAULT_TIMEOUT_MS = 60_000
    COMMAND_TRACKING_ACTION_BUFFER_SEC = 30
    COMMAND_TRACKING_MISSION_BUFFER_SEC = 120
    COMMAND_TRACKING_HOVER_TEST_TIMEOUT_SEC = 180
    COMMAND_TRACKING_QUICKSCOUT_TIMEOUT_SEC = 900
    COMMAND_TRACKING_PRECISION_MOVE_TIMEOUT_SEC = 45
    COMMAND_TRACKING_SMART_SWARM_TIMEOUT_SEC = 21_600
    ACTION_MAVSDK_SERVER_START_TIMEOUT_SEC = 10
    ACTION_VEHICLE_CONNECTION_TIMEOUT_SEC = 10
    TAKEOFF_ARMED_CONFIRM_TIMEOUT_SEC = 10
    TAKEOFF_STATE_TRANSITION_TIMEOUT_SEC = 15
    TAKEOFF_ALTITUDE_CONFIRM_TIMEOUT_SEC = 60
    TAKEOFF_FINAL_STATE_CONFIRM_TIMEOUT_SEC = 20
    OFFBOARD_ARM_MAX_ATTEMPTS = 3
    OFFBOARD_ARM_ACTION_TIMEOUT_SEC = 15
    OFFBOARD_ARM_RETRY_DELAY_SEC = 2
    LAND_ACTION_MIN_DISARM_WAIT_SEC = 45
    LAND_ACTION_ASSUMED_DESCENT_RATE_MPS = 1.5
    LAND_ACTION_DISARM_BUFFER_SEC = 30
    LAND_ACTION_MAX_DISARM_WAIT_SEC = 900
    RTL_ACTION_COMPLETION_TIMEOUT = 300
    RTL_ACTION_COMPLETION_BUFFER_SEC = 120
    RTL_ACTION_COMPLETION_MAX_TIMEOUT = 1200
    SWARM_TRAJECTORY_TIMEOUT_MULTIPLIER = 1.2
    SWARM_TRAJECTORY_END_BEHAVIOR = "return_home"
    PRECISION_MOVE_DEFAULT_TIMEOUT_SEC = 30.0
    GCS_FLEET_DISPATCH_DEADLINE_SEC = 15.0
    GCS_COMMAND_HTTP_TIMEOUT_SEC = 5.0
    GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC = 150.0


def test_estimate_command_tracking_timeout_for_takeoff_covers_full_terminal_lifecycle():
    timeout_ms = estimate_command_tracking_timeout_ms(Mission.TAKE_OFF, params=_MockParams)

    assert calculate_takeoff_tracking_timeout(params=_MockParams) == 242
    assert timeout_ms == 242_000


def test_update_code_tracker_outlives_dispatch_and_postcondition_verification():
    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.UPDATE_CODE,
        params=_MockParams,
    )

    assert timeout_ms == (15 + 5 + 150 + 30) * 1000


def test_git_sync_verification_timeout_rejects_unbounded_overrides(monkeypatch):
    for invalid in ("bad", float("nan"), float("inf"), -1, 0, 29.9, 900.1):
        assert resolve_gcs_git_sync_verify_timeout_sec(invalid) == 150.0

    assert resolve_gcs_git_sync_verify_timeout_sec(30) == 30.0
    assert resolve_gcs_git_sync_verify_timeout_sec("150") == 150.0
    assert resolve_gcs_git_sync_verify_timeout_sec(900) == 900.0

    monkeypatch.setenv("MDS_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC", "inf")
    assert resolve_gcs_git_sync_verify_timeout_sec() == 150.0
    monkeypatch.setenv("MDS_GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC", "300")
    assert resolve_gcs_git_sync_verify_timeout_sec() == 300.0


def test_estimate_command_tracking_timeout_for_land_scales_with_relative_altitude():
    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.LAND,
        max_relative_altitude_m=120.0,
        params=_MockParams,
    )

    assert timeout_ms == (45 + 80 + 30 + 30) * 1000


def test_estimate_command_tracking_timeout_for_precision_move_uses_requested_budget():
    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.PRECISION_MOVE,
        command_data={"precision_move": {"timeout_sec": 45}},
        params=_MockParams,
    )

    assert timeout_ms == (45 + 30) * 1000


def test_estimate_command_tracking_timeout_for_smart_swarm_uses_long_lived_budget():
    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.SMART_SWARM,
        params=_MockParams,
    )

    assert timeout_ms == _MockParams.COMMAND_TRACKING_SMART_SWARM_TIMEOUT_SEC * 1000


def test_estimate_command_tracking_timeout_for_rtl_scales_with_relative_altitude():
    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.RETURN_RTL,
        max_relative_altitude_m=300.0,
        params=_MockParams,
    )

    assert timeout_ms == (45 + 200 + 30 + 120) * 1000


def test_estimate_command_tracking_timeout_includes_future_trigger_delay(monkeypatch):
    fake_now = 1_700_000_000.0
    monkeypatch.setattr("command_timeout_policy.time.time", lambda: fake_now)

    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.TAKE_OFF,
        command_data={"trigger_time": int(fake_now) + 45},
        params=_MockParams,
    )

    assert timeout_ms == 45_000 + (
        calculate_takeoff_tracking_timeout(params=_MockParams) * 1000
    )


def test_estimate_command_tracking_timeout_for_drone_show_uses_show_duration(tmp_path):
    skybrush_dir = tmp_path / "skybrush"
    skybrush_dir.mkdir()
    (skybrush_dir / "Drone 1.csv").write_text("t,x,y,z\n0,0,0,0\n125000,0,0,1\n", encoding="utf-8")

    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.DRONE_SHOW_FROM_CSV,
        skybrush_dir=skybrush_dir,
        params=_MockParams,
    )

    assert timeout_ms == 125_000 + (120 * 1000)


def test_show_duration_selects_position_slots_instead_of_hardware_ids(tmp_path):
    for slot, duration in ((1, 125_000), (2, 172_750), (3, 900_000)):
        (tmp_path / f"Drone {slot}.csv").write_text(f"t,x,y,z\n0,0,0,0\n{duration},0,0,0\n")
    timeout = estimate_command_tracking_timeout_ms(
        Mission.DRONE_SHOW_FROM_CSV, skybrush_dir=tmp_path,
        target_drone_ids=["91", "92"], target_position_ids=[2, 1], params=_MockParams,
    )
    assert timeout == 172_750 + 120_000


def test_estimate_command_tracking_timeout_for_swarm_trajectory_adds_end_behavior_budget(tmp_path):
    processed_dir = tmp_path / "processed"
    processed_dir.mkdir()
    (processed_dir / "Drone 1.csv").write_text("t,alt\n0,10\n100,25\n", encoding="utf-8")

    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.SWARM_TRAJECTORY,
        processed_dir=processed_dir,
        command_data={"return_behavior": "return_home"},
        params=_MockParams,
    )

    expected_duration_s = (100 * _MockParams.SWARM_TRAJECTORY_TIMEOUT_MULTIPLIER) + 120 + 300
    assert timeout_ms == int(expected_duration_s * 1000)


def test_estimate_command_tracking_timeout_rejects_parallel_foreign_enum_identity(tmp_path):
    class ForeignMission(Enum):
        SWARM_TRAJECTORY = 4

    processed_dir = tmp_path / "processed"
    processed_dir.mkdir()
    (processed_dir / "Drone 1.csv").write_text("t,alt\n0,10\n100,25\n", encoding="utf-8")

    timeout_ms = estimate_command_tracking_timeout_ms(
        ForeignMission.SWARM_TRAJECTORY,
        processed_dir=processed_dir,
        command_data={"return_behavior": "return_home"},
        params=_MockParams,
    )

    assert timeout_ms == _MockParams.COMMAND_TRACKING_DEFAULT_TIMEOUT_MS


def test_estimate_command_tracking_timeout_for_swarm_trajectory_filters_target_drones(tmp_path):
    processed_dir = tmp_path / "processed"
    processed_dir.mkdir()
    (processed_dir / "Drone 1.csv").write_text("t,alt\n0,10\n100,25\n", encoding="utf-8")
    (processed_dir / "Drone 4.csv").write_text("t,alt\n0,10\n500,25\n", encoding="utf-8")

    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.SWARM_TRAJECTORY,
        processed_dir=processed_dir,
        target_drone_ids=["1"],
        command_data={"return_behavior": "return_home"},
        params=_MockParams,
    )

    expected_duration_s = (100 * _MockParams.SWARM_TRAJECTORY_TIMEOUT_MULTIPLIER) + 120 + 300
    assert timeout_ms == int(expected_duration_s * 1000)


def test_estimate_command_tracking_timeout_for_custom_show_uses_active_csv_duration(tmp_path):
    shapes_dir = tmp_path / "shapes"
    shapes_dir.mkdir()
    (shapes_dir / "active.csv").write_text(
        "t,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode\n0,0,0,-1,0,0,0,0,0,0,0,70\n32.5,1,1,-2,0,0,0,0,0,0,0,70\n",
        encoding="utf-8",
    )

    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.CUSTOM_CSV_DRONE_SHOW,
        shapes_dir=shapes_dir,
        params=_MockParams,
    )

    assert timeout_ms == 32_500 + (120 * 1000)

def test_estimate_command_tracking_timeout_for_precision_move_rejects_non_finite_request():
    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.PRECISION_MOVE,
        command_data={"precision_move": {"timeout_sec": "inf"}},
        params=_MockParams,
    )
    # Falls back to COMMAND_TRACKING_PRECISION_MOVE_TIMEOUT_SEC=45 + buffer 30
    assert timeout_ms == (45 + 30) * 1000


def test_estimate_command_tracking_timeout_for_precision_move_rejects_non_positive_request():
    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.PRECISION_MOVE,
        command_data={"precision_move": {"timeout_sec": -5}},
        params=_MockParams,
    )
    assert timeout_ms == (45 + 30) * 1000

def test_nonfinite_swarm_multiplier_uses_default(tmp_path):
    class Params(_MockParams):
        SWARM_TRAJECTORY_TIMEOUT_MULTIPLIER = float("inf")

    (tmp_path / "Drone 1.csv").write_text("t,alt\n0,10\n100,25\n", encoding="utf-8")
    timeout_ms = estimate_command_tracking_timeout_ms(
        Mission.SWARM_TRAJECTORY,
        processed_dir=tmp_path,
        command_data={"return_behavior": "return_home"},
        params=Params,
    )
    assert timeout_ms == int((100 * 1.2 + 120 + 300) * 1000)
