# tests/test_gcs_api_http.py
"""
GCS API HTTP Endpoint Tests
============================
Comprehensive test suite for GCS Server FastAPI HTTP endpoints.

Tests all major endpoint categories:
- Health & System endpoints
- Configuration management
- Telemetry retrieval
- Heartbeat handling
- Origin management
- Show import and management
- Git operations
- Swarm trajectory management

Author: MAVSDK Drone Show Test Team
Last Updated: 2025-12-27
"""

import asyncio
import pytest
import json
import time
import tempfile
import os
import signal
import sys
import zipfile
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch, MagicMock
from io import BytesIO

# Mock signal.signal BEFORE any imports that might use it
_original_signal = signal.signal
def _safe_signal(sig, handler):
    """Safe signal registration that works in threads"""
    try:
        return _original_signal(sig, handler)
    except ValueError:
        # In a thread, just return None
        return None

signal.signal = _safe_signal

# Path configuration is handled by conftest.py

from tests.conftest import SyncASGITestClient
from tests.helpers.command_submission import DeferredSubmissionCoordinator


# Mock the background services before importing the app
@pytest.fixture(autouse=True)
def mock_background_services():
    """Mock background services to prevent actual polling during tests"""
    with patch('app_fastapi.BackgroundServices') as mock_services:
        mock_instance = Mock()
        mock_instance.start = Mock()
        mock_instance.stop = Mock()
        mock_services.return_value = mock_instance
        yield mock_services


@pytest.fixture
def mock_config():
    """Mock drone configuration"""
    return [
        {
            'pos_id': 1,
            'hw_id': '1',
            'ip': '192.168.1.101',
            'mavlink_port': 14540
        },
        {
            'pos_id': 2,
            'hw_id': '2',
            'ip': '192.168.1.102',
            'mavlink_port': 14541
        }
    ]


@pytest.fixture
def mock_telemetry_data():
    """Mock telemetry data for all drones - mirrors live storage with int keys and ids."""
    return {
        1: {
            'pos_id': 0,
            'hw_id': 1,
            'state': 'idle',
            'mission': 0,
            'last_mission': 0,
            'trigger_time': 0,
            'flight_mode': 65536,
            'base_mode': 81,
            'system_status': 4,
            'is_armed': False,
            'is_ready_to_arm': True,
            'home_position_set': True,
            'readiness_status': 'ready',
            'readiness_summary': 'Ready to fly',
            'readiness_checks': [
                {
                    'id': 'px4',
                    'label': 'PX4 arming report',
                    'ready': True,
                    'detail': 'No active PX4 preflight blockers',
                }
            ],
            'preflight_blockers': [],
            'preflight_warnings': [],
            'status_messages': [],
            'preflight_last_update': 1700000000000,
            'battery_voltage': 12.6,
            'position_lat': 35.123456,
            'position_long': -120.654321,
            'position_alt': 488.5,
            'velocity_north': 0.0,
            'velocity_east': 0.0,
            'velocity_down': 0.0,
            'yaw': 180.0,
            'follow_mode': 0,
            'update_time': '2026-03-21 12:00:00',
            'hdop': 0.8,
            'vdop': 1.1,
            'gps_fix_type': 3,
            'satellites_visible': 12,
            'ip': '192.168.1.101',
            'heartbeat_last_seen': 1700000000000,
            'heartbeat_network_info': {},
            'heartbeat_first_seen': 1699999999000,
            'timestamp': 1700000000000,
        },
        2: {
            'pos_id': 1,
            'hw_id': 2,
            'state': 'idle',
            'mission': 0,
            'last_mission': 0,
            'trigger_time': 0,
            'flight_mode': 65536,
            'base_mode': 81,
            'system_status': 4,
            'is_armed': False,
            'is_ready_to_arm': False,
            'home_position_set': True,
            'readiness_status': 'blocked',
            'readiness_summary': 'Preflight Fail: ekf2 missing data',
            'readiness_checks': [
                {
                    'id': 'px4',
                    'label': 'PX4 arming report',
                    'ready': False,
                    'detail': '1 active PX4 preflight blocker(s)',
                }
            ],
            'preflight_blockers': [
                {
                    'source': 'px4',
                    'severity': 'error',
                    'message': 'Preflight Fail: ekf2 missing data',
                    'timestamp': 1700000000000,
                }
            ],
            'preflight_warnings': [],
            'status_messages': [],
            'preflight_last_update': 1700000000000,
            'battery_voltage': 12.4,
            'position_lat': 35.123457,
            'position_long': -120.654322,
            'position_alt': 488.6,
            'velocity_north': 0.0,
            'velocity_east': 0.0,
            'velocity_down': 0.0,
            'yaw': 180.0,
            'follow_mode': 0,
            'update_time': '2026-03-21 12:00:00',
            'hdop': 1.2,
            'vdop': 1.5,
            'gps_fix_type': 3,
            'satellites_visible': 10,
            'ip': '192.168.1.102',
            'heartbeat_last_seen': 1700000000000,
            'heartbeat_network_info': {},
            'heartbeat_first_seen': 1699999999000,
            'timestamp': 1700000000000,
        }
    }


@pytest.fixture
def mock_origin():
    """Mock origin data"""
    return {
        'lat': 35.123456,
        'lon': -120.654321,
        'alt': 488.0,
        'timestamp': '2025-11-22T12:00:00',
        'alt_source': 'manual'
    }


@pytest.fixture
def test_client(mock_config, mock_telemetry_data):
    """Create FastAPI test client with mocked dependencies"""
    with patch('app_fastapi.load_config', return_value=mock_config):
        with patch('app_fastapi.telemetry_data_all_drones', mock_telemetry_data):
            from app_fastapi import app
            client = SyncASGITestClient(app)
            yield client


# ============================================================================
# Health & System Tests
# ============================================================================

class TestHealthEndpoints:
    """Test health check and system status endpoints"""

    def test_ping_endpoint(self, test_client):
        """Test /ping health check endpoint"""
        response = test_client.get("/ping")
        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'ok'
        assert 'timestamp' in data

    def test_health_endpoint(self, test_client):
        """Test /health health check endpoint"""
        response = test_client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'ok'
        assert 'timestamp' in data
        assert isinstance(data['uptime_seconds'], (int, float))
        assert data['uptime_seconds'] >= 0
        assert data["running_software"]["launch_id"]

    def test_cors_echoes_allowed_origin_for_credentialed_dashboard_requests(self, test_client):
        """Credentialed dashboard requests must not receive wildcard CORS."""
        origin = "http://127.0.0.1:3130"

        response = test_client.get("/ping", headers={"Origin": origin})

        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == origin
        assert response.headers["access-control-allow-credentials"] == "true"
        exposed = {value.strip().lower() for value in
                   response.headers["access-control-expose-headers"].split(",")}
        assert "*" not in exposed
        assert {"x-mds-server-time", "content-disposition", "content-length",
                "x-mds-export-records", "x-mds-export-skipped",
                "x-mds-export-scope"} <= exposed


class TestGlobalHttpErrorBoundary:
    """Exercise the real app-level 5xx detail sanitizer."""

    @staticmethod
    def _request(path: str):
        from starlette.requests import Request

        return Request(
            {
                "type": "http",
                "method": "GET",
                "path": path,
                "raw_path": path.encode("utf-8"),
                "query_string": b"",
                "headers": [],
                "scheme": "http",
                "server": ("testserver", 80),
                "client": ("testclient", 50000),
            }
        )

    def test_preserves_canonical_typed_ulog_stage(self, monkeypatch):
        import app_fastapi
        from starlette.exceptions import HTTPException as StarletteHTTPException

        detail = {
            "code": "ulog_transport_timeout",
            "error": "ulog_transport_timeout",
            "message": "Timed out opening the node-local MAVSDK RPC channel.",
            "stage": "mavsdk_rpc_connect",
            "timeout_seconds": 5.0,
            "retryable": True,
        }
        monkeypatch.setattr(app_fastapi, "log_system_error", Mock())

        response = asyncio.run(
            app_fastapi.http_error_handler(
                self._request("/api/logs/drone/1/ulog/files/103/summary"),
                StarletteHTTPException(status_code=504, detail=detail),
            )
        )
        payload = json.loads(response.body)

        assert response.status_code == 504
        assert payload["detail"] == detail
        assert payload["detail"]["stage"] == "mavsdk_rpc_connect"

    def test_redacts_arbitrary_5xx_dict_without_canonical_code(self, monkeypatch):
        import app_fastapi
        from starlette.exceptions import HTTPException as StarletteHTTPException

        monkeypatch.setattr(app_fastapi, "log_system_error", Mock())
        response = asyncio.run(
            app_fastapi.http_error_handler(
                self._request("/unsafe"),
                StarletteHTTPException(
                    status_code=500,
                    detail={"error": "raw_internal", "message": "private traceback"},
                ),
            )
        )
        payload = json.loads(response.body)

        assert response.status_code == 500
        assert "detail" not in payload


class TestSwarmTrajectoryPolicyEndpoint:
    """Test Swarm Trajectory runtime policy endpoint."""

    def test_returns_runtime_policy_from_params(self, test_client):
        response = test_client.get("/api/v1/swarm-trajectories/policy")

        assert response.status_code == 200
        payload = response.json()
        assert payload["success"] is True
        assert payload["policy"]["speed"]["absolute_max"] == pytest.approx(20.0)
        assert payload["policy"]["timing"]["derived_time_step_s"] == pytest.approx(0.1)
        assert payload["policy"]["terrain"]["default_safe_clearance_m"] >= payload["policy"]["terrain"]["min_safe_clearance_m"]


class TestBackgroundTelemetryHelpers:
    """Test live telemetry shaping used by the FastAPI background poller."""

    def test_build_background_telemetry_record_merges_heartbeat_metadata(self):
        from app_fastapi import _build_background_telemetry_record, last_heartbeats

        with patch.dict(last_heartbeats, {
            '1': {
                'timestamp': 1700000000123,
                'first_seen': 1699999999.0,
                'network_info': {'reachable': True},
            }
        }, clear=True):
            payload = _build_background_telemetry_record(
                1,
                '192.168.1.101',
                {
                    'hw_id': 1,
                    'position_lat': 35.123456,
                    'position_long': -120.654321,
                    'position_alt': 488.5,
                    'timestamp': 1700000000999,
                },
            )

        assert payload['hw_id'] == '1'
        assert payload['ip'] == '192.168.1.101'
        assert payload['heartbeat_last_seen'] == 1700000000123
        assert payload['heartbeat_first_seen'] == 1699999999000
        assert payload['heartbeat_network_info'] == {'reachable': True}
        assert payload['altitude_report']['source'] == 'absolute_msl'
        assert payload['altitude_display_m'] == pytest.approx(488.5)
        assert payload['altitude_source'] == 'absolute_msl'

    def test_build_background_telemetry_record_adds_altitude_report_for_legacy_dgps_payload(self):
        from app_fastapi import _build_background_telemetry_record

        payload = _build_background_telemetry_record(
            2,
            '192.168.1.102',
            {
                'hw_id': 2,
                'position_lat': 35.123456,
                'position_long': -120.654321,
                'position_alt': 153.388,
                'gps_fix_type': 4,
                'gps_raw_valid': True,
                'timestamp': int(time.time() * 1000),
                'telemetry_timestamp_ms': int(time.time() * 1000),
                'update_time': int(time.time()),
            },
        )

        assert payload['gps_fix_type'] == 4
        assert payload['global_position_timestamp_ms'] == 0
        assert payload['global_position_age_ms'] is None
        assert payload['altitude_report']['available'] is True
        assert payload['altitude_report']['source'] == 'absolute_msl'
        assert payload['altitude_display_m'] == pytest.approx(153.388)

    def test_background_telemetry_rejects_legacy_relative_and_distance_without_px4_home(self):
        from app_fastapi import _build_background_telemetry_record

        now_ms = int(time.time() * 1000)
        payload = _build_background_telemetry_record(
            2,
            '192.168.1.102',
            {
                'hw_id': 2,
                'position_lat': 35.123456,
                'position_long': -120.654321,
                'position_alt': 62.5,
                'global_position_valid': True,
                'global_position_timestamp_ms': now_ms,
                'home_position_set': False,
                'distance_to_home_m': 18.4,
                'relative_altitude_m': 62.5,
                'local_position_down': -1.25,
                'local_position_time_boot_ms': 1200,
                'local_position_timestamp_ms': now_ms,
                'altitude_report': {
                    'display_m': 62.5,
                    'source': 'relative_home',
                    'relative_home_m': 62.5,
                },
                'timestamp': now_ms,
                'update_time': now_ms // 1000,
            },
        )

        assert payload['distance_to_home_m'] is None
        assert payload['relative_altitude_m'] is None
        assert payload['altitude_report']['sources']['relative_home']['valid'] is False
        assert payload['altitude_source'] == 'local_ned'
        assert payload['altitude_display_m'] == pytest.approx(1.25)

    def test_build_background_telemetry_record_marks_stale_local_feed_unavailable(self):
        from app_fastapi import _build_background_telemetry_record, last_heartbeats

        stale_update_time = int(time.time()) - 45

        with patch.dict(last_heartbeats, {
            '2': {
                'timestamp': 1700000001123,
                'first_seen': 1700000000.0,
                'network_info': {'reachable': True},
            }
        }, clear=True):
            payload = _build_background_telemetry_record(
                2,
                '192.168.1.102',
                {
                    'hw_id': 2,
                    'position_lat': 35.123456,
                    'position_long': -120.654321,
                    'position_alt': 488.5,
                    'update_time': stale_update_time,
                    'is_ready_to_arm': True,
                    'readiness_status': 'ready',
                    'readiness_summary': 'Ready to fly',
                },
            )

        assert payload['telemetry_available'] is False
        assert 'stale' in payload['telemetry_error'].lower()
        assert payload['is_ready_to_arm'] is False
        assert payload['readiness_status'] == 'unknown'
        assert payload['preflight_blockers']
        assert payload['global_position_valid'] is True
        assert payload['position_unavailable_reason'] is None

    def test_build_background_unavailable_record_preserves_identity(self):
        from app_fastapi import _build_background_unavailable_record, last_heartbeats

        existing = {
            'hw_id': '101',
            'pos_id': 101,
            'position_lat': 48.1234,
            'position_long': 2.1234,
            'position_alt': 42.0,
            'battery_voltage': 15.2,
            'update_time': int(time.time()) - 10,
            'is_armed': True,
            'readiness_status': 'ready',
            'readiness_summary': 'Ready to fly',
        }

        with patch.dict(last_heartbeats, {
            '101': {
                'timestamp': 1700000000123,
                'first_seen': 1699999999.0,
                'network_info': {'reachable': True},
            }
        }, clear=True):
            payload = _build_background_unavailable_record(
                hw_id='101',
                pos_id=101,
                ip='198.51.100.11',
                error_message='Unable to reach the drone telemetry endpoint.',
                existing=existing,
            )

        assert payload['hw_id'] == '101'
        assert payload['pos_id'] == 101
        assert payload['ip'] == '198.51.100.11'
        assert payload['position_lat'] == pytest.approx(48.1234)
        assert payload['battery_voltage'] == pytest.approx(15.2)
        assert payload['telemetry_available'] is False
        assert 'Unable to reach' in payload['telemetry_error']
        assert payload['heartbeat_last_seen'] == 1700000000123
        assert payload['heartbeat_network_info'] == {'reachable': True}
        assert payload['global_position_valid'] is True
        assert payload['position_unavailable_reason'] is None

    def test_build_background_unavailable_record_does_not_treat_zero_zero_as_map_position(self):
        from app_fastapi import _build_background_unavailable_record

        payload = _build_background_unavailable_record(
            hw_id='2',
            pos_id=2,
            ip='198.51.100.12',
            error_message='Unable to reach the drone telemetry endpoint.',
            existing={
                'hw_id': '2',
                'pos_id': 2,
                'position_lat': 0.0,
                'position_long': 0.0,
                'position_alt': 0.0,
                'gps_fix_type': 3,
                'satellites_visible': 5,
            },
        )

        assert payload['global_position_valid'] is False
        assert payload['distance_to_home_m'] is None
        assert 'global position' in payload['position_unavailable_reason'].lower()
        assert payload['altitude_report']['available'] is False
        assert payload['altitude_display_m'] is None

    def test_background_services_apply_drone_targets_seeds_placeholders_and_prunes_removed(self):
        module_path = Path(__file__).resolve().parents[1] / "gcs-server" / "app_fastapi.py"
        spec = importlib.util.spec_from_file_location("app_fastapi_real_targets_test", module_path)
        assert spec is not None and spec.loader is not None
        real_app = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = real_app
        spec.loader.exec_module(real_app)

        service = real_app.BackgroundServices()
        real_app.telemetry_data_all_drones.clear()
        real_app.git_status_data_all_drones.clear()

        real_app.telemetry_data_all_drones['old'] = {'hw_id': 'old', 'pos_id': 9, 'ip': '10.0.0.9'}
        real_app.git_status_data_all_drones['old'] = {'branch': 'main'}

        summary = service.apply_drone_targets([
            {'hw_id': 101, 'pos_id': 101, 'ip': '198.51.100.11'},
        ])

        assert summary == {'managed': 1, 'added': 1, 'removed': 0}
        assert '101' in real_app.telemetry_data_all_drones
        assert real_app.telemetry_data_all_drones['101']['telemetry_available'] is False
        assert real_app.telemetry_data_all_drones['101']['pos_id'] == 101

        summary = service.apply_drone_targets([])

        assert summary == {'managed': 0, 'added': 0, 'removed': 1}
        assert '101' not in real_app.telemetry_data_all_drones
        assert 'old' not in real_app.telemetry_data_all_drones
        assert 'old' not in real_app.git_status_data_all_drones


