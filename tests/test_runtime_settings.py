"""Tests for typed runtime settings helpers."""

from __future__ import annotations

import importlib
import os
import runpy
import subprocess
from pathlib import Path

import pytest

from src.settings.deployment_profile import load_deployment_profile
from src.settings.env_registry import load_env_registry
from src.settings.identity import resolve_hw_id_info
from src.settings.runtime import resolve_runtime_mode


@pytest.mark.parametrize('position,velocity,expected', [
    ('0.8', '0.2', (0.8, 0.2)), ('0', '0', (0, 0)),
    ('nan', 'inf', (0.5, 0.35)), ('-1', 'invalid', (0.5, 0.35)),
])
def test_follower_gains_read_validated_registry_values(monkeypatch, tmp_path, position, velocity, expected):
    monkeypatch.setenv('MDS_LOCAL_ENV_FILE', str(tmp_path / 'absent.env'))
    monkeypatch.setenv('MDS_SMART_SWARM_POSITION_GAIN', position)
    monkeypatch.setenv('MDS_SMART_SWARM_VELOCITY_GAIN', velocity)
    params = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'src/params.py'))['Params']
    assert (params.SMART_SWARM_POSITION_GAIN, params.SMART_SWARM_KV) == expected


@pytest.mark.parametrize('suffix,default', [
    ('HORIZONTAL_SPEED_M_S', 5.0), ('VERTICAL_SPEED_M_S', 0.75),
    ('ACCELERATION_M_S2', 1.0), ('JERK_M_S3', 2.0),
])
@pytest.mark.parametrize('value', ['0.4', '0', '-1', 'nan', 'inf', 'invalid'])
def test_follower_motion_envelope_keeps_existing_runtime_validation(monkeypatch, tmp_path, suffix, default, value):
    monkeypatch.setenv('MDS_LOCAL_ENV_FILE', str(tmp_path / 'absent.env'))
    attr = 'SMART_SWARM_MAX_' + suffix
    monkeypatch.setenv('MDS_' + attr, value)
    params = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'src/params.py'))['Params']
    assert getattr(params, attr) == (0.4 if value == '0.4' else default)


@pytest.mark.parametrize('value,expected', [('12.5', 12.5), ('0', 10), ('nan', 10), ('inf', 10), ('invalid', 10)])
def test_show_preparation_setting_does_not_change_other_timing_contracts(monkeypatch, tmp_path, value, expected):
    monkeypatch.setenv('MDS_LOCAL_ENV_FILE', str(tmp_path / 'absent.env'))
    monkeypatch.setenv('MDS_SYNCHRONIZED_SHOW_PREPARATION_SEC', value)
    params = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'src/params.py'))['Params']
    assert params.SYNCHRONIZED_SHOW_PREPARATION_SEC == expected
    assert params.trigger_sooner_seconds == 4
    assert params.SYNCHRONIZED_MISSION_LATE_START_TOLERANCE_SEC == 1


@pytest.mark.parametrize('wait,stable,expected', [
    ('20', '2', (20, 2)), ('0', '1', (10, 1)), ('10', '10', (10, 1)),
    ('nan', '1', (10, 1)), ('10', 'inf', (10, 1)), ('-1', '1', (10, 1)),
])
def test_recovery_timing_cannot_fail_before_protective_hold(monkeypatch, tmp_path, wait, stable, expected):
    monkeypatch.setenv('MDS_LOCAL_ENV_FILE', str(tmp_path / 'absent.env'))
    monkeypatch.setenv('MDS_SMART_SWARM_LEADER_RECOVERY_WAIT_SEC', wait)
    monkeypatch.setenv('MDS_SMART_SWARM_LEADER_RECOVERY_STABLE_SEC', stable)
    params = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'src/params.py'))['Params']
    assert (params.SMART_SWARM_LEADER_RECOVERY_WAIT_SEC, params.SMART_SWARM_LEADER_RECOVERY_STABLE_SEC) == expected


