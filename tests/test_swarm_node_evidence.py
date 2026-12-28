from types import SimpleNamespace
import pytest
from swarm_node_evidence import swarm_node_evidence
from swarm_node_evidence import reconcile_retained_rejoin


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


def test_rejoin_requirement_is_durable_without_claiming_fresh_telemetry():
    old = command('old', 100, ['2'], phase='review_required')
    evidence = swarm_node_evidence([old], ['2'], 'same', 90000)['2']
    assert evidence['stale'] and evidence['review_required']
    assert not swarm_node_evidence([old], ['2'], 'changed', 90000)['2']['review_required']
    newer = command('new', 200, ['2'], mission=104)
    assert not swarm_node_evidence([old, newer], ['2'], 'same', 90000)['2']['review_required']


def test_native_retained_marker_recovers_missed_final_report_without_replaying_command():
    old = command('old', 100, ['2'], phase='holding')
    old.params['_swarm_runtime']['2']['runtime_id'] = 'producer'
    evidence = swarm_node_evidence([old], ['2'], 'same', 90000)
    native = {'2': {'last_control_command_id': 'old', 'smart_swarm_rejoin': {
        'session_id': 'old', 'runtime_id': 'producer', 'configuration_revision': 'same',
        'detail': 'Automatic recovery window ended'}}}
    reconcile_retained_rejoin(evidence, native, 'same')
    assert evidence['2']['review_required'] and evidence['2']['stale']
    assert evidence['2']['report']['phase'] == 'review_required'
    assert old.params['_swarm_runtime']['2']['phase'] == 'holding'
    # A newer local command or another producer cannot make this marker current.
    for field in ('last_control_command_id', 'runtime_id'):
        evidence = swarm_node_evidence([old], ['2'], 'same', 90000)
        if field == 'runtime_id':
            native['2']['smart_swarm_rejoin'][field] = 'other'
        else:
            native['2'][field] = 'new'
        reconcile_retained_rejoin(evidence, native, 'same')
        assert not evidence['2']['review_required']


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


def test_leader_jog_preserves_producer_but_cannot_resurrect_a_stopped_session():
    leader = command('leader', 1, ['1'])
    leader.params['_swarm_runtime']['1'].update(role='leader', follow='0')
    jog = command('move', 3, ['1'], mission=112)
    hold = command('hold', 2, ['1'], mission=102)
    assert swarm_node_evidence([jog, leader], ['1'], 'same', 1001)['1']['command_id'] == 'leader'
    assert swarm_node_evidence([jog, hold, leader], ['1'], 'same', 1001)['1']['stale']


def test_return_grant_cannot_restart_and_revocation_preserves_passive_handoff():
    from smart_swarm_src.session_runtime import SwarmSessionRuntime
    runtime = SwarmSessionRuntime(None, None)
    runtime.phase = "holding"
    grant = dict(return_id="one", return_rejoin_ms=20000, engage=True)
    runtime.observe_return(grant, 1)
    runtime.observe_return(grant, 3)
    assert runtime.return_rejoin_until == 21
    runtime.observe_return(dict(engage=True), 4)
    runtime.observe_return(grant, 3.5)
    assert runtime.return_observed_until == 0
    assert runtime.return_hold_until == 11
    runtime.observe_return(grant, 6)
    assert runtime.return_rejoin_until == 21
    runtime.observe_return(dict(grant, abort=True), 7)
    assert runtime.return_observed_until == 0


def test_accepted_start_is_pending_until_report_or_deadline_and_never_owns_recovery():
    start = command('launch', 100, ['1'])
    start.params['_swarm_runtime'] = {}
    start.acks = {'1': SimpleNamespace(category='accepted')}
    start.phase = 'pending_execution'
    def read(now=5000, revision='same', commands=None):
        return swarm_node_evidence(commands or [start], ['1'], revision, now)['1']
    assert read()['starting'] and read()['stale']
    assert 'starting' not in read(now=15100)
    assert 'starting' not in read(revision='changed')
    assert 'starting' not in read(commands=[start, command('hold', 200, ['1'], mission=102)])
    start.phase = 'terminal'
    assert 'starting' not in read()
