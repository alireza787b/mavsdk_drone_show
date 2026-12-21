"""Exercise the shared application publisher using transport-observed receipts."""
import time
from types import SimpleNamespace

import pytest

from tests.test_fleet_telemetry_paths import BACKUP, PREFERRED, TARGET, policy


@pytest.mark.asyncio
async def test_application_publisher_keeps_one_source_history_and_fences_old_approval(monkeypatch):
    import app_fastapi as app
    from fleet_telemetry_snapshot import fleet_telemetry_snapshot
    from schemas import DroneTelemetry

    background = app.BackgroundServices()
    background.running = True
    rows = {}
    monkeypatch.setattr(app, 'telemetry_data_all_drones', rows)
    monkeypatch.setattr(app, 'git_status_data_all_drones', {})
    monkeypatch.setattr(app, 'log_system_error', lambda message, _: pytest.fail(message))
    approved = policy()
    current = approved
    source = SimpleNamespace(get=lambda hw_id, primary: current if (hw_id, primary) == ('1', PREFERRED) else None,
                             snapshot=lambda: {'1': current} if current else {})
    monkeypatch.setattr(app, 'station_endpoint_policies', source)
    background.apply_drone_targets([TARGET])

    wall = time.time_ns() // 1_000_000

    def sample(address, stamp, position_stamp, altitude, approval=approved):
        return dict(hw_id='1', pos_id=1, ip=address, update_time=stamp, timestamp=stamp, position_lat=47.1,
                    position_long=8.1, position_alt=altitude, global_position_valid=True,
                    global_position_timestamp_ms=position_stamp,
                    connection=dict(service='telemetry', address=address, revision=approval.revision,
                                    path='preferred' if address == PREFERRED else 'backup', observed_at_ms=wall))

    async def transport(publish):
        nonlocal current
        first = sample(PREFERRED, wall - 100, wall - 150, 100)
        first['_observation_clocks'] = {'global_position_timestamp_ms': 'untrusted'}
        first.update(process_boot_id='p1', node_uuid='n1', runtime_mode='real')
        publish(TARGET, first, None)
        anchor = rows['1']['_observation_clocks']['global_position_timestamp_ms']
        assert anchor.stamp == wall - 150
        assert rows['1']['ip'] == PREFERRED and rows['1']['_observation_endpoint'] == PREFERRED

        backup = sample(BACKUP, wall - 80, wall - 600, 5)
        backup.update(process_boot_id='p1', node_uuid='n1', runtime_mode='real')
        publish(TARGET, backup, None)
        seen = rows['1']
        assert seen['ip'] == PREFERRED and seen['_observation_endpoint'] == BACKUP
        assert seen['update_time'] == backup['update_time'] and seen['timestamp'] == backup['timestamp']
        assert seen['global_position_timestamp_ms'] == first['global_position_timestamp_ms']
        assert seen['altitude_display_m'] == 100
        assert seen['_observation_clocks']['global_position_timestamp_ms'] is anchor

        publish(TARGET, None, 'injected outage')
        unavailable = fleet_telemetry_snapshot(app)['1']
        assert '_observation_clocks' not in unavailable
        assert rows['1']['_observation_clocks']['global_position_timestamp_ms'] is anchor
        assert unavailable['telemetry_available'] is False and unavailable['connection'] == backup['connection']
        assert unavailable['timestamp'] == backup['timestamp'] and unavailable['ip'] == PREFERRED
        # The public wire schema retains the station-stamped receipt.
        assert DroneTelemetry.model_validate(unavailable).connection.path == 'backup'

        current = policy('c', '192.0.2.3')
        assert 'connection' not in fleet_telemetry_snapshot(app)['1']
        publish(TARGET, backup, None)
        assert rows['1']['telemetry_available'] is False

        replacement = sample(current.backup_ip, wall - 50, wall - 700, 22, current)
        publish(TARGET, replacement, None)
        assert rows['1']['connection']['revision'] == current.revision
        assert rows['1']['altitude_display_m'] == 22
        assert rows['1']['global_position_timestamp_ms'] == replacement['global_position_timestamp_ms']

        current = None
        assert 'connection' not in fleet_telemetry_snapshot(app)['1']
        publish(TARGET, None, 'primary unavailable')
        assert 'connection' not in rows['1'] and rows['1']['ip'] == PREFERRED
        legacy = {key: value for key, value in replacement.items() if key != 'connection'}
        publish(TARGET, legacy, None)
        assert rows['1']['ip'] == legacy['ip'] and 'connection' not in rows['1']
        background.running = False

    def observer(params, targets, publish, *, policy_lookup, policy_snapshot):
        assert params is background.params and targets() == {'1': {**TARGET, 'pos_id': 0}}
        assert policy_lookup is source.get and policy_lookup('1', PREFERRED) is approved
        assert policy_snapshot is source.snapshot and policy_snapshot() == {'1': approved}
        return SimpleNamespace(run=lambda: transport(publish))

    monkeypatch.setattr(app, 'FleetTelemetryPoller', observer)
    await background._poll_telemetry()