@pytest.mark.parametrize('value,expected', [('4', 4), ('0', 5), ('nan', 5), ('0.5', 5), ('2.5', 5)])
def test_hard_stale_timing_is_configurable_and_consistent(monkeypatch, tmp_path, value, expected):
    monkeypatch.setenv('MDS_LOCAL_ENV_FILE', str(tmp_path / 'absent.env'))
    monkeypatch.setenv('MDS_SMART_SWARM_HARD_STALE_TIMEOUT_SEC', value)
    params = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'src/params.py'))['Params']
    assert params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC == expected
    assert params.SMART_SWARM_SOURCE_MAX_AGE_SEC == 1.5
    assert params.SMART_SWARM_MOTION_CONFIDENCE_FULL_SEC == 2.5
    assert params.SMART_SWARM_OWN_STATE_HARD_STALE_TIMEOUT_SEC == 2.5
    assert params.SMART_SWARM_STREAM_PREDICT_GRACE_SEC == 2.5


def test_resolve_runtime_mode_prefers_mds_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("MDS_MODE", "real")
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(tmp_path / "missing.env"))

    result = resolve_runtime_mode()

    assert result.mode == "real"
    assert result.sim_mode is False
    assert result.source == "env:MDS_MODE"


def test_resolve_runtime_mode_defaults_to_sitl_when_env_missing(monkeypatch, tmp_path):
    monkeypatch.delenv("MDS_MODE", raising=False)
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(tmp_path / "missing.env"))

    result = resolve_runtime_mode()

    assert result.mode == "sitl"
    assert result.sim_mode is True
    assert result.source == "default:sitl"


def test_resolve_runtime_mode_ignores_legacy_marker_when_env_missing(monkeypatch, tmp_path):
    monkeypatch.delenv("MDS_MODE", raising=False)
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "real.mode").write_text("", encoding="utf-8")

    result = resolve_runtime_mode()

    assert result.mode == "sitl"
    assert result.source == "default:sitl"


def test_resolve_runtime_mode_reads_canonical_mode_from_local_env(monkeypatch, tmp_path):
    monkeypatch.delenv("MDS_MODE", raising=False)
    local_env = tmp_path / "local.env"
    local_env.write_text("MDS_MODE=real\n", encoding="utf-8")
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(local_env))

    result = resolve_runtime_mode()

    assert result.mode == "real"
    assert result.sim_mode is False
    assert result.source == "env:MDS_MODE"


def test_resolve_hw_id_info_prefers_node_identity_manifest(monkeypatch, tmp_path):
    monkeypatch.delenv("MDS_HW_ID", raising=False)
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(tmp_path / "missing.env"))
    identity_file = tmp_path / "node_identity.json"
    identity_file.write_text('{"hw_id": 44, "node_uuid": "node-1"}', encoding="utf-8")
    monkeypatch.setenv("MDS_NODE_IDENTITY_FILE", str(identity_file))

    result = resolve_hw_id_info()

    assert result.hw_id == 44
    assert result.source == "file:node_identity"
    assert result.node_uuid == "node-1"


def test_resolve_hw_id_info_reads_mds_hw_id_from_local_env(monkeypatch, tmp_path):
    monkeypatch.delenv("MDS_HW_ID", raising=False)
    local_env = tmp_path / "local.env"
    local_env.write_text("MDS_HW_ID=71\n", encoding="utf-8")
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(local_env))
    monkeypatch.setenv("MDS_NODE_IDENTITY_FILE", str(tmp_path / "missing-identity.json"))

    result = resolve_hw_id_info()

    assert result.hw_id == 71
    assert result.source == "env:MDS_HW_ID"


def test_preloaded_local_env_does_not_leak_injected_values_across_paths(monkeypatch, tmp_path):
    monkeypatch.delenv("MDS_HW_ID", raising=False)
    monkeypatch.delenv("MDS_MODE", raising=False)
    monkeypatch.setenv("MDS_NODE_IDENTITY_FILE", str(tmp_path / "missing-identity.json"))

    first_env = tmp_path / "first.env"
    first_env.write_text("MDS_HW_ID=71\nMDS_MODE=real\n", encoding="utf-8")
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(first_env))
    first_result = resolve_hw_id_info()
    assert first_result.hw_id == 71

    second_env = tmp_path / "second.env"
    second_env.write_text("", encoding="utf-8")
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(second_env))

    second_result = resolve_hw_id_info()
    assert second_result.hw_id is None
    assert second_result.source == "missing"


def test_resolve_runtime_mode_invalid_env_defaults_to_sitl(monkeypatch, tmp_path):
    monkeypatch.setenv("MDS_MODE", "unexpected")
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(tmp_path / "missing.env"))

    result = resolve_runtime_mode()

    assert result.mode == "sitl"
    assert result.source == "default:sitl"


