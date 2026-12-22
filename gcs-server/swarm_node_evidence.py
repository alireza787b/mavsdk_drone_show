"""Per-aircraft operation ownership; a busy old leader cannot hide a retry."""
def reconcile_retained_rejoin(evidence, telemetry, revision):
    """Use identity-verified native telemetry to recover an undelivered final status.

    This changes presentation only, never command custody, receipt or authority.
    """
    for hw, node in evidence.items():
        native = telemetry.get(hw) or {}
        retained = native.get('smart_swarm_rejoin') or {}
        report = node.get('report') or {}
        if not isinstance(retained, dict):
            continue
        if (native.get('last_control_command_id') == node.get('command_id')
                and retained.get('session_id') == node.get('command_id')
                and retained.get('runtime_id') and retained.get('runtime_id') == report.get('runtime_id')
                and retained.get('configuration_revision') == revision):
            node['review_required'] = True
            node['report'] = {**report, 'phase': 'review_required',
                              'detail': retained.get('detail', 'Rejoin required')}


def swarm_node_evidence(commands, hw_ids, revision, now_ms):
    wanted, latest, known = set(hw_ids), {}, set()
    for command in commands:
        for hw in wanted.intersection(command.target_drones):
            if command.mission_type == 2:
                known.add(hw)
            previous = latest.get(hw)
            if previous is None or (command.created_at, command.command_id) > (previous.created_at, previous.command_id):
                latest[hw] = command
    result = {}
    for hw in wanted:
        command = latest.get(hw)
        snapshot = command.params.get('smart_swarm', {}) if command else {}
        report = (command.params.get('_swarm_runtime', {}).get(hw) if command and command.mission_type == 2 else None)
        # A new recovery/failed intent cannot be proof the previous controller
        # stopped. Unknown ownership is explicit until native evidence returns.
        # Live Apply leaves the start snapshot immutable; a received revision alone proves no installation.
        effective = (report or {}).get('applied_revision') or snapshot.get('revision')
        stale = (not report or report.get('revision') != revision or effective != revision
                 or not 0 <= now_ms - report.get('received_at_ms', 0) <= 15000)
        result[hw] = {'command_id': command.command_id if command else None,
                      'has_session': hw in known, 'report': report, 'stale': stale,
                      'review_required': bool(report and report.get('phase') == 'review_required'
                                              and report.get('revision') == revision and effective == revision)}
    return result
