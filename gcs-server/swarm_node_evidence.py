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
    non_jog = {}
    for command in commands:
        for hw in wanted.intersection(command.target_drones):
            if command.mission_type == 2:
                known.add(hw)
            if command.mission_type != 112:
                prior = non_jog.get(hw)
                if prior is None or (command.created_at, command.command_id) > (prior.created_at, prior.command_id):
                    non_jog[hw] = command
            previous = latest.get(hw)
            if previous is None or (command.created_at, command.command_id) > (previous.created_at, previous.command_id):
                latest[hw] = command
    result = {}
    for hw in wanted:
        command = latest.get(hw)
        # Leader jog changes the motion owner while its existing producer
        # continues to report. A recovery in between still fences the session.
        if command and command.mission_type == 112:
            prior = non_jog.get(hw)
            if prior and prior.mission_type == 2:
                node = prior.params.get('_swarm_runtime', {}).get(hw) or {}
                if node.get("role") == "leader" and str(node.get("follow")) == "0":
                    command = prior
        snapshot = command.params.get('smart_swarm', {}) if command else {}
        report = (command.params.get('_swarm_runtime', {}).get(hw) if command and command.mission_type == 2 else None)
        # A new recovery/failed intent cannot be proof the previous controller
        # stopped. Unknown ownership is explicit until native evidence returns.
        # Live Apply leaves the start snapshot immutable; a received revision alone proves no installation.
        effective = (report or {}).get('applied_revision') or snapshot.get('revision')
        stale = (not report or report.get('revision') != revision or effective != revision
                 or not 0 <= now_ms - report.get('received_at_ms', 0) <= 15000)
        retry = False
        starting = False
        if command and command.mission_type == 2 and effective == revision:
            from src.control_release_protocol import ControlReleaseResult
            execution = getattr(command, "executions", {}).get(hw) or getattr(command, "late_executions", {}).get(hw)
            ack = getattr(command, "acks", {}).get(hw)
            starting = (not report and not execution and getattr(ack, "category", None) == "accepted"
                        and getattr(command, "phase", None) != "terminal"
                        and 0 <= now_ms - command.created_at < 15000)
            retry = not report and getattr(ack, "category", None) == "rejected"
            if execution and getattr(execution, "control_release", None) and not execution.success:
                try:
                    release = ControlReleaseResult.model_validate(execution.control_release)
                    retry = (release.released and release.hw_id == hw and release.command_id == command.command_id
                             and (report or {}).get("phase") != "takeover")
                except ValueError:
                    retry = False
        result[hw] = {'command_id': command.command_id if command else None,
                      'has_session': hw in known, 'report': report, 'stale': stale,
                      'review_required': bool(report and report.get('phase') == 'review_required'
                                              and report.get('revision') == revision and effective == revision)}
        if starting:
            result[hw]['starting'] = True
        if retry:
            result[hw]['retry_available'] = True
    return result