def test_load_deployment_profile_reads_git_tracked_defaults(monkeypatch, tmp_path):
    profile_file = tmp_path / "deployment.env"
    profile_file.write_text(
        "\n".join(
            [
                "MDS_DEFAULT_PROFILE_ID=customer-alpha",
                "MDS_DEFAULT_REPO_SLUG=demo/customer-mds",
                "MDS_DEFAULT_REPO_URL_HTTPS=https://github.com/demo/customer-mds.git",
                "MDS_DEFAULT_REPO_URL_SSH=git@github.com:demo/customer-mds.git",
                "MDS_DEFAULT_BRANCH=release-candidate",
                "MDS_DEFAULT_REAL_GCS_IP=10.0.0.55",
                "MDS_DEFAULT_SITL_GCS_IP=172.30.0.1",
                "MDS_DEFAULT_GCS_API_PORT=5050",
                "MDS_DEFAULT_DASHBOARD_PORT=3035",
                "MDS_DEFAULT_DRONE_API_PORT=7075",
                "MDS_DEFAULT_DOCKER_IMAGE=customer-mds-sitl:latest",
                "MDS_DEFAULT_CONNECTIVITY_BACKEND=smart-wifi-manager",
                "MDS_DEFAULT_SMART_WIFI_MANAGER_REPO_URL_HTTPS=https://github.com/demo/smart-wifi-manager.git",
                "MDS_DEFAULT_SMART_WIFI_MANAGER_REF=v1.2.3",
                "MDS_DEFAULT_SMART_WIFI_MANAGER_MODE=fleet-merge",
                "MDS_DEFAULT_SMART_WIFI_MANAGER_IMPORT_MODE=merge",
                "MDS_DEFAULT_SMART_WIFI_MANAGER_INSTALL_DIR=/opt/demo-smartwifi",
                "MDS_DEFAULT_SMART_WIFI_MANAGER_DASHBOARD_LISTEN=0.0.0.0:9080",
                "MDS_DEFAULT_SMART_WIFI_MANAGER_PROFILE_PATH=deployment/connectivity/demo/profile.json",
                "MDS_DEFAULT_MAVLINK_MANAGEMENT_MODE=fleet-merge",
                "MDS_DEFAULT_MAVLINK_ANYWHERE_REPO_URL_HTTPS=https://github.com/demo/mavlink-anywhere.git",
                "MDS_DEFAULT_MAVLINK_ANYWHERE_REF=v9.9.9",
                "MDS_DEFAULT_MAVLINK_ANYWHERE_INSTALL_DIR=/opt/demo-mavlink",
                "MDS_DEFAULT_MAVLINK_ANYWHERE_DASHBOARD_LISTEN=0.0.0.0:9070",
                "MDS_DEFAULT_MAVLINK_ANYWHERE_SKIP_DASHBOARD=true",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MDS_DEPLOYMENT_PROFILE_FILE", str(profile_file))

    profile = load_deployment_profile()

    assert profile.profile_id == "customer-alpha"
    assert profile.repo_owner == "demo"
    assert profile.repo_url_https == "https://github.com/demo/customer-mds.git"
    assert profile.repo_url_ssh == "git@github.com:demo/customer-mds.git"
    assert profile.branch == "release-candidate"
    assert profile.real_gcs_ip == "10.0.0.55"
    assert profile.sitl_gcs_ip == "172.30.0.1"
    assert profile.gcs_api_port == 5050
    assert profile.dashboard_port == 3035
    assert profile.drone_api_port == 7075
    assert profile.docker_image == "customer-mds-sitl:latest"
    assert profile.connectivity_backend == "smart-wifi-manager"
    assert profile.smart_wifi_manager_repo_url_https == "https://github.com/demo/smart-wifi-manager.git"
    assert profile.smart_wifi_manager_ref == "v1.2.3"
    assert profile.smart_wifi_manager_mode == "fleet-merge"
    assert profile.smart_wifi_manager_import_mode == "merge"
    assert profile.smart_wifi_manager_install_dir == "/opt/demo-smartwifi"
    assert profile.smart_wifi_manager_dashboard_listen == "0.0.0.0:9080"
    assert profile.smart_wifi_manager_profile_path == "deployment/connectivity/demo/profile.json"
    assert profile.mavlink_management_mode == "fleet-merge"
    assert profile.mavlink_anywhere_repo_url_https == "https://github.com/demo/mavlink-anywhere.git"
    assert profile.mavlink_anywhere_ref == "v9.9.9"
    assert profile.mavlink_anywhere_install_dir == "/opt/demo-mavlink"
    assert profile.mavlink_anywhere_dashboard_listen == "0.0.0.0:9070"
    assert profile.mavlink_anywhere_skip_dashboard is True


@pytest.mark.parametrize("profile_kind", ["shipped", "missing", "legacy", "custom"])
def test_native_manager_pins_agree_across_deployment_sources(monkeypatch, tmp_path, profile_kind):
    repo_root = Path(__file__).resolve().parents[1]
    profile_file = tmp_path / "defaults.env"
    expected = ("v2.4.2", "v3.1.3")
    if profile_kind == "shipped":
        profile_file = repo_root / "deployment" / "defaults.env"
    elif profile_kind == "legacy":
        profile_file.write_text("MDS_DEFAULT_PROFILE_ID=legacy\n", encoding="utf-8")
    elif profile_kind == "custom":
        expected = ("wifi-custom", "router-custom")
        profile_file.write_text(
            "MDS_DEFAULT_SMART_WIFI_MANAGER_REF=wifi-custom\n"
            "MDS_DEFAULT_MAVLINK_ANYWHERE_REF=router-custom\n",
            encoding="utf-8",
        )
    monkeypatch.setenv("MDS_DEPLOYMENT_PROFILE_FILE", str(profile_file))
    profile = load_deployment_profile()
    shell = subprocess.run(
        [
            "bash", "-c",
            'source "$1" && printf "%s\\n" "$MDS_DEFAULT_SMART_WIFI_MANAGER_REF" "$MDS_DEFAULT_MAVLINK_ANYWHERE_REF"',
            "bash", str(repo_root / "tools" / "load_deployment_profile.sh"),
        ],
        env={"PATH": os.environ["PATH"], "MDS_DEPLOYMENT_PROFILE_FILE": str(profile_file)},
        capture_output=True,
        check=True,
        text=True,
        timeout=5,
    )
    assert {
        "python": (profile.smart_wifi_manager_ref, profile.mavlink_anywhere_ref),
        "shell": tuple(shell.stdout.splitlines()),
    } == {"python": expected, "shell": expected}
    if profile_kind == "shipped":
        registry = load_env_registry()
        for prefix in ("MDS_DEFAULT_", "MDS_"):
            assert tuple(registry.require(prefix + name).default for name in (
                "SMART_WIFI_MANAGER_REF", "MAVLINK_ANYWHERE_REF",
            )) == expected


def test_params_use_deployment_profile_defaults_when_runtime_env_is_absent(monkeypatch, tmp_path):
    monkeypatch.delenv("MDS_REPO_URL", raising=False)
    monkeypatch.delenv("MDS_BRANCH", raising=False)
    monkeypatch.delenv("MDS_GCS_IP", raising=False)
    monkeypatch.delenv("MDS_GCS_API_PORT", raising=False)
    monkeypatch.delenv("MDS_MODE", raising=False)
    monkeypatch.setenv("MDS_LOCAL_ENV_FILE", str(tmp_path / "missing-local.env"))

    profile_file = tmp_path / "deployment.env"
    profile_file.write_text(
        "\n".join(
            [
                "MDS_DEFAULT_REPO_SLUG=demo/customer-mds",
                "MDS_DEFAULT_REPO_URL_HTTPS=https://github.com/demo/customer-mds.git",
                "MDS_DEFAULT_REPO_URL_SSH=git@github.com:demo/customer-mds.git",
                "MDS_DEFAULT_BRANCH=release-candidate",
                "MDS_DEFAULT_REAL_GCS_IP=10.0.0.55",
                "MDS_DEFAULT_SITL_GCS_IP=172.30.0.1",
                "MDS_DEFAULT_GCS_API_PORT=5050",
                "MDS_DEFAULT_DRONE_API_PORT=7075",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MDS_DEPLOYMENT_PROFILE_FILE", str(profile_file))

    import src.params as params_module

    params_module = importlib.reload(params_module)

    assert params_module.Params.GIT_REPO_URL == "git@github.com:demo/customer-mds.git"
    assert params_module.Params.GIT_BRANCH == "release-candidate"
    assert params_module.Params.GCS_IP == "172.30.0.1"
    assert params_module.Params.gcs_api_port == 5050
    assert params_module.Params.drone_api_port == 7075
