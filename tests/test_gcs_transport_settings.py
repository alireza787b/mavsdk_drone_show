"""GCS preferences must reach constructed services and remain distinct from saved values."""

from types import SimpleNamespace
import pytest
from src.settings.gcs_preferences import resolve_gcs_settings
from src.settings.env_registry import EnvRegistryError
from fleet_rpc import FleetRPCService
from fleet_telemetry import FleetTelemetryPoller
from command_submission_coordinator import CommandSubmissionCoordinator


def test_runtime_snapshot_constructs_the_requested_separate_pools_and_polling_policy():
    base = SimpleNamespace(GCS_FLEET_RPC_CONCURRENCY=48, GCS_FLEET_RECOVERY_CONCURRENCY=16,
                           drone_api_port=7070)
    overrides = {'MDS_GCS_FLEET_RPC_CONCURRENCY': 3, 'MDS_GCS_FLEET_RECOVERY_CONCURRENCY': 2,
                 'MDS_GCS_TELEMETRY_POLL_INTERVAL_SEC': 0.25,
                 'MDS_GCS_TELEMETRY_REQUEST_TIMEOUT_SEC': 1.5,
                 'MDS_GCS_COMMAND_SUBMISSION_CONCURRENCY': 4,
                 'MDS_GCS_COMMAND_RECOVERY_SUBMISSION_CONCURRENCY': 1}
    resolved = resolve_gcs_settings(base, overrides)
    rpc = FleetRPCService(resolved.params)
    poller = FleetTelemetryPoller(resolved.params, lambda: [], lambda *_: None)
    coordinator = CommandSubmissionCoordinator(resolved.params)
    assert (rpc._routine_limit, rpc._recovery_limit) == (3, 2)
    assert (coordinator._routine_limit, coordinator._recovery_limit) == (4, 1)
    assert poller.limit == 3 and poller.interval == 0.25 and poller.request_timeout == 1.5
    assert base.GCS_FLEET_RPC_CONCURRENCY == 48
    overrides['MDS_GCS_FLEET_RPC_CONCURRENCY'] = 7
    base.GCS_FLEET_RPC_CONCURRENCY = 99
    assert resolved.params.GCS_FLEET_RPC_CONCURRENCY == 3
    assert resolved.values['MDS_GCS_FLEET_RPC_CONCURRENCY'] == '3'


def test_inherited_installation_value_is_preserved_and_project_override_wins():
    base = SimpleNamespace(GCS_FLEET_RPC_CONCURRENCY=12)
    key = 'MDS_GCS_FLEET_RPC_CONCURRENCY'
    inherited = resolve_gcs_settings(base, {})
    assert inherited.inherited[key] == inherited.values[key] == '12'
    overridden = resolve_gcs_settings(base, {key: 6})
    assert overridden.inherited[key] == '12' and overridden.values[key] == '6'
    assert resolve_gcs_settings(base, {}).values[key] == '12'


@pytest.mark.parametrize('bad', [0, -1, True, 'nan', 'inf'])
def test_invalid_saved_project_value_is_not_silently_reported_as_running(bad):
    with pytest.raises(EnvRegistryError):
        resolve_gcs_settings(SimpleNamespace(), {'MDS_GCS_FLEET_RPC_CONCURRENCY': bad})


def test_invalid_legacy_process_value_falls_back_without_changing_the_project():
    warnings = []
    result = resolve_gcs_settings(SimpleNamespace(GCS_FLEET_RPC_CONCURRENCY=0), {}, warn=warnings.append)
    assert result.values['MDS_GCS_FLEET_RPC_CONCURRENCY'] == '48'
    assert len(warnings) == 1


def test_worker_overlay_is_read_only_and_preserves_real_zero_shutdown_grace():
    from dataclasses import FrozenInstanceError

    result = resolve_gcs_settings(SimpleNamespace(), {'MDS_GCS_COMMAND_SUBMISSION_SHUTDOWN_GRACE_SEC': 0})
    assert result.params.GCS_COMMAND_SUBMISSION_SHUTDOWN_GRACE_SEC == 0
    with pytest.raises(FrozenInstanceError):
        result.params.GCS_FLEET_RPC_CONCURRENCY = 99
    with pytest.raises(TypeError):
        result.params._values['GCS_FLEET_RPC_CONCURRENCY'] = 99


