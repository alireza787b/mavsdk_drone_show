import json
import math
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.command_installation import (
    CommandInstallationRejected,
    CommandInstallationResult,
)
from src.drone_communicator import DroneCommunicator
from src.enums import Mission, State


class FailOnceConfig(SimpleNamespace):
    """Config double that can inject one setter failure and then permit rollback."""

    def arm_set_failure(self, field_name: str) -> None:
        object.__setattr__(self, "_fail_field", field_name)
        object.__setattr__(self, "_failure_fired", False)

    def __setattr__(self, field_name, value):
        if (
            field_name == getattr(self, "_fail_field", None)
            and not getattr(self, "_failure_fired", False)
        ):
            object.__setattr__(self, "_failure_fired", True)
            raise OSError(f"injected setter failure: {field_name}")
        object.__setattr__(self, field_name, value)


def _build_communicator(tmp_path: Path, monkeypatch, *, config_type=FailOnceConfig):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    config = config_type(
        hw_id="1",
        pos_id=1,
        state=State.MISSION_READY.value,
        mission=Mission.TAKE_OFF.value,
        trigger_time=123,
        current_command_id="old-command",
        update_branch="old-branch",
        quickscout_mission_id="old-mission",
        quickscout_waypoints_file="/old/quickscout.json",
        quickscout_waypoints_sha256='a' * 64,
        quickscout_waypoints_size=100,
        quickscout_return_behavior="hold",
        precision_move_request_file="/old/precision.json",
        auto_global_origin=True,
        use_global_setpoints=True,
        takeoff_altitude=17.0,
        runtime_takeoff_altitude=17.0,
        takeoff_mode='independent',
    )
    params = SimpleNamespace(
        enable_default_subscriptions=False,
        default_takeoff_alt=10.0,
        max_takeoff_alt=100.0,
        command_runtime_dir=str(tmp_path / "runtime"),
    )
    drones = {config.hw_id: config}
    return DroneCommunicator(config, params, drones), config, drones


def _command_snapshot(config):
    fields = (
        "state",
        "mission",
        "trigger_time",
        "current_command_id",
        "update_branch",
        "quickscout_mission_id",
        "quickscout_waypoints_file",
        "quickscout_waypoints_sha256",
        "quickscout_waypoints_size",
        "quickscout_return_behavior",
        "precision_move_request_file",
        "auto_global_origin",
        "use_global_setpoints",
        "takeoff_altitude",
        "runtime_takeoff_altitude",
        "takeoff_mode",
    )
    return {field: getattr(config, field) for field in fields}


def _transaction_debris(root: Path):
    if not root.exists():
        return []
    return [
        path
        for path in root.rglob("*")
        if path.is_file() and (".stage-" in path.name or ".backup-" in path.name)
    ]


@pytest.mark.parametrize("mode", ["coordinated", "best_effort"])
def test_takeoff_mode_is_command_owned_and_cleared_by_recovery(tmp_path, monkeypatch, mode):
    communicator, config, _ = _build_communicator(tmp_path, monkeypatch)
    communicator.process_command(dict(mission_type=Mission.TAKE_OFF.value, trigger_time=0,
                                      command_id='group-launch', takeoff_mode=mode))
    assert config.takeoff_mode == mode
    communicator.process_command(dict(mission_type=Mission.HOLD.value, trigger_time=0,
                                      command_id='pilot-hold'))
    assert config.takeoff_mode is None


def test_takeoff_mode_participates_in_transactional_rollback(tmp_path, monkeypatch):
    communicator, config, _ = _build_communicator(tmp_path, monkeypatch)
    before = _command_snapshot(config)
    config.arm_set_failure('takeoff_altitude')
    with pytest.raises(CommandInstallationRejected):
        communicator.process_command(dict(mission_type=Mission.TAKE_OFF.value, trigger_time=0,
                                          command_id='group-launch', takeoff_mode='coordinated'))
    assert _command_snapshot(config) == before


