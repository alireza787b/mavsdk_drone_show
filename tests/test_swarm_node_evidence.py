from types import SimpleNamespace
import pytest
from swarm_node_evidence import swarm_node_evidence


def command(cid, created, targets, phase='active', mission=2):
    return SimpleNamespace(command_id=cid,created_at=created,target_drones=targets,mission_type=mission,
        params={'smart_swarm':{'revision':'same'},'_swarm_runtime':{
            hw:{'phase':phase,'received_at_ms':1000,'revision':'same'} for hw in targets}})


def test_a_healthy_leaders_old_command_cannot_mask_the_followers_new_retry():
    old=command('old',100,['1','2'],phase='failed')
    old.params['_swarm_runtime']['1']['phase']='active'
    retry=command('retry',200,['2'])
    result=swarm_node_evidence([retry,old],['1','2'],'same',1001)
    assert result['1']['command_id']=='old' and result['1']['report']['phase']=='active'
    assert result['2']['command_id']=='retry' and result['2']['report']['phase']=='active'


def test_new_recovery_or_stale_data_does_not_keep_claiming_old_following():
    old=command('old',100,['1','2'])
    recovery=command('hold',200,['2'],mission=102)
    result=swarm_node_evidence([old,recovery],['1','2'],'same',1001)
    assert result['2']['stale'] and result['2']['report'] is None and result['2']['has_session']
    assert swarm_node_evidence([old],['1'],'same',30000)['1']['stale']
    assert swarm_node_evidence([old],['1'],'changed',1001)['1']['stale']


@pytest.mark.parametrize("current, reported, applied, now, stale", [
    ("same", "same", None, 1001, False),         # Startup compatibility
    ("changed", "changed", None, 1001, True),  # Receipt alone cannot prove live Apply
    ("changed", "changed", "changed", 1001, False),
    ("changed", "same", "changed", 1001, True),
    ("same", "changed", "changed", 1001, True), # Station reverted before the node
    ("changed", "changed", "changed", 16001, True),
    ("changed", "changed", "changed", 999, True),
])
def test_runtime_evidence_matches_the_current_effective_formation(current, reported, applied, now, stale):
    session = command("session", 100, ["2"], phase="tracking")
    report = session.params["_swarm_runtime"]["2"]
    report.update(revision=reported, applied_revision=applied)
    evidence = swarm_node_evidence([session], ["2"], current, now)["2"]
    assert evidence["command_id"] == "session"
    assert evidence["report"] == report
    assert evidence["stale"] is stale
