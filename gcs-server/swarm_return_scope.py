"""Return scope checks for tracked Smart Swarm producers, never extra targets."""
from src.smart_swarm_contract import required_reference_ids
from src.control_release_protocol import ControlReleaseResult
from telemetry_observation_order import observation_age_ms


def observed_control_commands(commands, rows, params):
    """Project retained history onto fresh native ownership; never change receipts.

    Keep the latest swarm reference when its leader is doing a tracked jog.
    Pending commands and aircraft without fresh native ownership remain in scope.
    """
    by_id = {command['command_id']: command for command in commands}
    fences = {}
    for hw, row in rows.items():
        current = by_id.get(row.get('last_control_command_id'))
        if (not current or hw not in current['target_drones']
                or row.get('telemetry_available') is False
                or row.get('global_position_valid') is not True
                or any(not 0 <= observation_age_ms(row, field)
                       <= params.SMART_SWARM_HARD_STALE_TIMEOUT_SEC * 1000
                       for field in ('heartbeat_timestamp_ms', 'global_position_timestamp_ms'))):
            continue
        current_time = current.get('created_at', 0)
        fences[hw] = max((command.get('created_at', 0) for command in commands
            if command['mission_type'] == 2 and hw in command['target_drones']
            and command.get('created_at', 0) <= current_time), default=0)
    result = []
    for command in commands:
        targets = [hw for hw in command['target_drones']
            if not (command.get('phase') == 'terminal'
                    and command.get('created_at', 0) < fences.get(hw, 0))]
        if targets:
            result.append({**command, 'target_drones': targets})
    return result


def unresolved_swarm_targets(command):
    """Only a matching native release proves this producer no longer controls."""
    if command.get('mission_type') != 2:
        return []
    result = []
    for hw in command.get('target_drones', []):
        released = False
        for executions in (command.get('executions', {}),
                           command.get('late_reports', {}).get('executions', {})):
            evidence = executions.get('details', {}).get(hw, {})
            try:
                release = ControlReleaseResult.model_validate(evidence.get('control_release'))
                released |= (release.hw_id == hw and release.command_id == command.get('command_id')
                             and release.released)
            except (ValueError, TypeError):
                pass
        ack = command.get('acks', {}).get('details', {}).get(hw, {})
        never_started = ack.get('category') == 'rejected' and not command.get('params', {}).get('_swarm_runtime', {}).get(hw)
        if not released and not never_started:
            result.append(hw)
    return result


def omitted_followers(commands, targets):
    """Find pending/active followers whose saved source chain is being returned.

    The caller supplies nonterminal tracked work. Missing terminal evidence is
    not proof a pending/started producer stopped. A native per-target execution
    result with confirmed control release can remove that producer from this
    particular still-running multi-aircraft command.
    """
    returning = set(targets)
    conflicts = set()
    for command in commands:
        if command.get('mission_type') != 2:
            continue
        assignments = command.get('params', {}).get('smart_swarm', {}).get('assignments')
        candidates = set(unresolved_swarm_targets(command)) - returning
        if not candidates:
            continue
        if not assignments:
            # Old active work without its topology cannot authorize a partial return.
            conflicts.update(candidates)
            continue
        for hw_id in candidates:
            result = command.get('executions', {}).get('details', {}).get(hw_id, {})
            try:
                release = ControlReleaseResult.model_validate(result.get('control_release'))
                released = release.hw_id == hw_id and release.command_id == command.get('command_id') and release.released
            except (ValueError, TypeError):
                released = False
            if released:
                continue
            if returning.intersection(required_reference_ids(assignments, [hw_id])):
                conflicts.add(hw_id)
    return sorted(conflicts, key=int)