# ============================================================================
# Configuration Tests
# ============================================================================

class TestConfigurationEndpoints:
    """Test drone configuration endpoints"""

    def test_get_config(self, test_client, mock_config):
        """Test GET /api/v1/config/fleet"""
        response = test_client.get("/api/v1/config/fleet")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 2
        assert data[0]['pos_id'] == 1
        assert data[0]['hw_id'] == '1'

    @patch('app_fastapi.save_config')
    @patch('app_fastapi.validate_and_process_config')
    def test_save_config(self, mock_validate, mock_save, test_client, mock_config):
        """Test PUT /api/v1/config/fleet"""
        mock_validate.return_value = {'updated_config': mock_config}

        response = test_client.request("PUT", "/api/v1/config/fleet", json=mock_config)
        assert response.status_code == 200
        data = response.json()
        assert data['success'] == True
        assert 'updated_count' in data

    @patch('app_fastapi.reconcile_background_services', new_callable=AsyncMock)
    @patch('app_fastapi.save_config')
    @patch('app_fastapi.validate_and_process_config')
    def test_save_config_reconciles_background_services(self, mock_validate, mock_save, mock_reconcile, test_client, mock_config):
        mock_validate.return_value = {'updated_config': mock_config}

        response = test_client.request("PUT", "/api/v1/config/fleet", json=mock_config)

        assert response.status_code == 200
        mock_save.assert_called_once()
        mock_reconcile.assert_awaited_once()

    @patch('app_fastapi.validate_and_process_config')
    def test_validate_config(self, mock_validate, test_client, mock_config):
        """Test POST /api/v1/config/fleet/validation"""
        mock_validate.return_value = {
            'updated_config': mock_config,
            'summary': {
                'duplicates_count': 0,
                'missing_trajectories_count': 0,
                'role_swaps_count': 0
            }
        }

        response = test_client.post("/api/v1/config/fleet/validation", json=mock_config)
        assert response.status_code == 200
        data = response.json()
        assert 'summary' in data

    def test_save_config_rejects_invalid_format(self, test_client):
        """Test PUT /api/v1/config/fleet returns typed validation errors for invalid payload shape."""
        response = test_client.request("PUT", "/api/v1/config/fleet", json={"not": "a-list"})
        assert response.status_code == 422
        assert response.json()['error'] == "Validation error"
        assert response.json()['detail'][0]['type'] == "list_type"

    def test_connectivity_profile_status_is_secret_safe(self, test_client):
        """Fleet Ops can inspect Smart Wi-Fi profile posture without exposing profile contents."""
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch('app_fastapi.BASE_DIR', tmpdir):
                response = test_client.get("/api/v1/fleet/sidecars/connectivity/profile")

        assert response.status_code == 200
        data = response.json()
        assert data["profile_present"] is False
        assert data["dashboard_managed"] is True
        assert data["profile_path"] == "deployment/connectivity/smart-wifi-manager/profile.json"
        assert "profile" in data["message"].lower()
        assert "password" not in json.dumps(data).lower()

    def test_connectivity_profile_import_route_is_disabled(self, test_client):
        """Legacy direct Smart Wi-Fi profile import cannot bypass Fleet Ops dry-run/apply."""
        profile = {
            "mode": "fleet-merge",
            "profiles": [
                {
                    "id": "primary",
                    "ssid": "DemoField",
                    "password": "redacted-demo-value",
                    "priority": 100,
                }
            ],
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch('app_fastapi.BASE_DIR', tmpdir):
                response = test_client.request(
                    "PUT",
                    "/api/v1/fleet/sidecars/connectivity/profile",
                    json={"profile": profile, "commit": False},
                )
                target = Path(tmpdir) / "deployment/connectivity/smart-wifi-manager/profile.json"

        assert response.status_code == 410
        assert not target.exists()
        assert "dry-run" in response.json()["detail"]

    def test_connectivity_profile_import_route_does_not_validate_before_deprecation(self, test_client):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch('app_fastapi.BASE_DIR', tmpdir):
                response = test_client.request(
                    "PUT",
                    "/api/v1/fleet/sidecars/connectivity/profile",
                    json={"profile": {"profiles": [{"id": "missing-ssid"}]}, "commit": False},
                )

        assert response.status_code == 410
        assert "Direct Smart Wi-Fi profile import is disabled" in response.json()["detail"]


# ============================================================================
# Telemetry Tests
# ============================================================================

class TestTelemetryEndpoints:
    """Test telemetry endpoints"""

    def test_get_telemetry_typed(self, test_client):
        """Test GET /api/v1/fleet/telemetry (typed endpoint)."""
        response = test_client.get("/api/v1/fleet/telemetry")
        assert response.status_code == 200
        assert 'x-mds-server-time' in response.headers
        data = response.json()
        assert 'telemetry' in data
        assert 'total_drones' in data
        assert 'online_drones' in data
        assert data['telemetry']['1']['readiness_status'] == 'ready'
        assert data['telemetry']['2']['preflight_blockers'][0]['message'] == 'Preflight Fail: ekf2 missing data'


# ============================================================================
# Heartbeat Tests
# ============================================================================

class TestHeartbeatEndpoints:
    """Test heartbeat endpoints"""

    @patch('app_fastapi.handle_heartbeat_post')
    def test_post_heartbeat(self, mock_handle, test_client):
        """Test POST /api/v1/fleet/heartbeats"""
        mock_handle.return_value = {'accepted': True, 'message': 'Heartbeat received'}
        heartbeat_data = {
            'pos_id': 0,
            'hw_id': '1',
            'detected_pos_id': 1,
            'ip': '172.18.0.2',
            'network_info': {'wifi': {'ssid': 'test'}},
            'timestamp': 1700000000000,
            'runtime_mode': 'real',
        }

        response = test_client.post("/api/v1/fleet/heartbeats", json=heartbeat_data)
        assert response.status_code == 200
        data = response.json()
        assert data['success'] == True
        mock_handle.assert_called_once()
        kwargs = mock_handle.call_args.kwargs
        assert kwargs['hw_id'] == '1'
        assert kwargs['detected_pos_id'] == 1
        assert kwargs['ip'] == '172.18.0.2'
        assert kwargs['runtime_mode'] == 'real'

    @patch('app_fastapi.observe_fleet_candidate_heartbeat')
    @patch('app_fastapi.handle_heartbeat_post')
    def test_post_heartbeat_ignores_mode_mismatch_without_observing_candidate(self, mock_handle, mock_observer, test_client):
        mock_handle.return_value = {
            'accepted': False,
            'message': 'Heartbeat ignored for runtime mode sitl',
        }

        response = test_client.post(
            "/api/v1/fleet/heartbeats",
            json={
                'pos_id': 0,
                'hw_id': '1',
                'ip': '172.18.0.2',
                'timestamp': 1700000000000,
                'runtime_mode': 'sitl',
            },
        )

        assert response.status_code == 200
        assert response.json()['message'] == 'Heartbeat ignored for runtime mode sitl'
        mock_observer.assert_not_called()

    def test_camera_hints_survive_typed_fleet_responses(self, test_client):
        heartbeats = {"1": {"network_info": {"camera_pairing_available": True}}, "2": {}}
        with patch("app_fastapi.get_all_heartbeats", return_value=heartbeats), \
                patch("api_routes.core.known_camera_aircraft", return_value={"1"}):
            result = test_client.get("/api/v1/fleet/heartbeats")
        assert result.status_code == 200
        rows = {row["hw_id"]: row for row in result.json()["heartbeats"]}
        assert rows["1"]["camera_pairing_available"] is True
        assert rows["1"]["camera_pairing_known"] is True
        assert rows["1"]["data_settings"]["state"]
        assert not any(key.startswith("camera_") for key in rows["2"])

        with patch("api_routes.core.camera_preview_aircraft", return_value={"1"}):
            telemetry = test_client.get("/api/v1/fleet/telemetry").json()["telemetry"]
        assert telemetry["1"]["heartbeat_network_info"]["camera_preview_ready"] is True
        assert "camera_preview_ready" not in (telemetry["2"].get("heartbeat_network_info") or {})

    @patch('app_fastapi.get_all_heartbeats')
    def test_get_heartbeats(self, mock_get_heartbeats, test_client):
        """Test GET /api/v1/fleet/heartbeats"""
        # get_all_heartbeats returns a dict keyed by hw_id
        mock_get_heartbeats.return_value = {
            '1': {'pos_id': 0, 'hw_id': '1', 'detected_pos_id': 1, 'ip': 'unknown', 'timestamp': 1700000000000, 'runtime_mode': 'real'},
            '2': {'pos_id': 1, 'hw_id': '2', 'detected_pos_id': 2, 'ip': '172.18.0.22', 'timestamp': 1700000000000, 'runtime_mode': 'sitl'}
        }

        response = test_client.get("/api/v1/fleet/heartbeats")
        assert response.status_code == 200
        data = response.json()
        assert 'heartbeats' in data
        assert data['total_drones'] == 2
        heartbeats = {item['hw_id']: item for item in data['heartbeats']}
        assert heartbeats['1']['detected_pos_id'] == 1
        assert heartbeats['1']['ip'] == '192.168.1.101'
        assert heartbeats['1']['runtime_mode'] == 'real'
        assert heartbeats['2']['ip'] == '172.18.0.22'
        assert heartbeats['2']['runtime_mode'] == 'sitl'


# ============================================================================
# Origin Tests
# ============================================================================

class TestOriginEndpoints:
    """Test origin management endpoints"""

    @patch('app_fastapi.load_origin', return_value={'lat': '', 'lon': ''})
    @patch('app_fastapi.active_station_store', return_value=object())
    def test_origin_unset_preserves_backend_header_in_error_response(self, _store, _load, test_client):
        response = test_client.get("/api/v1/origin")
        assert response.status_code == 404
        assert response.headers["X-MDS-Origin-Storage"] == "sqlite"

    @patch('app_fastapi.load_origin')
    def test_get_origin(self, mock_load, test_client, mock_origin):
        """Test GET /api/v1/origin"""
        mock_load.return_value = mock_origin

        response = test_client.get("/api/v1/origin")
        assert response.status_code == 200
        data = response.json()
        assert data['lat'] == 35.123456
        assert data['lon'] == -120.654321

    @patch('app_fastapi.save_origin')
    def test_set_origin(self, mock_save, test_client):
        """Test PUT /api/v1/origin"""
        origin_data = {
            'method': 'manual',
            'lat': 35.123456,
            'lon': -120.654321,
            'alt': 488.0
        }

        response = test_client.request("PUT", "/api/v1/origin", json=origin_data)
        assert response.status_code == 200
        data = response.json()
        assert data['lat'] == origin_data['lat']

    @patch('app_fastapi.save_origin')
    def test_put_origin_defaults_optional_altitude_to_zero(self, mock_save, test_client):
        """Test PUT /api/v1/origin defaults missing altitude to zero."""
        origin_data = {
            'method': 'manual',
            'lat': 35.123456,
            'lon': -120.654321,
        }

        response = test_client.request("PUT", "/api/v1/origin", json=origin_data)
        assert response.status_code == 200
        data = response.json()
        assert data['alt'] == 0.0
        mock_save.assert_called_once()
        saved_origin = mock_save.call_args.args[0]
        assert saved_origin['alt'] == 0.0

    @patch('app_fastapi.load_origin')
    def test_get_gps_global_origin(self, mock_load, test_client, mock_origin):
        """Test GET /api/v1/navigation/global-origin"""
        mock_load.return_value = mock_origin

        response = test_client.get("/api/v1/navigation/global-origin")
        assert response.status_code == 200
        data = response.json()
        assert data['has_origin'] == True

    @patch('app_fastapi.load_origin')
    def test_get_origin_for_drone(self, mock_load, test_client, mock_origin):
        """Test GET /api/v1/origin/bootstrap"""
        mock_load.return_value = mock_origin

        response = test_client.get("/api/v1/origin/bootstrap")
        assert response.status_code == 200
        data = response.json()
        assert data['lat'] == 35.123456
        assert data['source'] == 'manual'

    @patch('app_fastapi.save_origin')
    @patch('app_fastapi.compute_origin_from_drone')
    @patch('app_fastapi.get_expected_position_from_trajectory')
    def test_compute_origin(
        self,
        mock_get_expected_position,
        mock_compute_origin,
        mock_save_origin,
        test_client,
        mock_telemetry_data,
    ):
        """Test POST /api/v1/origin/compute"""
        mock_get_expected_position.return_value = (10.0, 5.0)
        mock_compute_origin.return_value = (35.555, -120.777)
        now_ms = int(time.time() * 1000)
        mock_telemetry_data[1].update({
            'telemetry_available': True,
            'global_position_valid': True,
            'global_position_timestamp_ms': now_ms,
            'position_source': 'global_position_int',
        })

        response = test_client.post('/api/v1/origin/compute', json={
            'hw_id': '1',
        })

        assert response.status_code == 200
        payload = response.json()
        assert payload['origin'] == {
            'lat': 35.555,
            'lon': -120.777,
            'alt': 488.5,
            'source': 'drone_global_position_msl',
        }
        assert payload['reference']['hw_id'] == '1'
        assert payload['reference']['pos_id'] == 1
        mock_compute_origin.assert_called_once_with(35.123456, -120.654321, 10.0, 5.0)
        mock_save_origin.assert_not_called()


# ============================================================================
# Show Management Tests
# ============================================================================

class TestShowManagementEndpoints:
    """Test show import and management endpoints"""

    def test_import_show_rejects_non_zip(self, test_client):
        """Test POST /api/v1/shows/skybrush/import rejects non-ZIP uploads early"""
        files = {'file': ('bad_show.txt', BytesIO(b'not-a-zip'), 'text/plain')}

        response = test_client.post("/api/v1/shows/skybrush/import", files=files)

        assert response.status_code == 400
        assert 'ZIP' in response.json()['detail']

    def test_import_show_accepts_nested_zip_and_returns_summary(self, test_client, monkeypatch, tmp_path):
        """Test POST /api/v1/shows/skybrush/import stages nested CSVs and returns the new summary payload"""
        import app_fastapi

        live_skybrush = tmp_path / 'shapes_sitl' / 'swarm' / 'skybrush'
        live_processed = tmp_path / 'shapes_sitl' / 'swarm' / 'processed'
        live_plots = tmp_path / 'shapes_sitl' / 'swarm' / 'plots'
        temp_dir = tmp_path / 'temp'
        for path in (live_skybrush, live_processed, live_plots, temp_dir):
            path.mkdir(parents=True, exist_ok=True)

        monkeypatch.setattr(app_fastapi, 'BASE_DIR', str(tmp_path))
        monkeypatch.setattr(app_fastapi, 'skybrush_dir', str(live_skybrush))
        monkeypatch.setattr(app_fastapi, 'processed_dir', str(live_processed))
        monkeypatch.setattr(app_fastapi, 'plots_directory', str(live_plots))
        monkeypatch.setattr(app_fastapi.Params, 'GIT_AUTO_PUSH', False, raising=False)

        def fake_clear_show_directories(_base_dir):
            for directory in (live_skybrush, live_processed, live_plots):
                for entry in directory.iterdir():
                    if entry.is_file():
                        entry.unlink()

        def fake_run_formation_process(base_dir, skybrush_dir=None, processed_dir=None, plots_dir=None):
            assert sorted(os.listdir(skybrush_dir)) == ['Drone 1.csv', 'Drone 2.csv']

            for filename in ('Drone 1.csv', 'Drone 2.csv'):
                with open(os.path.join(processed_dir, filename), 'w', encoding='utf-8') as fh:
                    fh.write('idx,t,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode,ledr,ledg,ledb\n0,0,0,0,0,0,0,0,0,0,0,0,70,255,0,0\n')

            for filename in ('drone_1_path.jpg', 'drone_2_path.jpg', 'combined_drone_paths.jpg'):
                with open(os.path.join(plots_dir, filename), 'wb') as fh:
                    fh.write(b'jpg')

            return {
                'success': True,
                'message': 'ok',
                'input_count': 2,
                'processed_count': 2,
                'plot_count': 3,
                'processed_files': ['Drone 1.csv', 'Drone 2.csv'],
            }

        monkeypatch.setattr(app_fastapi, 'clear_show_directories', fake_clear_show_directories)
        monkeypatch.setattr(app_fastapi, 'run_formation_process', fake_run_formation_process)

        zip_buffer = BytesIO()
        with zipfile.ZipFile(zip_buffer, 'w') as archive:
            archive.writestr('nested/export/Drone 1.csv', 'Time [msec],x [m],y [m],z [m],Red,Green,Blue\n0,0,0,0,255,0,0\n')
            archive.writestr('deep/Drone 2.csv', 'Time [msec],x [m],y [m],z [m],Red,Green,Blue\n0,0,0,0,255,0,0\n')
        zip_buffer.seek(0)

        files = {'file': ('test_show.zip', zip_buffer, 'application/zip')}
        response = test_client.post("/api/v1/shows/skybrush/import", files=files)

        assert response.status_code == 200
        data = response.json()
        assert data['success'] is True
        assert data['files_processed'] == 2
        assert data['raw_files_found'] == 2
        assert data['plots_generated'] == 3
        assert any('flattened' in warning.lower() for warning in data['warnings'])
        assert len(data['next_steps']) == 2

    @patch('os.listdir')
    @patch('os.path.exists', return_value=True)
    def test_get_show_info(self, mock_exists, mock_listdir, test_client):
        """Test GET /api/v1/shows/skybrush"""
        mock_listdir.return_value = ['Drone 1.csv', 'Drone 2.csv']

        with patch('builtins.open', create=True) as mock_open:
            mock_file = MagicMock()
            mock_file.__enter__.return_value.__iter__.return_value = [
                't [ms],x [m],y [m],z [m],yaw [deg]\n',
                '0,0,0,0,0\n',
                '60000,1.0,1.0,5.0,0\n'
            ]
            mock_open.return_value = mock_file

            response = test_client.get("/api/v1/shows/skybrush")

        assert response.status_code == 200
        data = response.json()
        assert 'drone_count' in data
        assert 'max_altitude' in data

    @patch('os.listdir')
    @patch('os.path.exists', return_value=True)
    def test_get_show_info_v1(self, mock_exists, mock_listdir, test_client):
        """Test GET /api/v1/shows/skybrush"""
        mock_listdir.return_value = ['Drone 1.csv', 'Drone 2.csv']

        with patch('builtins.open', create=True) as mock_open:
            mock_file = MagicMock()
            mock_file.__enter__.return_value.__iter__.return_value = [
                't [ms],x [m],y [m],z [m],yaw [deg]\n',
                '0,0,0,0,0\n',
                '60000,1.0,1.0,5.0,0\n'
            ]
            mock_open.return_value = mock_file

            response = test_client.get("/api/v1/shows/skybrush")

        assert response.status_code == 200
        data = response.json()
        assert 'drone_count' in data
        assert 'max_altitude' in data

    def test_get_custom_show_info(self, test_client, monkeypatch, tmp_path):
        """Test GET /api/v1/shows/custom reports active custom CSV metadata."""
        import app_fastapi

        shapes_dir = tmp_path / 'shapes_sitl'
        shapes_dir.mkdir(parents=True, exist_ok=True)
        (shapes_dir / 'active.csv').write_text(
            'idx,t,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode,ledr,ledg,ledb\n'
            '0,0.0,0.0,0.0,-0.0,0,0,0,0,0,0,0,70,0,0,255\n'
            '1,2.5,1.0,2.0,-5.0,0,0,0,0,0,0,0,70,0,0,255\n',
            encoding='utf-8',
        )
        (shapes_dir / 'trajectory_plot.png').write_bytes(b'png')

        monkeypatch.setattr(app_fastapi, 'shapes_dir', str(shapes_dir))

        response = test_client.get('/api/v1/shows/custom')

        assert response.status_code == 200
        data = response.json()
        assert data['exists'] is True
        assert data['filename'] == 'active.csv'
        assert data['row_count'] == 2
        assert data['duration_sec'] == 2.5
        assert data['max_altitude'] == 5.0
        assert data['preview_exists'] is True
        assert data['execution_mode'] == 'local per-drone replay'
        assert 't' in data['required_columns']

    def test_get_custom_show_info_v1(self, test_client, monkeypatch, tmp_path):
        """Test GET /api/v1/shows/custom reports active custom CSV metadata."""
        import app_fastapi

        shapes_dir = tmp_path / 'shapes_sitl'
        shapes_dir.mkdir(parents=True, exist_ok=True)
        (shapes_dir / 'active.csv').write_text(
            'idx,t,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode,ledr,ledg,ledb\n'
            '0,0.0,0.0,0.0,-0.0,0,0,0,0,0,0,0,70,0,0,255\n'
            '1,2.5,1.0,2.0,-5.0,0,0,0,0,0,0,0,70,0,0,255\n',
            encoding='utf-8',
        )
        (shapes_dir / 'trajectory_plot.png').write_bytes(b'png')

        monkeypatch.setattr(app_fastapi, 'shapes_dir', str(shapes_dir))

        response = test_client.get('/api/v1/shows/custom')

        assert response.status_code == 200
        data = response.json()
        assert data['exists'] is True
        assert data['filename'] == 'active.csv'
        assert data['preview_exists'] is True

    def test_import_custom_show_accepts_valid_protocol_csv(self, test_client, monkeypatch, tmp_path):
        """Test POST /api/v1/shows/custom/import validates, stages, and activates a custom CSV."""
        import app_fastapi

        shapes_dir = tmp_path / 'shapes_sitl'
        temp_dir = tmp_path / 'temp'
        shapes_dir.mkdir(parents=True, exist_ok=True)
        temp_dir.mkdir(parents=True, exist_ok=True)

        monkeypatch.setattr(app_fastapi, 'BASE_DIR', str(tmp_path))
        monkeypatch.setattr(app_fastapi, 'shapes_dir', str(shapes_dir))
        monkeypatch.setattr(app_fastapi.Params, 'GIT_AUTO_PUSH', False, raising=False)

        def fake_generate_preview(points, preview_path):
            assert len(points) == 2
            Path(preview_path).write_bytes(b'png')

        monkeypatch.setattr(app_fastapi, '_generate_custom_show_preview', fake_generate_preview)

        csv_buffer = BytesIO(
            b't,px,py,pz,vx,vy,vz,ax,ay,az,yaw,mode\n'
            b'0.0,0.0,0.0,-0.0,0,0,0,0,0,0,0,70\n'
            b'2.5,1.0,2.0,-5.0,0,0,0,0,0,0,5,70\n'
        )

        files = {'file': ('custom_show.csv', csv_buffer, 'text/csv')}
        response = test_client.post('/api/v1/shows/custom/import', files=files)

        assert response.status_code == 200
        data = response.json()
        assert data['success'] is True
        assert data['stored_as'] == 'active.csv'
        assert data['row_count'] == 2
        assert data['duration_sec'] == 2.5
        assert data['preview_generated'] is True
        assert (shapes_dir / 'active.csv').exists()
        assert (shapes_dir / 'trajectory_plot.png').exists()

    def test_import_custom_show_rejects_missing_protocol_columns(self, test_client, monkeypatch, tmp_path):
        """Test POST /api/v1/shows/custom/import rejects non-protocol CSV files."""
        import app_fastapi

        shapes_dir = tmp_path / 'shapes_sitl'
        temp_dir = tmp_path / 'temp'
        shapes_dir.mkdir(parents=True, exist_ok=True)
        temp_dir.mkdir(parents=True, exist_ok=True)

        monkeypatch.setattr(app_fastapi, 'BASE_DIR', str(tmp_path))
        monkeypatch.setattr(app_fastapi, 'shapes_dir', str(shapes_dir))
        monkeypatch.setattr(app_fastapi.Params, 'GIT_AUTO_PUSH', False, raising=False)

        files = {'file': ('bad_custom_show.csv', BytesIO(b't,px,py\n0,0,0\n'), 'text/csv')}
        response = test_client.post('/api/v1/shows/custom/import', files=files)

        assert response.status_code == 400
        assert 'required protocol columns' in response.json()['detail']

    def test_get_position_deviations_supports_string_hw_id_telemetry_keys(
        self,
        test_client,
        monkeypatch,
        mock_config,
        mock_origin,
    ):
        """Live background telemetry stores string hw_id keys; deviation checks must still resolve them."""
        import app_fastapi

        now_ms = int(time.time() * 1000)
        string_keyed_telemetry = {
            "1": {
                "hw_id": "1",
                "telemetry_available": True,
                "gps_fix_type": 3,
                "global_position_valid": True,
                "global_position_timestamp_ms": now_ms,
                "position_source": "global_position_int",
                "position_lat": mock_origin["lat"],
                "position_long": mock_origin["lon"],
                "position_alt": mock_origin["alt"],
            },
            "2": {
                "hw_id": "2",
                "telemetry_available": True,
                "gps_fix_type": 3,
                "global_position_valid": True,
                "global_position_timestamp_ms": now_ms,
                "position_source": "global_position_int",
                "position_lat": mock_origin["lat"],
                "position_long": mock_origin["lon"],
                "position_alt": mock_origin["alt"],
            },
        }

        monkeypatch.setattr(app_fastapi, 'telemetry_data_all_drones', string_keyed_telemetry)
        monkeypatch.setattr(app_fastapi, 'load_config', lambda: mock_config)
        monkeypatch.setattr(app_fastapi, 'load_origin', lambda: mock_origin)
        monkeypatch.setattr(app_fastapi, 'get_expected_position_from_trajectory', lambda *args, **kwargs: (0.0, 0.0))

        response = test_client.get('/api/v1/origin/deviations')

        assert response.status_code == 200
        data = response.json()
        assert data['summary']['online'] == 2
        assert data['summary']['no_telemetry'] == 0
        assert data['deviations']['1']['current'] is not None
        assert data['deviations']['2']['current'] is not None

    def test_get_comprehensive_metrics_recalculates_stale_cache(self, test_client, monkeypatch, tmp_path):
        """Stale saved metrics must be ignored when the processed drone count changes."""
        import app_fastapi

        swarm_dir = tmp_path / 'shapes_sitl' / 'swarm'
        processed = swarm_dir / 'processed'
        processed.mkdir(parents=True, exist_ok=True)

        for drone_id in range(1, 6):
            (processed / f'Drone {drone_id}.csv').write_text('idx,t,px,py,pz\n0,0,0,0,0\n', encoding='utf-8')

        stale_metrics = {
            'basic_metrics': {
                'drone_count': 6,
                'duration_seconds': 12.0,
                'max_altitude_m': 9.0,
            }
        }
        metrics_file = swarm_dir / 'comprehensive_metrics.json'
        metrics_file.write_text(json.dumps(stale_metrics), encoding='utf-8')

        refreshed_metrics = {
            'basic_metrics': {
                'drone_count': 5,
                'duration_seconds': 25.0,
                'max_altitude_m': 14.0,
            }
        }
        refresh_calls = []

        monkeypatch.setattr(app_fastapi, 'shapes_dir', str(tmp_path / 'shapes_sitl'))
        monkeypatch.setattr(app_fastapi, 'processed_dir', str(processed))
        monkeypatch.setattr(app_fastapi, 'METRICS_AVAILABLE', True)

        def fake_refresh(show_filename=None):
            refresh_calls.append(show_filename)
            metrics_file.write_text(json.dumps(refreshed_metrics), encoding='utf-8')
            return refreshed_metrics

        monkeypatch.setattr(app_fastapi, '_refresh_saved_show_metrics', fake_refresh)

        response = test_client.get('/api/v1/shows/skybrush/metrics')

        assert response.status_code == 200
        assert response.json()['basic_metrics']['drone_count'] == 5
        assert refresh_calls == [None]

    def test_get_comprehensive_metrics_v1_recalculates_stale_cache(self, test_client, monkeypatch, tmp_path):
        """Canonical metrics route should ignore stale saved metrics when processed count changes."""
        import app_fastapi

        swarm_dir = tmp_path / 'shapes_sitl' / 'swarm'
        processed = swarm_dir / 'processed'
        processed.mkdir(parents=True, exist_ok=True)

        for drone_id in range(1, 6):
            (processed / f'Drone {drone_id}.csv').write_text('idx,t,px,py,pz\n0,0,0,0,0\n', encoding='utf-8')

        stale_metrics = {
            'basic_metrics': {
                'drone_count': 6,
                'duration_seconds': 12.0,
                'max_altitude_m': 9.0,
            }
        }
        metrics_file = swarm_dir / 'comprehensive_metrics.json'
        metrics_file.write_text(json.dumps(stale_metrics), encoding='utf-8')

        refreshed_metrics = {
            'basic_metrics': {
                'drone_count': 5,
                'duration_seconds': 25.0,
                'max_altitude_m': 14.0,
            }
        }
        refresh_calls = []

        monkeypatch.setattr(app_fastapi, 'shapes_dir', str(tmp_path / 'shapes_sitl'))
        monkeypatch.setattr(app_fastapi, 'processed_dir', str(processed))
        monkeypatch.setattr(app_fastapi, 'METRICS_AVAILABLE', True)

        def fake_refresh(show_filename=None):
            refresh_calls.append(show_filename)
            metrics_file.write_text(json.dumps(refreshed_metrics), encoding='utf-8')
            return refreshed_metrics

        monkeypatch.setattr(app_fastapi, '_refresh_saved_show_metrics', fake_refresh)

        response = test_client.get('/api/v1/shows/skybrush/metrics')

        assert response.status_code == 200
        assert response.json()['basic_metrics']['drone_count'] == 5
        assert refresh_calls == [None]

    def test_get_comprehensive_metrics_snapshot_does_not_refresh_stale_cache(self, test_client, monkeypatch, tmp_path):
        import app_fastapi

        swarm_dir = tmp_path / "shapes_sitl" / "swarm"
        processed = swarm_dir / "processed"
        processed.mkdir(parents=True, exist_ok=True)

        for drone_id in range(1, 6):
            (processed / f"Drone {drone_id}.csv").write_text("idx,t,px,py,pz\n0,0,0,0,0\n", encoding="utf-8")

        stale_metrics = {
            "basic_metrics": {
                "drone_count": 6,
                "duration_seconds": 12.0,
                "max_altitude_m": 9.0,
            }
        }
        metrics_file = swarm_dir / "comprehensive_metrics.json"
        metrics_file.write_text(json.dumps(stale_metrics), encoding="utf-8")
        refresh_calls = []

        monkeypatch.setattr(app_fastapi, "shapes_dir", str(tmp_path / "shapes_sitl"))
        monkeypatch.setattr(app_fastapi, "processed_dir", str(processed))
        monkeypatch.setattr(app_fastapi, "METRICS_AVAILABLE", True)

        def fake_refresh(show_filename=None):
            refresh_calls.append(show_filename)
            return {"basic_metrics": {"drone_count": 5}}

        monkeypatch.setattr(app_fastapi, "_refresh_saved_show_metrics", fake_refresh)

        response = test_client.get("/api/v1/shows/skybrush/metrics/snapshot")

        assert response.status_code == 200
        payload = response.json()
        assert payload["available"] is False
        assert payload["snapshot_only"] is True
        assert payload["cache_current"] is False
        assert refresh_calls == []


    def test_validate_trajectory_preserves_fail_status_when_warnings_also_exist(self, test_client, monkeypatch, tmp_path):
        """GET /api/v1/shows/skybrush/validation must preserve FAIL when warnings also exist."""
        import app_fastapi

        class DummyMetricsEngine:
            def __init__(self, processed_dir):
                self.processed_dir = processed_dir

            def load_drone_data(self):
                return True

            def calculate_comprehensive_metrics(self):
                return {
                    'safety_metrics': {
                        'safety_status': 'UNSAFE',
                        'collision_warnings_count': 2,
                    },
                    'performance_metrics': {
                        'max_velocity_ms': 18.0,
                    },
                    'formation_metrics': {
                        'formation_quality': 'Degraded',
                    },
                }

        monkeypatch.setattr(app_fastapi, 'METRICS_AVAILABLE', True)
        monkeypatch.setattr(app_fastapi, 'DroneShowMetrics', DummyMetricsEngine)
        monkeypatch.setattr(app_fastapi, 'processed_dir', str(tmp_path / 'processed'))

        response = test_client.get('/api/v1/shows/skybrush/validation')

        assert response.status_code == 200
        data = response.json()
        assert data['validation_status'] == 'FAIL'
        assert any('Safety issue' in issue for issue in data['issues'])
        assert any('collision warnings' in issue for issue in data['issues'])
        assert any('High velocity' in issue for issue in data['issues'])

    def test_validate_trajectory_v1_preserves_fail_status_when_warnings_also_exist(self, test_client, monkeypatch, tmp_path):
        """Canonical validation route must preserve FAIL when warnings also exist."""
        import app_fastapi

        class DummyMetricsEngine:
            def __init__(self, processed_dir):
                self.processed_dir = processed_dir

            def load_drone_data(self):
                return True

            def calculate_comprehensive_metrics(self):
                return {
                    'safety_metrics': {
                        'safety_status': 'UNSAFE',
                        'collision_warnings_count': 2,
                    },
                    'performance_metrics': {
                        'max_velocity_ms': 18.0,
                    },
                    'formation_metrics': {
                        'formation_quality': 'Degraded',
                    },
                }

        monkeypatch.setattr(app_fastapi, 'METRICS_AVAILABLE', True)
        monkeypatch.setattr(app_fastapi, 'DroneShowMetrics', DummyMetricsEngine)
        monkeypatch.setattr(app_fastapi, 'processed_dir', str(tmp_path / 'processed'))

        response = test_client.get('/api/v1/shows/skybrush/validation')

        assert response.status_code == 200
        data = response.json()
        assert data['validation_status'] == 'FAIL'
        assert any('Safety issue' in issue for issue in data['issues'])
        assert any('collision warnings' in issue for issue in data['issues'])
        assert any('High velocity' in issue for issue in data['issues'])

    def test_retired_show_deployment_reports_gone_without_writing_git(self, test_client):
        response = test_client.post('/api/v1/shows/skybrush/deployments',
            headers={'Content-Type': 'application/json; charset=utf-8'}, json={'message': 'Deploy via API'})
        assert response.status_code == 410
        assert 'retired' in response.json()['detail']


# ============================================================================
# GCS Management & Static Asset Tests
# ============================================================================

class TestGCSManagementEndpoints:
    """Test GCS management, network, and static asset endpoints."""

    def test_get_gcs_config(self, test_client, monkeypatch, tmp_path):
        import app_fastapi
        import api_routes.management as management_module

        monkeypatch.setattr(app_fastapi.Params, 'gcs_api_port', 3030, raising=False)
        monkeypatch.setattr(app_fastapi.Params, 'GIT_AUTO_PUSH', False, raising=False)
        monkeypatch.setattr(app_fastapi.Params, 'acceptable_deviation', 4.5, raising=False)
        gcs_env = tmp_path / 'gcs.env'
        monkeypatch.setattr(management_module, '_get_gcs_config_path', lambda: gcs_env)
        monkeypatch.setattr(
            management_module,
            'resolve_runtime_mode',
            lambda: SimpleNamespace(mode='sitl', sim_mode=True, source='default:sitl'),
        )
        monkeypatch.setattr(management_module, '_list_sitl_instance_count', lambda deps: 0)

        response = test_client.get('/api/v1/system/gcs-config')

        assert response.status_code == 200
        assert response.json() == {
            'sim_mode': True,
            'mode': 'sitl',
            'mode_source': 'default:sitl',
            'configured_mode': 'sitl',
            'configured_sim_mode': True,
            'gcs_port': 3030,
            'git_auto_push': False,
            'configured_git_auto_push': False,
            'acceptable_deviation': 4.5,
            'gcs_config_path': str(gcs_env),
            'gcs_config_present': False,
            'sitl_instance_count': 0,
            'restart_required': False,
        }

    def test_get_runtime_status(self, test_client, monkeypatch, tmp_path):
        import api_routes.management as management_module
        import app_fastapi

        gcs_env = tmp_path / 'gcs.env'
        gcs_env.write_text('MDS_MODE=real\n', encoding='utf-8')
        token_file = tmp_path / 'token.txt'
        token_file.write_text('demo', encoding='utf-8')

        monkeypatch.setattr(app_fastapi, 'MDS_VERSION', '5.2-test', raising=False)
        monkeypatch.setattr(app_fastapi.Params, 'gcs_api_port', 3030, raising=False)
        monkeypatch.setattr(app_fastapi.Params, 'GIT_AUTO_PUSH', False, raising=False)
        monkeypatch.setattr(app_fastapi.Params, 'acceptable_deviation', 4.5, raising=False)
        monkeypatch.setattr(app_fastapi.Params, 'GIT_REPO_URL', 'https://github.com/demo/customer-mds.git', raising=False)
        monkeypatch.setattr(app_fastapi.Params, 'GIT_BRANCH', 'customer-demo', raising=False)
        monkeypatch.setattr(
            app_fastapi,
            'get_gcs_git_report',
            lambda: {
                'branch': 'customer-demo',
                'commit': 'abcdef12',
                'remote_url': 'https://github.com/demo/customer-mds.git',
                'tracking_branch': 'origin/customer-demo',
                'status': 'clean',
                'commits_ahead': 0,
                'commits_behind': 2,
            },
            raising=False,
        )
        monkeypatch.setattr(
            management_module,
            'resolve_runtime_mode',
            lambda: SimpleNamespace(mode='real', sim_mode=False, source='env:MDS_MODE'),
        )
        monkeypatch.setattr(
            management_module,
            'load_deployment_profile',
            lambda: SimpleNamespace(
                profile_id='customer-alpha',
                source='file:/tmp/deployment.env',
                connectivity_backend='smart-wifi-manager',
                smart_wifi_manager_repo_url_https='https://github.com/demo/smart-wifi-manager.git',
                smart_wifi_manager_ref='v1.2.3',
                smart_wifi_manager_mode='fleet-merge',
                smart_wifi_manager_import_mode='merge',
                smart_wifi_manager_install_dir='/opt/demo-smartwifi',
                smart_wifi_manager_dashboard_listen='0.0.0.0:9080',
                smart_wifi_manager_profile_path='deployment/connectivity/demo/profile.json',
                mavlink_management_mode='fleet-merge',
                mavlink_anywhere_repo_url_https='https://github.com/demo/mavlink-anywhere.git',
                mavlink_anywhere_ref='v9.9.9',
                mavlink_anywhere_install_dir='/opt/demo-mavlink',
                mavlink_anywhere_dashboard_listen='0.0.0.0:9070',
                mavlink_anywhere_skip_dashboard=False,
            ),
        )
        monkeypatch.setattr(
            management_module,
            '_build_mavlink_runtime_status',
            lambda profile: {
                'status_source': 'script',
                'management_mode': profile.mavlink_management_mode,
                'repo_url': profile.mavlink_anywhere_repo_url_https,
                'ref': profile.mavlink_anywhere_ref,
                'repo_web_url': 'https://github.com/demo/mavlink-anywhere/tree/v9.9.9',
                'install_dir': profile.mavlink_anywhere_install_dir,
                'install_dir_present': True,
                'runtime_present': True,
                'runtime_head': 'abc1234',
                'router_binary_present': True,
                'router_service_status': 'active',
                'dashboard_enabled': True,
                'dashboard_listen': profile.mavlink_anywhere_dashboard_listen,
                'dashboard_service_status': 'active',
            },
        )
        monkeypatch.setattr(
            management_module,
            '_build_connectivity_runtime_status',
            lambda profile: {
                'status_source': 'script',
                'backend': profile.connectivity_backend,
                'repo_url': profile.smart_wifi_manager_repo_url_https,
                'ref': profile.smart_wifi_manager_ref,
                'repo_web_url': 'https://github.com/demo/smart-wifi-manager/tree/v1.2.3',
                'install_dir': profile.smart_wifi_manager_install_dir,
                'install_dir_present': True,
                'mode': profile.smart_wifi_manager_mode,
                'import_mode': profile.smart_wifi_manager_import_mode,
                'profile_path': '/tmp/demo-profile.json',
                'profile_present': True,
                'dashboard_listen': profile.smart_wifi_manager_dashboard_listen,
                'service_status': 'active',
            },
        )
        monkeypatch.setenv('MDS_GCS_SYSTEM_CONFIG', str(gcs_env))
        monkeypatch.setenv('MDS_INSTALL_DIR', '/opt/demo-gcs')
        monkeypatch.setenv('MDS_GIT_AUTH_TOKEN_FILE', str(token_file))
        monkeypatch.delenv('MDS_GIT_SSH_KEY_FILE', raising=False)
        monkeypatch.setattr(management_module, '_list_sitl_instance_count', lambda deps: 3)

        response = test_client.get('/api/v1/system/runtime-status')

        assert response.status_code == 200
        data = response.json()
        assert data['version'] == '5.2-test'
        assert data['mode'] == 'real'
        assert data['configured_mode'] == 'real'
        assert data['configured_sim_mode'] is False
        assert data['repo_access_mode'] == 'https_token_file'
        assert data['configured_git_auto_push'] is False
        assert data['restart_required'] is False
        assert data['sitl_instance_count'] == 3
        assert data['git_auth_health']['status'] == 'healthy'
        assert data['repo_sync_status']['update_readiness'] == 'ready_to_fast_forward'
        assert data['repo_sync_status']['fast_forward_update_available'] is True
        assert data['fleet_defaults']['smart_wifi_manager_mode'] == 'fleet-merge'
        assert data['fleet_defaults']['smart_wifi_manager_ref'] == 'v1.2.3'
        assert data['mavlink_runtime']['dashboard_service_status'] == 'active'
        assert data['connectivity_runtime']['service_status'] == 'active'
        assert data['docs']['fleet_sync_and_secrets'] == 'https://github.com/demo/customer-mds/blob/customer-demo/docs/guides/fleet-sync-and-secrets.md'

    def test_save_gcs_config_persists_safe_host_local_settings(self, test_client, monkeypatch, tmp_path):
        import api_routes.management as management_module
        import app_fastapi

        gcs_env = tmp_path / 'gcs.env'
        gcs_env.write_text('MDS_MODE=real\nMDS_GIT_AUTO_PUSH=true\n', encoding='utf-8')
        monkeypatch.setenv('MDS_GCS_SYSTEM_CONFIG', str(gcs_env))
        monkeypatch.setattr(app_fastapi.Params, 'GIT_AUTO_PUSH', True, raising=False)
        monkeypatch.setattr(
            management_module,
            'resolve_runtime_mode',
            lambda: SimpleNamespace(mode='real', sim_mode=False, source='env:MDS_MODE'),
        )

        response = test_client.request(
            'PUT',
            '/api/v1/system/gcs-config',
            json={'mode': 'sitl', 'git_auto_push': False},
        )

        assert response.status_code == 200
        data = response.json()
        assert data['success'] is True
        assert data['status'] == 'success'
        assert data['persisted'] is True
        assert data['updated_keys'] == ['MDS_MODE']
        assert 'Git auto-push is retired' in data['warnings'][0]
        assert data['configured_mode'] == 'sitl'
        assert data['configured_git_auto_push'] is False
        assert data['restart_required'] is True
        assert gcs_env.read_text(encoding='utf-8').splitlines() == [
            'MDS_MODE=sitl',
            'MDS_GIT_AUTO_PUSH=true',
        ]

    def test_apply_gcs_config_schedules_restart(self, test_client, monkeypatch, tmp_path):
        import api_routes.management as management_module
        import app_fastapi

        gcs_env = tmp_path / 'gcs.env'
        gcs_env.write_text('MDS_MODE=real\nMDS_GIT_AUTO_PUSH=false\n', encoding='utf-8')
        monkeypatch.setenv('MDS_GCS_SYSTEM_CONFIG', str(gcs_env))
        monkeypatch.setattr(app_fastapi.Params, 'GIT_AUTO_PUSH', True, raising=False)
        monkeypatch.setattr(
            management_module,
            'resolve_runtime_mode',
            lambda: SimpleNamespace(mode='sitl', sim_mode=True, source='env:MDS_MODE'),
        )
        monkeypatch.setattr(management_module, '_schedule_gcs_restart', lambda *, target_mode: True)
        monkeypatch.setattr(management_module, '_list_sitl_instance_count', lambda deps: 2)

        response = test_client.post('/api/v1/system/gcs-config/apply')

        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'scheduled'
        assert data['configured_mode'] == 'real'
        assert data['configured_git_auto_push'] is False
        assert data['scheduled'] is True
        assert data['restart_required'] is True
        assert data['warnings']

    def test_runtime_update_schedules_safe_fast_forward(self, test_client, monkeypatch):
        import api_routes.management as management_module
        import app_fastapi

        monkeypatch.setattr(app_fastapi, "running_gcs_software", app_fastapi.running_gcs_software.model_copy(
            update={"commit": "a" * 40, "branch": "customer-demo", "tracked_changes": False},
        ))

        monkeypatch.setattr(
            management_module,
            '_build_runtime_status_response',
            lambda deps: SimpleNamespace(
                mode='real',
                restart_required=False,
                repo_sync_status=SimpleNamespace(
                    commit='abc12345',
                    tracking_branch='origin/customer-demo',
                    update_readiness='ready_to_fast_forward',
                ),
            ),
        )
        monkeypatch.setattr(
            management_module,
            '_refresh_repo_sync_status',
            lambda deps: management_module.RuntimeRepoSyncStatusResponse(
                branch='customer-demo',
                commit='a' * 40,
                remote_url='https://github.com/demo/customer-mds.git',
                tracking_branch='origin/customer-demo',
                status='clean',
                commits_ahead=0,
                commits_behind=2,
                update_readiness='ready_to_fast_forward',
                update_summary='Tracking branch is ahead by 2 commit(s); a controlled fast-forward update is available.',
                fast_forward_update_available=True,
            ),
        )
        monkeypatch.setattr(
            management_module,
            '_list_pending_update_paths',
            lambda current_commit, target_commit: ['src/runtime.py'],
        )
        monkeypatch.setattr(management_module, '_blocked_gcs_update_paths', lambda paths: [])
        monkeypatch.setattr(management_module, '_resolve_target_commit', lambda tracking_branch: 'b' * 40)
        monkeypatch.setattr(management_module, '_schedule_gcs_runtime_update', lambda **kwargs: True)

        response = test_client.post('/api/v1/system/runtime-update')

        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'scheduled'
        assert data['scheduled'] is True
        assert data['target_commit'] == 'b' * 40

    def test_runtime_update_blocks_when_pending_changes_require_manual_path(self, test_client, monkeypatch):
        import api_routes.management as management_module

        monkeypatch.setattr(
            management_module,
            '_build_runtime_status_response',
            lambda deps: SimpleNamespace(
                mode='real',
                restart_required=False,
                repo_sync_status=SimpleNamespace(
                    commit='abc12345',
                    tracking_branch='origin/customer-demo',
                    update_readiness='ready_to_fast_forward',
                ),
            ),
        )
        monkeypatch.setattr(
            management_module,
            '_refresh_repo_sync_status',
            lambda deps: management_module.RuntimeRepoSyncStatusResponse(
                branch='customer-demo',
                commit='a' * 40,
                remote_url='https://github.com/demo/customer-mds.git',
                tracking_branch='origin/customer-demo',
                status='clean',
                commits_ahead=0,
                commits_behind=2,
                update_readiness='ready_to_fast_forward',
                update_summary='Tracking branch is ahead by 2 commit(s); a controlled fast-forward update is available.',
                fast_forward_update_available=True,
            ),
        )
        monkeypatch.setattr(
            management_module,
            '_list_pending_update_paths',
            lambda current_commit, target_commit: ['app/dashboard/drone-dashboard/src/App.js'],
        )
        monkeypatch.setattr(
            management_module,
            '_blocked_gcs_update_paths',
            lambda paths: ['app/dashboard/drone-dashboard/src/App.js'],
        )
        monkeypatch.setattr(management_module, '_resolve_target_commit', lambda tracking_branch: 'b' * 40)

        response = test_client.post('/api/v1/system/runtime-update')

        assert response.status_code == 200
        data = response.json()
        assert data['status'] == 'manual_update_required'
        assert data['scheduled'] is False
        assert data['blocked_paths'] == ['app/dashboard/drone-dashboard/src/App.js']

    @patch('app_fastapi.get_network_info_from_heartbeats')
    def test_get_network_info(self, mock_network_info, test_client):
        mock_network_info.return_value = [
            {'hw_id': '1', 'wifi': {'ssid': 'mds-net'}},
            {'hw_id': '2', 'ethernet': {'interface': 'eth0'}},
        ]

        response = test_client.get('/api/v1/fleet/network-details')

        assert response.status_code == 200
        assert response.json()[0]['hw_id'] == '1'
        assert response.json()[1]['ethernet']['interface'] == 'eth0'

    def test_static_plot_serving(self, test_client, monkeypatch, tmp_path):
        import app_fastapi

        plots_dir = tmp_path / 'plots'
        plots_dir.mkdir(parents=True, exist_ok=True)
        plot_file = plots_dir / 'drone_1.jpg'
        plot_file.write_bytes(b'jpg')

        monkeypatch.setattr(
            app_fastapi,
            'get_swarm_trajectory_folders',
            lambda: {'plots': str(plots_dir)},
        )

        response = test_client.get('/api/v1/swarm-trajectories/plots/drone_1.jpg')

        assert response.status_code == 200
        assert response.content == b'jpg'


# ============================================================================
# Git Status Tests
# ============================================================================

class TestGitStatusEndpoints:
    def test_sync_postcondition_requires_exact_node_hardware_identity(self):
        """A matching revision from the wrong node must never satisfy update verification."""
        import app_fastapi

        report = {
            "hw_id": "42",
            "branch": "main-candidate",
            "commit": "abc12345",
            "status": "clean",
            "uncommitted_changes": [],
            "commits_ahead": 0,
            "commits_behind": 0,
        }

        assert app_fastapi._is_git_sync_verified(
            report,
            "main-candidate",
            "abc12345",
            "42",
        ) is True
        assert app_fastapi._is_git_sync_verified(
            report,
            "main-candidate",
            "abc12345",
            "41",
        ) is False

    @pytest.mark.parametrize("value", ["unknown", None, False, 0.5, -1, {}])
    def test_malformed_tracking_count_is_unconfirmed(self, value):
        import app_fastapi
        from api_routes.git_status import _git_row_status
        from schemas import GitStatus

        report = {"hw_id": "42", "branch": "main", "commit": "abc12345",
                  "status": "clean", "commits_behind": value}
        assert _git_row_status(report, {"commit": "abc12345"}, 25) == (GitStatus.UNKNOWN, False)
        assert not app_fastapi._is_git_sync_verified(report, "main", "abc12345", "42")

    def test_sync_verifier_default_covers_delayed_node_convergence(self, monkeypatch):
        """A healthy rolling update may converge after the former 45-second window."""
        import app_fastapi

        target = {"hw_id": "42", "pos_id": 7, "ip": "192.0.2.42"}
        old_report = {
            "hw_id": "42",
            "branch": "main-candidate",
            "commit": "old12345",
            "status": "clean",
            "uncommitted_changes": [],
            "commits_ahead": 0,
            "commits_behind": 1,
        }
        converged_report = {
            **old_report,
            "commit": "abc12345",
            "commits_behind": 0,
        }
        reports = [old_report] * 5 + [converged_report]
        observed_reports = []

        async def poll_status(_client, targets, *, publish, **_options):
            report = reports.pop(0)
            observed_reports.append(report)
            publish(str(targets[0]["hw_id"]), 1, {**report, "last_check": 1})

        # The sixth observation is at virtual t=120s: later than the retired
        # 45s budget and the observed 110.8s full field restart cycle, but
        # still inside the current bounded default.
        monotonic_values = iter((0.0, 0.0, 30.0, 60.0, 90.0, 110.0, 120.0))
        monkeypatch.setattr(
            app_fastapi,
            "time",
            SimpleNamespace(monotonic=lambda: next(monotonic_values)),
        )
        monkeypatch.setattr(app_fastapi, "poll_git_reports", poll_status)

        verified, failed = asyncio.run(
            app_fastapi._verify_sync_targets(
                [target],
                expected_branch="main-candidate",
                expected_commit="abc12345",
                poll_interval_sec=0.0,
            )
        )

        assert app_fastapi.Params.GCS_GIT_SYNC_VERIFY_TIMEOUT_SEC == 150.0
        assert len(observed_reports) == 6
        assert verified == ["42"]
        assert failed == []

    """Test git status endpoints"""

    @patch('app_fastapi.git_status_data_all_drones', {
        '1': {
            'status': 'clean',
            'branch': 'main',
            'commit': 'abc12345',
            'uncommitted_changes': [],
            'repo_access_mode': 'https_token_file',
            'git_auth_health_status': 'healthy',
            'git_auth_health_summary': 'HTTPS token-file access is configured and readable for node sync.',
            'git_auth_health_issues': [],
            'mavlink_runtime': {
                'status_source': 'script',
                'management_mode': 'fleet-merge',
                'ref': 'v3.0.10',
                'repo_web_url': 'https://github.com/demo/mavlink-anywhere/tree/v3.0.10',
                'install_dir_present': True,
                'runtime_present': True,
                'runtime_head': 'abc1234',
                'router_service_status': 'active',
                'dashboard_enabled': True,
                'dashboard_listen': '0.0.0.0:9070',
                'dashboard_service_status': 'active',
            },
            'connectivity_runtime': {
                'status_source': 'script',
                'backend': 'smart-wifi-manager',
                'ref': 'v2.1.11',
                'repo_web_url': 'https://github.com/demo/smart-wifi-manager/tree/v2.1.11',
                'install_dir_present': True,
                'mode': 'observe',
                'import_mode': 'replace',
                'profile_present': True,
                'dashboard_listen': '127.0.0.1:9080',
                'service_status': 'active',
            },
            'git_sync_runtime': {
                'status': 'success',
                'summary': 'Git synchronization completed successfully · Coordinator restart scheduled',
                'last_run_at_ms': 1770000000000,
                'updated_units': ['coordinator.service'],
                'service_reload_status': 'updated',
                'service_reload_message': 'Systemd unit updates were applied successfully.',
                'deferred_unit_actions': ['git_sync_mds.service:next_invocation'],
                'coordinator_restart_scheduled': True,
                'connectivity_reconcile_status': 'success',
                'mavlink_runtime_reconcile_status': 'success',
                'mavsdk_runtime_status': 'provisioned',
                'requirements_update_status': 'unchanged',
            },
        },
        '2': {'status': 'clean', 'branch': 'main', 'commit': 'abc12345', 'uncommitted_changes': []}
    })
    @patch('app_fastapi.get_gcs_git_report')
    @patch('app_fastapi.load_config')
    def test_get_git_status(self, mock_load_config, mock_gcs_git_report, test_client):
        """Test GET /api/v1/git/status"""
        mock_load_config.return_value = [
            {'hw_id': 1, 'pos_id': 1, 'ip': '10.0.0.1'},
            {'hw_id': 2, 'pos_id': 2, 'ip': '10.0.0.2'},
        ]
        mock_gcs_git_report.return_value = {'branch': 'main', 'commit': 'abc12345'}
        response = test_client.get("/api/v1/git/status")
        assert response.status_code == 200
        data = response.json()
        assert 'git_status' in data
        assert 'synced_count' in data
        assert data['git_status']['1']['commit'] == 'abc12345'
        assert data['git_status']['1']['ip'] == '10.0.0.1'
        assert data['git_status']['1']['in_sync_with_gcs'] is True
        assert data['git_status']['1']['repo_access_mode'] == 'https_token_file'
        assert data['git_status']['1']['git_auth_health_status'] == 'healthy'
        assert data['git_status']['1']['mavlink_runtime']['tool'] == 'mavlink-anywhere'
        assert data['git_status']['1']['mavlink_runtime']['dashboard_access_mode'] == 'direct'
        assert data['git_status']['1']['mavlink_runtime']['dashboard_url'] == 'http://10.0.0.1:9070'
        assert data['git_status']['1']['connectivity_runtime']['tool'] == 'smart-wifi-manager'
        assert data['git_status']['1']['connectivity_runtime']['dashboard_access_mode'] == 'local_only'
        assert data['git_status']['1']['git_sync_runtime']['service_reload_status'] == 'updated'
        assert data['git_status']['1']['git_sync_runtime']['mavsdk_runtime_status'] == 'provisioned'
        assert data['git_status']['1']['git_sync_runtime']['deferred_unit_actions'] == ['git_sync_mds.service:next_invocation']
        assert data['git_status']['1']['git_sync_runtime']['coordinator_restart_scheduled'] is True
        assert data['git_status']['1']['git_sync_runtime']['recovery_action'] == 'none'
        assert data['needs_sync_count'] == 0

    @patch('app_fastapi.git_status_data_all_drones', {
        '1': {'status': 'clean', 'branch': 'main', 'commit': 'abc12345', 'uncommitted_changes': []},
        '2': {'status': 'clean', 'branch': 'main', 'commit': 'abc12345', 'uncommitted_changes': []}
    })
    @patch('app_fastapi.get_gcs_git_report')
    @patch('app_fastapi.load_config')
    def test_get_git_status_v1(self, mock_load_config, mock_gcs_git_report, test_client):
        """Test GET /api/v1/git/status"""
        mock_load_config.return_value = [
            {'hw_id': 1, 'pos_id': 1, 'ip': '10.0.0.1'},
            {'hw_id': 2, 'pos_id': 2, 'ip': '10.0.0.2'},
        ]
        mock_gcs_git_report.return_value = {'branch': 'main', 'commit': 'abc12345'}

        response = test_client.get("/api/v1/git/status")
        assert response.status_code == 200
        data = response.json()
        assert data['git_status']['1']['commit'] == 'abc12345'
        assert data['gcs_status']['branch'] == 'main'

    @patch('app_fastapi.git_status_data_all_drones', {
        '1': {'status': 'clean', 'branch': 'main-candidate', 'commit': 'old12345', 'uncommitted_changes': []},
        '2': {'status': 'clean', 'branch': 'main-candidate', 'commit': 'old12345', 'uncommitted_changes': []}
    })
    @patch('app_fastapi.get_all_heartbeats')
    @patch('app_fastapi.get_gcs_git_report')
    @patch('app_fastapi.load_config')
    def test_get_git_status_counts_out_of_sync_with_gcs(
        self,
        mock_load_config,
        mock_gcs_git_report,
        mock_get_all_heartbeats,
        test_client,
    ):
        """GET /api/v1/git/status should flag clean-but-behind drones as out of sync with GCS."""
        mock_load_config.return_value = [
            {'hw_id': 1, 'pos_id': 1, 'ip': '10.0.0.1'},
            {'hw_id': 2, 'pos_id': 2, 'ip': '10.0.0.2'},
        ]
        mock_gcs_git_report.return_value = {'branch': 'main-candidate', 'commit': 'new67890'}
        now = time.time()
        mock_get_all_heartbeats.return_value = {
            '1': {'hw_id': '1', 'timestamp': now, 'runtime_mode': 'real'},
            '2': {'hw_id': '2', 'timestamp': now, 'runtime_mode': 'real'},
        }

        response = test_client.get("/api/v1/git/status")

        assert response.status_code == 200
        data = response.json()
        assert data['synced_count'] == 0
        assert data['needs_sync_count'] == 2
        assert data['git_status']['1']['in_sync_with_gcs'] is False

    @patch('app_fastapi.git_status_data_all_drones', {
        '1': {
            'status': 'ahead',
            'branch': 'main-candidate',
            'commit': 'new67890',
            'commits_ahead': 1,
            'commits_behind': 0,
            'uncommitted_changes': [],
        },
        '2': {
            'status': 'ahead',
            'branch': 'main-candidate',
            'commit': 'new67890',
            'commits_ahead': 1,
            'commits_behind': 0,
            'uncommitted_changes': [],
        },
    })
    @patch('app_fastapi.get_all_heartbeats')
    @patch('app_fastapi.get_gcs_git_report')
    @patch('app_fastapi.load_config')
    def test_get_git_status_counts_ahead_as_tracking_drift(
        self,
        mock_load_config,
        mock_gcs_git_report,
        mock_get_all_heartbeats,
        test_client,
    ):
        """GET /api/v1/git/status should report local-ahead repos for review."""
        mock_load_config.return_value = [
            {'hw_id': 1, 'pos_id': 1, 'ip': '10.0.0.1'},
            {'hw_id': 2, 'pos_id': 2, 'ip': '10.0.0.2'},
        ]
        mock_gcs_git_report.return_value = {'branch': 'main-candidate', 'commit': 'new67890'}
        now = time.time()
        mock_get_all_heartbeats.return_value = {
            '1': {'hw_id': '1', 'timestamp': now, 'runtime_mode': 'real'},
            '2': {'hw_id': '2', 'timestamp': now, 'runtime_mode': 'real'},
        }

        response = test_client.get("/api/v1/git/status")

        assert response.status_code == 200
        data = response.json()
        assert data['synced_count'] == 0
        assert data['needs_sync_count'] == 2
        assert data['git_status']['1']['status'] == 'ahead'
        assert data['git_status']['1']['in_sync_with_gcs'] is False

    @patch('app_fastapi.git_status_data_all_drones', {
        '1': {'status': 'clean', 'branch': 'main-candidate', 'commit': 'old12345', 'uncommitted_changes': []},
    })
    @patch('app_fastapi.get_all_heartbeats')
    @patch('app_fastapi.get_gcs_git_report')
    @patch('app_fastapi.load_config')
    def test_get_git_status_keeps_offline_records_out_of_actionable_counts(
        self,
        mock_load_config,
        mock_gcs_git_report,
        mock_get_all_heartbeats,
        test_client,
    ):
        """Offline historical git records stay inspectable without raising false sync warnings."""
        mock_load_config.return_value = [
            {'hw_id': 1, 'pos_id': 1, 'ip': '10.0.0.1'},
        ]
        mock_gcs_git_report.return_value = {'branch': 'main-candidate', 'commit': 'new67890'}
        mock_get_all_heartbeats.return_value = {}

        response = test_client.get("/api/v1/git/status")

        assert response.status_code == 200
        data = response.json()
        assert data['total_drones'] == 1
        assert data['synced_count'] == 0
        assert data['needs_sync_count'] == 0
        assert data['git_status']['1']['in_sync_with_gcs'] is False

    @patch('app_fastapi.git_status_data_all_drones', {
        '1': {'status': 'clean', 'branch': 'release/customer', 'commit': 'abc12345', 'uncommitted_changes': []},
    })
    @patch('app_fastapi.get_all_heartbeats')
    @patch('app_fastapi.get_gcs_git_report')
    @patch('app_fastapi.load_config')
    def test_get_git_status_treats_clean_matching_revision_on_different_branch_as_synced(
        self,
        mock_load_config,
        mock_gcs_git_report,
        mock_get_all_heartbeats,
        test_client,
    ):
        mock_load_config.return_value = [{'hw_id': 1, 'pos_id': 1, 'ip': '10.0.0.1'}]
        mock_gcs_git_report.return_value = {'branch': 'main', 'commit': 'abc12345'}
        mock_get_all_heartbeats.return_value = {
            '1': {'hw_id': '1', 'timestamp': time.time(), 'runtime_mode': 'real'},
        }

        response = test_client.get('/api/v1/git/status')

        assert response.status_code == 200
        data = response.json()
        assert data['git_status']['1']['in_sync_with_gcs'] is True
        assert data['synced_count'] == 1
        assert data['needs_sync_count'] == 0
        assert data['branch_only_count'] == 1

# ============================================================================
# Swarm Management Tests
# ============================================================================

class TestSwarmEndpoints:
    """Test swarm configuration endpoints"""

    @patch('app_fastapi.load_swarm')
    def test_get_swarm_data(self, mock_load, test_client):
        """Test GET /api/v1/config/swarm"""
        mock_load.return_value = [{'hw_id': 1, 'follow': 0}]

        response = test_client.get("/api/v1/config/swarm")
        assert response.status_code == 200
        payload = response.json()
        assert payload['version'] == 1
        assert payload['assignments'] == [{
            'hw_id': 1,
            'follow': 0,
            'offset_x': 0.0,
            'offset_y': 0.0,
            'offset_z': 0.0,
            'frame': 'ned',
        }]
        assert len(payload['revision']) == 64

    @patch('app_fastapi.load_swarm')
    def test_get_swarm_config_v1_returns_envelope(self, mock_load, test_client):
        """Test GET /api/v1/config/swarm"""
        mock_load.return_value = [{'hw_id': 1, 'follow': 0}]

        response = test_client.get("/api/v1/config/swarm")

        assert response.status_code == 200
        payload = response.json()
        assert payload['version'] == 1
        assert payload['assignments'] == [{
            'hw_id': 1,
            'follow': 0,
            'offset_x': 0.0,
            'offset_y': 0.0,
            'offset_z': 0.0,
            'frame': 'ned',
        }]
        assert len(payload['revision']) == 64

    @patch('app_fastapi.save_swarm')
    def test_save_swarm_data(self, mock_save, test_client):
        """Test PUT /api/v1/config/swarm"""
        swarm_data = {'version': 1, 'assignments': [{'hw_id': 1, 'follow': 0}]}

        response = test_client.request("PUT", "/api/v1/config/swarm?commit=false", json=swarm_data)
        assert response.status_code == 200

    @patch('app_fastapi.save_swarm')
    def test_put_swarm_config_v1(self, mock_save, test_client):
        """Test PUT /api/v1/config/swarm"""
        swarm_data = {'version': 1, 'assignments': [{'hw_id': 1, 'follow': 0}]}

        response = test_client.request("PUT", "/api/v1/config/swarm?commit=false", json=swarm_data)

        assert response.status_code == 200
        assert response.json()['status'] == 'success'
        config = response.json()['config']
        assert config['version'] == 1
        assert config['assignments'] == [{
            'hw_id': 1,
            'follow': 0,
            'offset_x': 0.0,
            'offset_y': 0.0,
            'offset_z': 0.0,
            'frame': 'ned',
        }]
        assert len(config['revision']) == 64

    @patch('app_fastapi.save_swarm')
    def test_save_swarm_data_rejects_cycles(self, mock_save, test_client):
        """Test PUT /api/v1/config/swarm rejects cyclic follow chains."""
        swarm_data = {
            'version': 1,
            'assignments': [
                {'hw_id': 1, 'follow': 2, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
                {'hw_id': 2, 'follow': 1, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
            ],
        }

        response = test_client.request("PUT", "/api/v1/config/swarm", json=swarm_data)

        assert response.status_code == 400
        assert 'cycle' in response.json()['detail']
        mock_save.assert_not_called()

    @patch('app_fastapi.save_swarm')
    @patch('app_fastapi.load_swarm')
    def test_request_new_leader_updates_swarm_assignment(self, mock_load, mock_save, test_client):
        """Test PATCH /api/v1/config/swarm/assignments/{hw_id} persists a single assignment update."""
        mock_load.return_value = [
            {'hw_id': 1, 'follow': 0, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
            {'hw_id': 2, 'follow': 1, 'offset_x': 5, 'offset_y': 0, 'offset_z': 0, 'frame': 'body'},
        ]

        response = test_client.request(
            "PATCH",
            "/api/v1/config/swarm/assignments/2",
            json={'follow': 0, 'offset_x': 7, 'offset_y': 1, 'offset_z': 2, 'frame': 'ned'},
        )

        assert response.status_code == 200
        assert response.json()['status'] == 'success'
        saved_swarm = mock_save.call_args[0][0]
        assert saved_swarm[1]['hw_id'] == 2
        assert saved_swarm[1]['follow'] == 0
        assert saved_swarm[1]['offset_x'] == 7.0
        assert saved_swarm[1]['offset_y'] == 1.0
        assert saved_swarm[1]['offset_z'] == 2.0
        assert saved_swarm[1]['frame'] == 'ned'

    @patch('app_fastapi.save_swarm')
    @patch('app_fastapi.load_swarm')
    def test_patch_swarm_assignment_v1_updates_swarm_assignment(self, mock_load, mock_save, test_client):
        """Test PATCH /api/v1/config/swarm/assignments/{hw_id} persists a single assignment update."""
        mock_load.return_value = [
            {'hw_id': 1, 'follow': 0, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
            {'hw_id': 2, 'follow': 1, 'offset_x': 5, 'offset_y': 0, 'offset_z': 0, 'frame': 'body'},
        ]

        response = test_client.request(
            "PATCH",
            "/api/v1/config/swarm/assignments/2",
            json={'follow': 0, 'offset_x': 7, 'offset_y': 1, 'offset_z': 2, 'frame': 'ned'},
        )

        assert response.status_code == 200
        assert response.json()['status'] == 'success'
        saved_swarm = mock_save.call_args[0][0]
        assert saved_swarm[1]['hw_id'] == 2
        assert saved_swarm[1]['follow'] == 0
        assert saved_swarm[1]['offset_x'] == 7.0
        assert saved_swarm[1]['offset_y'] == 1.0
        assert saved_swarm[1]['offset_z'] == 2.0
        assert saved_swarm[1]['frame'] == 'ned'

    @patch('app_fastapi.save_swarm')
    @patch('app_fastapi.load_swarm')
    def test_request_new_leader_partial_update_preserves_offsets(self, mock_load, mock_save, test_client):
        """Test PATCH /api/v1/config/swarm/assignments/{hw_id} keeps existing offsets/frame when only follow changes."""
        mock_load.return_value = [
            {'hw_id': 1, 'follow': 0, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
            {'hw_id': 2, 'follow': 1, 'offset_x': 5, 'offset_y': 2, 'offset_z': 3, 'frame': 'body'},
        ]

        response = test_client.request(
            "PATCH",
            "/api/v1/config/swarm/assignments/2",
            json={'follow': 0},
        )

        assert response.status_code == 200
        saved_swarm = mock_save.call_args[0][0]
        assert saved_swarm[1]['hw_id'] == 2
        assert saved_swarm[1]['follow'] == 0
        assert saved_swarm[1]['offset_x'] == 5
        assert saved_swarm[1]['offset_y'] == 2
        assert saved_swarm[1]['offset_z'] == 3
        assert saved_swarm[1]['frame'] == 'body'

    @patch('app_fastapi.load_swarm')
    def test_request_new_leader_rejects_self_follow(self, mock_load, test_client):
        """Test PATCH /api/v1/config/swarm/assignments/{hw_id} rejects invalid self-follow changes."""
        mock_load.return_value = [
            {'hw_id': 1, 'follow': 0, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
        ]

        response = test_client.request(
            "PATCH",
            "/api/v1/config/swarm/assignments/1",
            json={'follow': 1},
        )

        assert response.status_code == 400
        assert response.json()['detail'] == 'A drone cannot follow itself'

    @patch('app_fastapi.load_swarm')
    def test_request_new_leader_rejects_cycle_creation(self, mock_load, test_client):
        """Test PATCH /api/v1/config/swarm/assignments/{hw_id} rejects updates that would create a follow loop."""
        mock_load.return_value = [
            {'hw_id': 1, 'follow': 0, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
            {'hw_id': 2, 'follow': 1, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
            {'hw_id': 3, 'follow': 2, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
        ]

        response = test_client.request(
            "PATCH",
            "/api/v1/config/swarm/assignments/1",
            json={'follow': 3},
        )

        assert response.status_code == 400
        assert response.json()['detail'] == 'Follow update would create a cycle for hw_id=1'

    @patch('app_fastapi.load_swarm')
    def test_request_new_leader_rejects_cycle(self, mock_load, test_client):
        """Test PATCH /api/v1/config/swarm/assignments/{hw_id} rejects updates that introduce a cycle."""
        mock_load.return_value = [
            {'hw_id': 1, 'follow': 0, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
            {'hw_id': 2, 'follow': 1, 'offset_x': 0, 'offset_y': 0, 'offset_z': 0, 'frame': 'ned'},
        ]

        response = test_client.request(
            "PATCH",
            "/api/v1/config/swarm/assignments/1",
            json={'follow': 2},
        )

        assert response.status_code == 400
        assert 'cycle' in response.json()['detail']


# ============================================================================
# Swarm Trajectory Tests
# ============================================================================

class TestSwarmTrajectoryEndpoints:
    """Test swarm trajectory route registration after FastAPI migration."""

    def test_swarm_trajectory_routes_registered(self):
        """All routes used by the React page should be present on FastAPI."""
        from app_fastapi import app

        route_paths = {route.path for route in app.routes}

        expected_paths = {
            '/api/v1/swarm-trajectories/leaders',
            '/api/v1/swarm-trajectories/upload/{leader_id}',
            '/api/v1/swarm-trajectories/process',
            '/api/v1/swarm-trajectories/process/jobs',
            '/api/v1/swarm-trajectories/process/jobs/{job_id}',
            '/api/v1/swarm-trajectories/process/jobs/{job_id}/cancel',
            '/api/v1/swarm-trajectories/recommendation',
            '/api/v1/swarm-trajectories/status',
            '/api/v1/swarm-trajectories/validate',
            '/api/v1/swarm-trajectories/preview',
            '/api/v1/swarm-trajectories/elevation/batch',
            '/api/v1/swarm-trajectories/clear-processed',
            '/api/v1/swarm-trajectories/clear',
            '/api/v1/swarm-trajectories/clear-leader/{leader_id}',
            '/api/v1/swarm-trajectories/remove/{leader_id}',
            '/api/v1/swarm-trajectories/download/{drone_id}',
            '/api/v1/swarm-trajectories/download-kml/{drone_id}',
            '/api/v1/swarm-trajectories/download-cluster-kml/{leader_id}',
            '/api/v1/swarm-trajectories/clear-drone/{drone_id}',
            '/api/v1/swarm-trajectories/commit',
        }

        missing_paths = expected_paths - route_paths
        assert not missing_paths, f"Missing swarm trajectory routes: {sorted(missing_paths)}"

    def test_swarm_trajectory_process_rejects_malformed_json_with_shared_error_envelope(self, test_client):
        response = test_client.post(
            "/api/v1/swarm-trajectories/process",
            data="{bad",
            headers={"content-type": "application/json"},
        )

        assert response.status_code == 422
        payload = response.json()
        assert payload["error"] == "Validation error"
        assert isinstance(payload["detail"], list)
        assert payload["detail"][0]["loc"][0] == "body"
        assert payload["path"] == "/api/v1/swarm-trajectories/process"

    def test_retired_trajectory_commit_reports_gone(self, test_client):
        response = test_client.post("/api/v1/swarm-trajectories/commit", json={"message":"legacy"})
        assert response.status_code == 410
        assert "retired" in response.json()["detail"]


# ============================================================================
# Command Tests
# ============================================================================

def _prepared_launch_result(config):
    target_ids = [str(drone["hw_id"]) for drone in config]
    return {
        "all_prepared": True,
        "blocked_ids": [],
        "unavailable_ids": [],
        "preparation_tokens": {
            target_id: f"prepare-{target_id}-" + ("x" * 48)
            for target_id in target_ids
        },
        "results": {
            target_id: {
                "success": True,
                "ready": True,
                "summary": "Ready for launch",
                "category": "ready",
                "prepare_state": "ready",
            }
            for target_id in target_ids
        },
    }

class TestCommandEndpoints:
    """Test command submission endpoints"""

    @pytest.fixture(autouse=True)
    def command_submission_runtime(self, monkeypatch):
        """Capture background submission work for explicit route-test advancement."""
        import app_fastapi

        coordinator = DeferredSubmissionCoordinator()
        monkeypatch.setattr(app_fastapi, "command_submission_coordinator", coordinator)
        # These are in-process route tests with synthetic aircraft, not a
        # rehearsal against any Docker fleet running beside pytest. The real
        # callback endpoint guard has separate mismatch/exception coverage.
        monkeypatch.setattr(app_fastapi, "sitl_control_service", SimpleNamespace(
            callback_endpoint_mismatches=lambda _targets: [],
        ), raising=False)
        return coordinator

    def test_submit_command_rejects_malformed_json(self, test_client):
        response = test_client.post(
            "/api/v1/commands",
            data="{bad",
            headers={"content-type": "application/json"},
        )

        assert response.status_code == 422
        assert response.json()["detail"][0]["type"] == "json_invalid"

    @patch('app_fastapi.fleet_rpc_service.prepare_launch', new_callable=AsyncMock)
    @patch('app_fastapi.fleet_rpc_service.dispatch', new_callable=AsyncMock)
    @patch('app_fastapi.get_command_tracker')
    @patch('app_fastapi.load_config')
    def test_submit_command(
        self,
        mock_load,
        mock_get_tracker,
        mock_dispatch,
        mock_prepare,
        test_client,
        mock_config,
        command_submission_runtime,
    ):
        """POST returns only a stable receipt for asynchronously tracked work."""
        from command_tracker import CommandTracker

        mock_load.return_value = mock_config
        tracker = CommandTracker(max_commands=20)
        mock_get_tracker.return_value = tracker
        mock_prepare.return_value = _prepared_launch_result(mock_config)
        mock_dispatch.return_value = {
            'success': 2, 'failed': 0, 'offline': 0, 'rejected': 0, 'errors': 0,
            'result_summary': '2 accepted', 'results': {
                '1': {'success': True, 'category': 'accepted'},
                '2': {'success': True, 'category': 'accepted'}
            }
        }

        # Canonical request format uses snake_case field names.
        command_data = {
            'mission_type': 10,  # TAKE_OFF
            'trigger_time': 0,
            'target_scope': 'all',
        }

        response = test_client.post("/api/v1/commands", json=command_data)
        assert response.status_code == 202
        data = response.json()

        assert data['accepted_for_tracking'] is True
        assert data['command_id']
        assert data['mission_type'] == 10
        assert data['target_drones'] == ['1', '2']
        assert data['replayed'] is False
        assert data['tracking_url'] == f"/api/v1/commands/{data['command_id']}"
        assert set(data) == {
            'accepted_for_tracking',
            'command_id',
            'idempotency_key',
            'replayed',
            'mission_type',
            'mission_name',
            'target_drones',
            'tracking_url',
            'message',
            'timestamp',
        }

        asyncio.run(command_submission_runtime.run_all())
        status = asyncio.run(tracker.get_status(data['command_id']))
        assert status['phase'] == 'pending_execution'
        assert status['acks']['accepted'] == 2

    @patch('app_fastapi.get_command_tracker')
    @patch('app_fastapi.load_config')
    def test_submit_command_accepts_canonical_snake_case_envelope(
        self,
        mock_load,
        mock_get_tracker,
        test_client,
        mock_config,
    ):
        from command_tracker import CommandTracker

        mock_load.return_value = mock_config
        mock_get_tracker.return_value = CommandTracker(max_commands=20)
        response = test_client.post("/api/v1/commands", json={
            'mission_type': 'TAKE_OFF',
            'trigger_time': 0,
            'target_drone_ids': ['1'],
            'operator_label': 'Takeoff',
        })

        assert response.status_code == 202
        data = response.json()
        assert data['accepted_for_tracking'] is True
        assert data['mission_type'] == 10
        assert data['target_drones'] == ['1']

    @patch('app_fastapi.fleet_rpc_service.prepare_launch', new_callable=AsyncMock)
    @patch('app_fastapi.fleet_rpc_service.dispatch', new_callable=AsyncMock)
    @patch('app_fastapi.get_command_tracker')
    @patch('app_fastapi.load_config')
    def test_submit_command_replays_existing_idempotent_submission(
        self,
        mock_load,
        mock_get_tracker,
        mock_dispatch,
        mock_prepare,
        test_client,
        mock_config,
        command_submission_runtime,
    ):
        from command_tracker import CommandTracker

        tracker = CommandTracker(max_commands=20)
        mock_get_tracker.return_value = tracker
        mock_load.return_value = mock_config
        mock_prepare.return_value = _prepared_launch_result(mock_config)
        mock_dispatch.return_value = {
            'success': 2, 'failed': 0, 'offline': 0, 'rejected': 0, 'errors': 0,
            'result_summary': '2 accepted', 'results': {
                '1': {'success': True, 'category': 'accepted'},
                '2': {'success': True, 'category': 'accepted'}
            }
        }

        payload = {
            'mission_type': 10,
            'trigger_time': 0,
            'target_scope': 'all',
            'idempotency_key': 'retry-123',
        }

        first = test_client.post("/api/v1/commands", json=payload)
        second = test_client.post("/api/v1/commands", json=payload)

        assert first.status_code == 202
        assert second.status_code == 202
        first_body = first.json()
        second_body = second.json()
        assert first_body['replayed'] is False
        assert second_body['replayed'] is True
        assert second_body['command_id'] == first_body['command_id']
        assert second_body['idempotency_key'] == 'retry-123'
        assert mock_dispatch.await_count == 0

        asyncio.run(command_submission_runtime.run_all())
        assert mock_dispatch.await_count == 1

    @patch('app_fastapi.get_command_tracker')
    @patch('app_fastapi.load_config')
    def test_submit_command_rejects_conflicting_idempotency_key_reuse(
        self,
        mock_load,
        mock_get_tracker,
        test_client,
        mock_config,
    ):
        from command_tracker import CommandTracker

        tracker = CommandTracker(max_commands=20)
        mock_get_tracker.return_value = tracker
        mock_load.return_value = mock_config
        first = test_client.post(
            "/api/v1/commands",
            json={
                'mission_type': 10,
                'trigger_time': 0,
                'target_scope': 'all',
                'idempotency_key': 'retry-123',
            },
        )
        second = test_client.post(
            "/api/v1/commands",
            json={
                'mission_type': 101,
                'trigger_time': 0,
                'target_scope': 'all',
                'idempotency_key': 'retry-123',
            },
        )

        assert first.status_code == 202
        assert second.status_code == 409
        assert 'idempotency_key' in second.json()['detail']

    @patch('app_fastapi.load_origin')
    @patch('app_fastapi.fleet_rpc_service.prepare_launch', new_callable=AsyncMock)
    @patch('app_fastapi.fleet_rpc_service.dispatch', new_callable=AsyncMock)
    @patch('app_fastapi.load_config')
    def test_submit_command_preserves_valid_zero_origin_coordinates(
        self,
        mock_load,
        mock_dispatch,
        mock_prepare,
        mock_load_origin,
        test_client,
        mock_config,
        command_submission_runtime,
    ):
        mock_load.return_value = mock_config
        mock_load_origin.return_value = {
            'lat': 0.0,
            'lon': 0.0,
            'alt': 4.5,
            'timestamp': '2026-04-03T00:00:00',
            'alt_source': 'manual',
        }
        mock_prepare.return_value = _prepared_launch_result(mock_config)
        mock_dispatch.return_value = {
            'success': 2, 'failed': 0, 'offline': 0, 'rejected': 0, 'errors': 0,
            'result_summary': '2 accepted', 'results': {
                '1': {'success': True, 'category': 'accepted'},
                '2': {'success': True, 'category': 'accepted'}
            }
        }

        response = test_client.post("/api/v1/commands", json={
            'mission_type': 10,
            'trigger_time': 0,
            'target_scope': 'all',
            'auto_global_origin': True,
        })

        assert response.status_code == 202
        asyncio.run(command_submission_runtime.run_all())
        sent_payload = mock_dispatch.await_args.args[1]
        assert sent_payload['origin']['lat'] == 0.0
        assert sent_payload['origin']['lon'] == 0.0
        assert sent_payload['origin']['alt'] == 4.5

    @patch('app_fastapi.fleet_rpc_service.prepare_launch', new_callable=AsyncMock)
    @patch('app_fastapi.fleet_rpc_service.dispatch', new_callable=AsyncMock)
    @patch('app_fastapi.load_config')
    @patch('app_fastapi.get_swarm_trajectory_folders')
    @patch('app_fastapi.swarm_trajectory_service.get_validation_payload')
    @patch('app_fastapi.swarm_trajectory_service.get_dispatch_package_payload')
    @patch('app_fastapi.swarm_trajectory_service.get_processing_status_payload')
    def test_submit_command_swarm_trajectory_uses_selected_processed_timeout_budget(
        self,
        mock_status,
        mock_package,
        mock_validation,
        mock_folders,
        mock_load,
        mock_dispatch,
        mock_prepare,
        test_client,
        mock_config,
        tmp_path,
        command_submission_runtime,
    ):
        mock_load.return_value = mock_config
        mock_validation.return_value = {'success': True, 'ready': True, 'blockers': []}
        mock_package.return_value = {'revision': 'test-revision', 'files': {'1': 'a' * 64}}
        mock_prepare.return_value = _prepared_launch_result(mock_config)
        mock_dispatch.return_value = {
            'success': 1, 'failed': 0, 'offline': 0, 'rejected': 0, 'errors': 0,
            'result_summary': '1 accepted', 'results': {
                '1': {'success': True, 'category': 'accepted'}
            }
        }
        mock_status.return_value = {
            'status': {
                'processed_drones': [1, 2],
                'follow_map': {'1': 0, '2': 1},
            }
        }

        processed_dir = tmp_path / "swarm_trajectory" / "processed"
        processed_dir.mkdir(parents=True)
        (processed_dir / "Drone 1.csv").write_text("t,alt\n0,10\n100,25\n", encoding="utf-8")
        (processed_dir / "Drone 2.csv").write_text("t,alt\n0,10\n500,25\n", encoding="utf-8")
        mock_folders.return_value = {
            'base': str(tmp_path / "swarm_trajectory"),
            'raw': str(tmp_path / "swarm_trajectory" / "raw"),
            'processed': str(processed_dir),
            'plots': str(tmp_path / "swarm_trajectory" / "plots"),
        }

        response = test_client.post(
            "/api/v1/commands",
            json={
                'mission_type': 4,
                'trigger_time': 0,
                'target_drone_ids': ['1'],
            },
        )

        assert response.status_code == 202
        data = response.json()
        assert data['accepted_for_tracking'] is True

        asyncio.run(command_submission_runtime.run_all())
        import app_fastapi

        status = asyncio.run(app_fastapi.get_command_tracker().get_status(data['command_id']))
        # The authoritative budget starts after asynchronous preparation and
        # includes the shared future trigger chosen for strict-sync missions.
        # Remove that scheduled wait using one GCS status snapshot; the
        # remaining mission budget must come from selected Drone 1's 100 s CSV,
        # not unselected Drone 2's 500 s CSV.
        remaining_budget_ms = status['timeout_at'] - status['observed_at']
        scheduled_wait_ms = max(
            0,
            (status['params']['trigger_time'] * 1000) - status['observed_at'],
        )
        mission_budget_ms = remaining_budget_ms - scheduled_wait_ms
        assert 539000 <= mission_budget_ms <= 540100
        assert status['phase'] == 'pending_execution'
        mock_dispatch.assert_awaited_once()

    @patch('app_fastapi.fleet_rpc_service.dispatch', new_callable=AsyncMock)
    @patch('app_fastapi.fleet_rpc_service.prepare_launch', new_callable=AsyncMock)
    @patch('app_fastapi.load_config')
    def test_submit_command_rejects_coordinated_takeoff_when_live_probe_fails(
        self,
        mock_load,
        mock_prepare,
        mock_dispatch,
        test_client,
        mock_config,
        command_submission_runtime,
    ):
        mock_load.return_value = mock_config
        mock_prepare.return_value = {
            'all_prepared': False,
            'blocked_ids': ['1'],
            'unavailable_ids': [],
            'preparation_tokens': {},
            'results': {
                '1': {
                    'summary': 'waiting for PX4 armability',
                    'ready': False,
                    'category': 'blocked',
                    'prepare_state': 'blocked',
                },
            },
        }

        response = test_client.post(
            "/api/v1/commands",
            json={
                'mission_type': 10,
                'trigger_time': 0,
                'takeoff_mode': 'coordinated',
                'target_drone_ids': ['1', '2'],
            },
        )

        assert response.status_code == 202
        body = response.json()
        assert body['accepted_for_tracking'] is True

        asyncio.run(command_submission_runtime.run_all())
        import app_fastapi

        status = asyncio.run(app_fastapi.get_command_tracker().get_status(body['command_id']))
        assert status['phase'] == 'terminal'
        assert status['outcome'] == 'failed'
        assert status['preparations']['blocked'] == 1
        mock_prepare.assert_awaited_once()
        mock_dispatch.assert_not_awaited()

    @patch('app_fastapi.fleet_rpc_service.dispatch', new_callable=AsyncMock)
    @patch('app_fastapi.load_config')
    @patch('app_fastapi.swarm_trajectory_service.get_processing_status_payload')
    def test_submit_command_rejects_invalid_swarm_trajectory_subset(
        self,
        mock_status,
        mock_load,
        mock_dispatch,
        test_client,
        mock_config,
    ):
        mock_load.return_value = [
            *mock_config,
            {
                'pos_id': 3,
                'hw_id': '3',
                'ip': '192.168.1.103',
                'mavlink_port': 14542,
            },
        ]
        mock_status.return_value = {
            'status': {
                'processed_drones': [1, 2, 3],
                'follow_map': {'1': 0, '2': 1, '3': 2},
            }
        }

        response = test_client.post(
            "/api/v1/commands",
            json={
                'mission_type': 4,
                'trigger_time': 0,
                'target_drone_ids': ['2', '3'],
            },
        )

        assert response.status_code == 400
        assert 'Unsafe Swarm Trajectory target set' in response.json()['detail']
        mock_dispatch.assert_not_awaited()

    @patch('app_fastapi.load_config')
    def test_submit_command_rejects_unmatched_target_drones(
        self,
        mock_load,
        test_client,
        mock_config,
    ):
        mock_load.return_value = mock_config

        response = test_client.post(
            "/api/v1/commands",
            json={
                'mission_type': 10,
                'trigger_time': 0,
                'target_drone_ids': ['999'],
            },
        )

        assert response.status_code == 400
        assert response.json()['detail'] == (
            'Unknown target hardware ID(s): 999. No command was dispatched.'
        )

    @patch('app_fastapi.fleet_rpc_service.dispatch', new_callable=AsyncMock)
    @patch('app_fastapi.load_config')
    def test_submit_command_targets_hardware_id_not_ambiguous_position_id(
        self,
        mock_load,
        mock_dispatch,
        test_client,
        command_submission_runtime,
    ):
        mock_load.return_value = [
            {'hw_id': 1, 'pos_id': 2, 'ip': '10.0.0.1'},
            {'hw_id': 2, 'pos_id': 1, 'ip': '10.0.0.2'},
        ]
        mock_dispatch.return_value = {
            'success': 1, 'failed': 0, 'offline': 0, 'rejected': 0, 'errors': 0,
            'result_summary': '1 accepted',
            'results': {'1': {'success': True, 'category': 'accepted'}},
        }

        response = test_client.post(
            '/api/v1/commands',
            json={'mission_type': 101, 'trigger_time': 0, 'target_drone_ids': ['1']},
        )

        assert response.status_code == 202
        asyncio.run(command_submission_runtime.run_all())
        dispatched_targets = mock_dispatch.await_args.args[0]
        assert [drone['hw_id'] for drone in dispatched_targets] == [1]

    @patch('app_fastapi.fleet_rpc_service.dispatch', new_callable=AsyncMock)
    @patch('app_fastapi.load_config')
    def test_submit_command_rejects_partial_unknown_target_set_without_dispatch(
        self,
        mock_load,
        mock_dispatch,
        test_client,
        mock_config,
    ):
        mock_load.return_value = mock_config

        response = test_client.post(
            '/api/v1/commands',
            json={'mission_type': 101, 'trigger_time': 0, 'target_drone_ids': ['1', '999']},
        )

        assert response.status_code == 400
        assert 'Unknown target hardware ID(s): 999' in response.json()['detail']
        mock_dispatch.assert_not_awaited()

    @patch('app_fastapi.fleet_rpc_service.dispatch', new_callable=AsyncMock)
    @patch('app_fastapi.load_config')
    def test_submit_command_rejects_duplicate_configured_hardware_identity(
        self,
        mock_load,
        mock_dispatch,
        test_client,
    ):
        mock_load.return_value = [
            {'hw_id': 1, 'pos_id': 1, 'ip': '10.0.0.1'},
            {'hw_id': 1, 'pos_id': 2, 'ip': '10.0.0.2'},
        ]

        response = test_client.post(
            '/api/v1/commands',
            json={'mission_type': 101, 'trigger_time': 0, 'target_scope': 'all'},
        )

        assert response.status_code == 409
        assert 'duplicate hardware IDs: 1' in response.json()['detail']
        assert 'No command was dispatched' in response.json()['detail']
        mock_dispatch.assert_not_awaited()


# ============================================================================
# Error Handling Tests
# ============================================================================

class TestErrorHandling:
    """Test error handling"""

    def test_404_not_found(self, test_client):
        """Test 404 error for non-existent endpoint"""
        response = test_client.get("/nonexistent-endpoint")
        assert response.status_code == 404
        assert response.json()["error"] == "Not found"
        assert response.json()["path"] == "/nonexistent-endpoint"

    def test_invalid_json(self, test_client):
        """Test handling of invalid JSON in POST request"""
        response = test_client.request(
            "PUT",
            "/api/v1/config/fleet",
            data="invalid json",
            headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 422
        assert response.json()["error"] == "Validation error"
        assert response.json()["detail"][0]["type"] == "json_invalid"


class TestAPIV1Aliases:
    """Test canonical v1 aliases for the current GCS API surface."""

    def test_route_inventory_includes_current_core_surfaces(self, test_client):
        routes = {route.path for route in test_client.app.routes}

        expected_routes = {
            "/ping",
            "/health",
            "/api/v1/system/health",
            "/api/v1/fleet/telemetry",
            "/api/v1/fleet/heartbeats",
            "/api/v1/fleet/candidates",
            "/api/v1/fleet/candidates/{candidate_id}",
            "/api/v1/fleet/candidates/announce",
            "/api/v1/fleet/candidates/{candidate_id}/accept",
            "/api/v1/fleet/candidates/{candidate_id}/replace",
            "/api/v1/fleet/candidates/{candidate_id}/recover",
            "/api/v1/fleet/candidates/{candidate_id}/reject",
            "/api/v1/fleet/candidates/{candidate_id}/ignore",
            "/api/v1/fleet/network-status",
            "/api/v1/config/fleet",
            "/api/v1/config/fleet/validation",
            "/api/v1/config/fleet/trajectory-start-positions",
            "/api/v1/config/fleet/trajectory-start-positions/{pos_id}",
            "/api/v1/config/swarm",
            "/api/v1/config/swarm/assignments/{hw_id}",
            "/api/v1/origin",
            "/api/v1/navigation/global-origin",
            "/api/v1/origin/elevation",
            "/api/v1/origin/bootstrap",
            "/api/v1/origin/deviations",
            "/api/v1/origin/compute",
            "/api/v1/origin/launch-positions",
            "/api/v1/git/status",
            "/api/v1/shows/skybrush",
            "/api/v1/shows/custom",
            "/api/v1/shows/custom/source",
            "/api/v1/shows/skybrush/import",
            "/api/v1/shows/custom/import",
            "/api/v1/shows/skybrush/metrics",
            "/api/v1/shows/skybrush/safety-report",
            "/api/v1/shows/skybrush/validation",
            "/api/v1/shows/skybrush/deployments",
            "/api/v1/shows/skybrush/archives/source",
            "/api/v1/shows/skybrush/archives/raw",
            "/api/v1/shows/skybrush/archives/processed",
            "/api/v1/shows/skybrush/plots",
            "/api/v1/shows/skybrush/plots/{filename}",
            "/api/v1/shows/custom/preview",
            "/api/v1/commands",
            "/api/v1/commands/policy/precision-move",
            "/api/v1/commands/{command_id}",
            "/api/v1/commands/recent",
            "/api/v1/commands/active",
            "/api/v1/commands/statistics",
            "/api/v1/command-reports/execution-start",
            "/api/v1/command-reports/execution-result",
            "/api/v1/swarm-trajectories/leaders",
            "/api/v1/swarm-trajectories/upload/{leader_id}",
            "/api/v1/swarm-trajectories/process",
            "/api/v1/swarm-trajectories/process/jobs",
            "/api/v1/swarm-trajectories/process/jobs/{job_id}",
            "/api/v1/swarm-trajectories/process/jobs/{job_id}/cancel",
            "/api/v1/swarm-trajectories/recommendation",
            "/api/v1/swarm-trajectories/status",
            "/api/v1/swarm-trajectories/validate",
            "/api/v1/swarm-trajectories/preview",
            "/api/v1/swarm-trajectories/elevation/batch",
            "/api/v1/swarm-trajectories/policy",
            "/api/v1/swarm-trajectories/clear-processed",
            "/api/v1/swarm-trajectories/clear",
            "/api/v1/swarm-trajectories/clear-leader/{leader_id}",
            "/api/v1/swarm-trajectories/remove/{leader_id}",
            "/api/v1/swarm-trajectories/download/{drone_id}",
            "/api/v1/swarm-trajectories/download-kml/{drone_id}",
            "/api/v1/swarm-trajectories/download-cluster-kml/{leader_id}",
            "/api/v1/swarm-trajectories/clear-drone/{drone_id}",
            "/api/v1/swarm-trajectories/commit",
            "/api/logs/sources",
            "/api/logs/sessions",
            "/api/logs/sessions/{session_id}",
            "/api/logs/stream",
            "/api/logs/frontend",
            "/api/logs/export",
            "/api/logs/drone/{drone_id}/export",
            "/api/logs/drone/{drone_id}/sessions",
            "/api/logs/drone/{drone_id}/sessions/{session_id}",
            "/api/logs/drone/{drone_id}/stream",
            "/api/logs/drone/{drone_id}/ulog/policy",
            "/api/logs/drone/{drone_id}/ulog/files",
            "/api/logs/drone/{drone_id}/ulog/files/{log_id}/download",
            "/api/logs/drone/{drone_id}/ulog/downloads/{job_id}",
            "/api/logs/drone/{drone_id}/ulog/downloads/{job_id}/content",
            "/api/logs/drone/{drone_id}/ulog/erase-all",
            "/api/logs/config",
            "/api/sar/mission/plan",
            "/api/sar/mission/launch",
            "/api/sar/mission/{mission_id}/status",
            "/api/sar/mission/{mission_id}/handoff",
            "/api/sar/mission/{mission_id}/pause",
            "/api/sar/mission/{mission_id}/abort",
            "/api/sar/mission/{mission_id}/progress",
            "/api/sar/findings",
            "/api/sar/findings/{finding_id}",
            "/api/sar/elevation/batch",
            "/ws/telemetry",
            "/ws/heartbeats",
            "/ws/git-status",
        }

        assert expected_routes.issubset(routes)

    def test_v1_health_alias(self, test_client):
        response = test_client.get("/api/v1/system/health")

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert "timestamp" in data
        assert isinstance(data["uptime_seconds"], (int, float))
        assert data["uptime_seconds"] >= 0
        assert "version" in data

    def test_v1_fleet_telemetry_alias(self, test_client):
        response = test_client.get("/api/v1/fleet/telemetry")

        assert response.status_code == 200
        data = response.json()
        assert "telemetry" in data
        assert "total_drones" in data
        assert "online_drones" in data

    def test_v1_fleet_heartbeat_post_alias(self, test_client):
        payload = {
            "hw_id": "1",
            "pos_id": 1,
            "detected_pos_id": 1,
            "ip": "192.168.1.101",
            "timestamp": 1700000000000,
            "network_info": {},
            "runtime_mode": "sitl",
        }

        response = test_client.post("/api/v1/fleet/heartbeats", json=payload)

        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["message"] == "Heartbeat received"

    def test_v1_fleet_heartbeats_alias(self, test_client):
        response = test_client.get("/api/v1/fleet/heartbeats")

        assert response.status_code == 200
        data = response.json()
        assert "heartbeats" in data
        assert "online_count" in data
        assert "timestamp" in data

    def test_v1_fleet_network_status_alias(self, test_client):
        response = test_client.get("/api/v1/fleet/network-status")

        assert response.status_code == 200
        data = response.json()
        assert "network_status" in data
        assert "reachable_count" in data
        assert "timestamp" in data


def test_altitude_policy_rebuilds_cached_verdict_and_does_not_invent_source_time():
    import app_fastapi
    record = {'global_position_valid': True, 'position_alt': 150, 'home_position_set': True,
        'relative_altitude_m': 5, 'global_position_timestamp_ms': 1700000001000, 'update_time': 10,
        'altitude_report': {'display_m': 5, 'source': 'relative_home', 'relative_home_m': 5, 'stale': False}}
    app_fastapi._ensure_altitude_policy_fields(record, 1700000010000)
    assert record['altitude_report']['stale']
    assert record['altitude_report']['freshness_ms'] == 9000
    record.pop('global_position_timestamp_ms')
    app_fastapi._ensure_altitude_policy_fields(record, 1700000010000)
    assert record['altitude_report']['freshness_ms'] is None
    assert record['altitude_report']['timing_status'] == 'unknown'


def test_enrollment_uses_selected_station_show(monkeypatch):
    import app_fastapi
    import station_show_geometry

    resolver = Mock(return_value=(4.0, -2.0))
    validate = Mock(return_value={"updated_config": []})
    monkeypatch.setattr(station_show_geometry, "station_geometry_options", lambda deps: {"trajectory_resolver": resolver})
    monkeypatch.setattr(app_fastapi, "validate_and_process_config", validate)
    app_fastapi._validate_fleet_config([])
    validate.assert_called_once_with([], trajectory_resolver=resolver)


def test_archive_station_skips_git_subprocesses(tmp_path, monkeypatch):
    import config

    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.setattr(config, "BASE_DIR", str(tmp_path))
    report = Mock()
    monkeypatch.setattr(config, "get_local_git_report", report)
    assert 'error' in config.get_gcs_git_report()
    report.assert_not_called()
    (tmp_path / ".git").write_text("gitdir: ../metadata")
    config.get_gcs_git_report()
    report.assert_called_once_with()
