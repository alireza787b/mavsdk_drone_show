"""An unselected aircraft disappearing cannot cancel selected Return."""

import pytest
import swarm_return_service as module
from swarm_return_service import SwarmReturnService


@pytest.mark.asyncio
async def test_missing_reviewed_bystander_keeps_reserved_position_without_readiness_gate(monkeypatch, tmp_path):
    from tests.test_swarm_return_service import make_service
    service, *_ = make_service(tmp_path, monkeypatch)
    deps = service.deps
    plan = await module.build_plan(deps, ['1', '2', '3'])
    plan['outside'] = {'4': (200, 200)}
    # No row or new native sample is required from the unselected aircraft.
    rows, live = await service._read({'aircraft_states': {}}, plan)
    assert live['4'] == (200, 200)
    assert set(plan['target_drone_ids']) == {'1', '2', '3'}


@pytest.mark.asyncio
async def test_new_visible_bystander_is_accounted_for_without_target_expansion(monkeypatch, tmp_path):
    from tests.test_swarm_return_service import make_service
    service, *_ = make_service(tmp_path, monkeypatch)
    deps = service.deps
    plan = await module.build_plan(deps, ['1', '2', '3'])
    monkeypatch.setattr(module, 'other_aircraft', lambda *args: {'4': (200, 200)})
    _, live = await service._read({'aircraft_states': {}}, plan)
    assert live['4'] == (200, 200)
    assert plan['target_drone_ids'] == ['1', '2', '3']