def test_invalid_takeoff_mode_cannot_modify_prior_command(tmp_path, monkeypatch):
    communicator, config, _ = _build_communicator(tmp_path, monkeypatch)
    before = _command_snapshot(config)
    with pytest.raises(CommandInstallationRejected):
        communicator.process_command(dict(mission_type=Mission.TAKE_OFF.value, trigger_time=0,
                                          command_id='group-launch', takeoff_mode='force'))
    assert _command_snapshot(config) == before


def test_invalid_origin_rejects_without_mutating_prior_command_or_origin(
    tmp_path,
    monkeypatch,
):
    communicator, config, _drones = _build_communicator(tmp_path, monkeypatch)
    origin_dir = tmp_path / "home" / ".mavsdk_drone_show"
    origin_dir.mkdir(parents=True)
    origin_file = origin_dir / "command_origin.json"
    original_bytes = b'{"lat":35.0,"lon":51.0,"alt":1278.0}\n'
    origin_file.write_bytes(original_bytes)
    before = _command_snapshot(config)

    with pytest.raises(CommandInstallationRejected) as failure:
        communicator.process_command(
            {
                "mission_type": Mission.DRONE_SHOW_FROM_CSV.value,
                "trigger_time": 0,
                "command_id": "new-command",
                "auto_global_origin": True,
                "origin": {"lat": 95.0, "lon": 51.0, "alt": 1278.0},
            }
        )

    assert failure.value.phase == "preparation"
    assert _command_snapshot(config) == before
    assert origin_file.read_bytes() == original_bytes
    assert _transaction_debris(tmp_path) == []


def test_non_finite_quickscout_payload_rejects_without_publishing_file_or_config(
    tmp_path,
    monkeypatch,
):
    communicator, config, _drones = _build_communicator(tmp_path, monkeypatch)
    before = _command_snapshot(config)

    with pytest.raises(CommandInstallationRejected) as failure:
        communicator.process_command(
            {
                "mission_type": Mission.QUICKSCOUT.value,
                "trigger_time": 0,
                "command_id": "new-command",
                "mission_id": "survey-a",
                "waypoints": [{"lat": math.nan, "lon": 51.0}],
            }
        )

    assert failure.value.phase == "preparation"
    assert _command_snapshot(config) == before
    assert not any((tmp_path / "runtime").rglob("quickscout_*.json"))
    assert _transaction_debris(tmp_path) == []


def test_config_commit_failure_rolls_back_quickscout_artifact_and_every_field(
    tmp_path,
    monkeypatch,
):
    communicator, config, drones = _build_communicator(tmp_path, monkeypatch)
    before = _command_snapshot(config)
    config.arm_set_failure("mission")

    with pytest.raises(CommandInstallationRejected) as failure:
        communicator.process_command(
            {
                "mission_type": Mission.QUICKSCOUT.value,
                "trigger_time": 0,
                "command_id": "new-command",
                "mission_id": "survey-a",
                "return_behavior": "return_home",
                "waypoints": [{"lat": 35.0, "lon": 51.0}],
            }
        )

    assert failure.value.phase == "config_commit"
    assert _command_snapshot(config) == before
    assert drones[config.hw_id] is config
    assert not any((tmp_path / "runtime").rglob("quickscout_*.json"))
    assert _transaction_debris(tmp_path) == []


def test_config_commit_failure_restores_exact_previous_command_origin(
    tmp_path,
    monkeypatch,
):
    communicator, config, _drones = _build_communicator(tmp_path, monkeypatch)
    origin_dir = tmp_path / "home" / ".mavsdk_drone_show"
    origin_dir.mkdir(parents=True)
    origin_file = origin_dir / "command_origin.json"
    original_bytes = b'{"source":"old","lat":35.0,"lon":51.0,"alt":1278.0}\n'
    origin_file.write_bytes(original_bytes)
    origin_file.chmod(0o640)
    before = _command_snapshot(config)
    config.arm_set_failure("mission")

    with pytest.raises(CommandInstallationRejected) as failure:
        communicator.process_command(
            {
                "mission_type": Mission.DRONE_SHOW_FROM_CSV.value,
                "trigger_time": 0,
                "command_id": "new-command",
                "auto_global_origin": True,
                "origin": {"lat": 36.0, "lon": 52.0, "alt": 1300.0},
            }
        )

    assert failure.value.phase == "config_commit"
    assert _command_snapshot(config) == before
    assert origin_file.read_bytes() == original_bytes
    assert stat.S_IMODE(origin_file.stat().st_mode) == 0o640
    assert _transaction_debris(tmp_path) == []


