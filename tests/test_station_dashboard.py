"""Dashboard diagnostics are bounded and never hold up recovery startup."""
import asyncio
import json
import subprocess
from types import SimpleNamespace
from uuid import uuid4

import pytest

import station_dashboard as owner


@pytest.fixture
def running():
    return SimpleNamespace(launch_id=uuid4(), commit='a' * 40, tracked_changes=False)


def test_unmanaged_and_isolated_checkouts_are_reported_without_importing_tools(tmp_path, monkeypatch, running):
    monkeypatch.delenv('MDS_DASHBOARD_ENV_FILE', raising=False)
    assert owner.observe_running_dashboard(tmp_path, running).state == 'unmanaged'
    monkeypatch.setenv('MDS_DASHBOARD_ENV_FILE', str(tmp_path / 'dashboard.env'))
    assert owner.observe_running_dashboard(tmp_path, running).state == 'unconfirmed'


@pytest.mark.parametrize('outcome', ['timeout', 'failed', 'bad_json', 'verified'])
def test_observation_bounds_whole_verifier_and_pins_source(tmp_path, monkeypatch, running, outcome):
    script = tmp_path / 'tools/managed_dashboard.py'
    script.parent.mkdir()
    script.touch()
    monkeypatch.setenv('MDS_DASHBOARD_ENV_FILE', str(tmp_path / 'dashboard.env'))

    def run(command, **kwargs):
        assert command[-1] == running.commit
        assert command[2] == str(script)
        assert kwargs['timeout'] == 20 and kwargs['cwd'] == tmp_path
        if outcome == 'timeout':
            raise subprocess.TimeoutExpired(command, 20)
        if outcome == 'failed':
            raise subprocess.CalledProcessError(1, command)
        return SimpleNamespace(stdout='invalid' if outcome == 'bad_json' else json.dumps({
            'index_sha256': 'b' * 64, 'runtime_config_sha256': 'c' * 64}))

    monkeypatch.setattr(owner.subprocess, 'run', run)
    result = owner.observe_running_dashboard(tmp_path, running)
    assert result.state == ('verified' if outcome == 'verified' else 'unconfirmed')
    assert result.launch_id == running.launch_id


async def test_verifier_is_coalesced_retries_startup_bind_and_can_explicitly_recheck(monkeypatch, running):
    calls = []

    def observe(*_args):
        calls.append(True)
        return owner.GCSRunningDashboard(launch_id=running.launch_id, commit=running.commit,
            state='unconfirmed' if len(calls) == 1 else 'verified', checked_at=1)

    monkeypatch.setattr(owner, 'observe_running_dashboard', observe)
    service = owner.StationDashboardVerification('.', running)
    assert service.request() is True
    assert service.request() is False
    assert service.observation is None
    async with asyncio.timeout(4):
        await service.task
    assert service.observation.state == 'verified' and len(calls) == 2
    assert service.request() is True
    await service.task
    assert len(calls) == 3
    await service.close()