@pytest.mark.asyncio
async def test_real_lifespan_constructs_services_from_project_and_removal_restores_installation(monkeypatch):
    """No aircraft or network calls: exercise actual application startup order."""
    from unittest.mock import AsyncMock, Mock
    import app_fastapi as app
    import ulog_copies

    baseline = app._installation_params
    overrides = {'MDS_GCS_FLEET_RPC_CONCURRENCY': 3,
                 'MDS_GCS_TELEMETRY_POLL_INTERVAL_SEC': 0.25,
                 'MDS_GCS_GIT_STATUS_REQUEST_TIMEOUT_SEC': 1.5,
                 'MDS_GCS_COMMAND_SUBMISSION_CONCURRENCY': 4}
    monkeypatch.setattr(app, 'Params', baseline)
    configure_routing = Mock()
    monkeypatch.setattr(app, 'configure_node_routing', configure_routing)
    monkeypatch.setattr(app, 'fleet_rpc_service', app.fleet_rpc_service)
    monkeypatch.setattr(app, 'command_submission_coordinator', app.command_submission_coordinator)
    monkeypatch.setattr(app, 'sequential_return_service', getattr(app, 'sequential_return_service', None), raising=False)
    monkeypatch.setattr(app, 'configuration_publication', app.configuration_publication)
    background = app.BackgroundServices()
    monkeypatch.setattr(app, 'background_services', background)
    monkeypatch.setattr(background, 'start', AsyncMock())
    monkeypatch.setattr(background, 'stop', AsyncMock())
    monkeypatch.setattr(app, 'init_server_logging', lambda: None)
    monkeypatch.setattr(app, 'get_project_service', lambda **_: None)
    monkeypatch.setattr(app, 'active_station_store', lambda: None)
    monkeypatch.setattr(app, 'active_station_source', lambda: 'isolated test')
    monkeypatch.setattr(app, 'current_gcs_overrides', lambda _: overrides)
    monkeypatch.setattr(app, 'load_config', lambda: [])
    tracker = SimpleNamespace(reconcile_after_restart=AsyncMock(return_value={'restored_commands': 0}), close=Mock())
    monkeypatch.setattr(app, 'init_command_tracker', lambda **_: tracker)
    monkeypatch.setattr(app, 'SequentialReturnService', lambda _: SimpleNamespace(close=AsyncMock()))
    monkeypatch.setattr(app, 'background_puller', SimpleNamespace(start=AsyncMock(), stop=AsyncMock()))
    monkeypatch.setattr(app, 'ReceiverPublicationWorker', lambda *_, **__: SimpleNamespace(start=AsyncMock(), close=AsyncMock()))
    monkeypatch.setattr(app, 'StationSoftwareUpdates', lambda *_: SimpleNamespace(
        observe_startup=Mock(), record_verified_defaults=Mock()))
    monkeypatch.setattr(app, '_project_service_provider', SimpleNamespace(close=Mock()))
    monkeypatch.setattr(ulog_copies, 'get_ulog_copies', lambda: SimpleNamespace(maintain=AsyncMock()))

    async with app.lifespan(app.app):
        configure_routing.assert_called_once_with(app.station_endpoint_policies, app.Params.drone_api_port)
        assert app.station_endpoint_policies.registry is app.fleet_candidate_registry
        assert app.fleet_rpc_service._routine_limit == 3
        assert app.command_submission_coordinator._routine_limit == 4
        poller = FleetTelemetryPoller(background.params, lambda: [], lambda *_: None)
        assert poller.interval == 0.25
        assert background.gcs_settings['MDS_GCS_FLEET_RPC_CONCURRENCY'] == '3'
        assert background.git_report_max_age == 2 * background.git_poll_interval + 1.5
        assert not background.settings_restart_required(overrides)
        assert background.settings_restart_required({**overrides, 'MDS_GCS_FLEET_RPC_CONCURRENCY': 4})
        assert baseline.GCS_FLEET_RPC_CONCURRENCY != 3

    overrides.clear()
    async with app.lifespan(app.app):
        assert configure_routing.call_count == 2
        configure_routing.assert_called_with(app.station_endpoint_policies, app.Params.drone_api_port)
        assert app.fleet_rpc_service._routine_limit == baseline.GCS_FLEET_RPC_CONCURRENCY
        assert not background.settings_restart_required({})
        assert background.gcs_settings == background.gcs_inherited_settings