def test_fallback_origin_command_removes_stale_single_use_origin_only_after_commit(
    tmp_path,
    monkeypatch,
):
    communicator, config, _drones = _build_communicator(tmp_path, monkeypatch)
    origin_dir = tmp_path / "home" / ".mavsdk_drone_show"
    origin_dir.mkdir(parents=True)
    origin_file = origin_dir / "command_origin.json"
    origin_file.write_text('{"source":"old"}\n', encoding="utf-8")

    result = communicator.process_command(
        {
            "mission_type": Mission.DRONE_SHOW_FROM_CSV.value,
            "trigger_time": 0,
            "command_id": "fallback-command",
            "auto_global_origin": True,
        }
    )

    assert isinstance(result, CommandInstallationResult)
    assert result.committed is True
    assert result.command_id == "fallback-command"
    assert config.current_command_id == "fallback-command"
    assert not origin_file.exists()
    assert _transaction_debris(tmp_path) == []


def test_successful_quickscout_install_returns_typed_proof_and_private_artifact(
    tmp_path,
    monkeypatch,
):
    communicator, config, drones = _build_communicator(tmp_path, monkeypatch)

    result = communicator.process_command(
        {
            "mission_type": Mission.QUICKSCOUT.value,
            "trigger_time": 0,
            "command_id": "quickscout-command",
            "mission_id": "survey-a",
            "return_behavior": "return_home",
            "waypoints": [{"lat": 35.0, "lon": 51.0}],
        }
    )

    assert result == CommandInstallationResult(
        committed=True,
        mission=Mission.QUICKSCOUT.value,
        trigger_time=0,
        state=State.MISSION_READY.value,
        command_id="quickscout-command",
        artifact_paths=result.artifact_paths,
    )
    assert len(result.artifact_paths) == 1
    artifact = Path(result.artifact_paths[0])
    assert json.loads(artifact.read_text(encoding="utf-8")) == [
        {"lat": 35.0, "lon": 51.0}
    ]
    assert stat.S_IMODE(artifact.stat().st_mode) == 0o600
    assert config.quickscout_waypoints_file == str(artifact)
    import hashlib
    assert config.quickscout_waypoints_sha256 == hashlib.sha256(artifact.read_bytes()).hexdigest()
    assert config.quickscout_waypoints_size == artifact.stat().st_size
    assert config.current_command_id == "quickscout-command"
    assert config.precision_move_request_file is None
    assert config.update_branch is None
    assert drones[config.hw_id] is config
    assert _transaction_debris(tmp_path) == []


@pytest.fixture
def installed_swarm_follower(tmp_path, monkeypatch):
    from src.drone_setup import DroneSetup
    from src.swarm_runtime_state import create_swarm_reentry_context

    communicator, config, _ = _build_communicator(tmp_path, monkeypatch)
    config.mission = Mission.SMART_SWARM.value
    config.state = State.MISSION_EXECUTING.value
    config.current_command_id = "older-swarm-follower"
    setup = DroneSetup.__new__(DroneSetup)
    setup.params = SimpleNamespace(trigger_sooner_seconds=3)
    config.drone_setup = setup
    with create_swarm_reentry_context() as context:
        setup.running_processes = {
            "smart-swarm": SimpleNamespace(
                command_id=config.current_command_id, swarm_reentry_context=context,
            )
        }
        yield communicator, config, context


@pytest.mark.parametrize("mission", [Mission.HOLD, Mission.LAND, Mission.RETURN_RTL])
def test_committed_native_recovery_fences_only_at_its_execution_boundary(
    installed_swarm_follower, mission,
):
    import time

    from src.swarm_runtime_state import swarm_reentry_allowed

    communicator, _, context = installed_swarm_follower
    trigger = int(time.time()) + 60
    result = communicator.process_command({
        "mission_type": mission.value,
        "trigger_time": trigger,
        "command_id": "newer-local-recovery",
    })

    assert result.committed
    assert swarm_reentry_allowed(context.fileno(), now=trigger - 3.001)
    assert not swarm_reentry_allowed(context.fileno(), now=trigger - 3)


def test_rejected_recovery_does_not_fence_older_follower(installed_swarm_follower):
    from src.swarm_runtime_state import swarm_reentry_allowed

    communicator, config, context = installed_swarm_follower
    config.arm_set_failure("mission")
    with pytest.raises(CommandInstallationRejected) as failure:
        communicator.process_command({
            "mission_type": Mission.HOLD.value,
            "trigger_time": 0,
            "command_id": "rejected-local-recovery",
        })

    assert failure.value.phase == "config_commit"
    assert config.current_command_id == "older-swarm-follower"
    assert swarm_reentry_allowed(context.fileno())


def test_installed_nonflight_command_leaves_reentry_permission_intact(installed_swarm_follower):
    from src.swarm_runtime_state import swarm_reentry_allowed

    communicator, _, context = installed_swarm_follower
    result = communicator.process_command({
        "mission_type": Mission.TEST_LED.value,
        "trigger_time": 0,
        "command_id": "local-led-test",
    })

    assert result.committed
    assert swarm_reentry_allowed(context.fileno())


def test_committed_immediate_hold_disables_reentry_in_existing_hold(installed_swarm_follower):
    from src.swarm_runtime_state import swarm_reentry_allowed

    communicator, _, context = installed_swarm_follower
    result = communicator.process_command({
        "mission_type": Mission.HOLD.value,
        "trigger_time": 0,
        "command_id": "deliberate-local-hold",
    })

    assert result.committed
    # The previous follower can already be in Hold, so no fresh mode
    # transition is required to observe the deliberate replacement.
    assert not swarm_reentry_allowed(context.fileno())


def test_read_only_state_preserves_reentry_and_cancel_fences_before_teardown(
    installed_swarm_follower, test_client, mock_drone_config, mock_drone_communicator,
):
    from unittest.mock import AsyncMock

    from src.swarm_runtime_state import swarm_reentry_allowed

    _, config, context = installed_swarm_follower
    mock_drone_config.mission = config.mission
    mock_drone_config.state = config.state
    mock_drone_config.current_command_id = config.current_command_id

    reentry_at_teardown = []

    async def teardown(message):
        reentry_at_teardown.append(swarm_reentry_allowed(context.fileno()))
        return True, message

    cancel_helper = AsyncMock(side_effect=teardown)
    mock_drone_config.drone_setup = SimpleNamespace(
        supersede_swarm_recovery=config.drone_setup.supersede_swarm_recovery,
        cancel_active_command=cancel_helper,
    )

    status = test_client.get("/api/v1/drone/state")
    assert status.status_code == 200
    assert swarm_reentry_allowed(context.fileno())

    cancel = test_client.post("/api/v1/drone/commands", json={
        "mission_type": Mission.NONE.value,
        "trigger_time": 0,
        "command_id": "cancel-swarm",
    })

    assert cancel.status_code == 200
    assert cancel.json()["status"] == "accepted"
    cancel_helper.assert_awaited_once()
    assert reentry_at_teardown == [False]
    mock_drone_communicator.process_command.assert_not_called()


def test_later_scheduled_recovery_cannot_revive_already_superseded_follower(
    installed_swarm_follower,
):
    import time

    from src.swarm_runtime_state import swarm_reentry_allowed

    communicator, _, context = installed_swarm_follower
    immediate = communicator.process_command({
        "mission_type": Mission.HOLD.value,
        "trigger_time": 0,
        "command_id": "deliberate-local-hold",
    })
    scheduled = communicator.process_command({
        "mission_type": Mission.LAND.value,
        "trigger_time": int(time.time()) + 60,
        "command_id": "scheduled-local-land",
    })

    assert immediate.committed and scheduled.committed
    assert not swarm_reentry_allowed(context.fileno())
