import { useEffect, useState } from 'react';
import { useCommandActivity } from '../contexts/CommandActivityContext';
import { DRONE_ACTION_TYPES } from '../constants/droneConstants';
import useCommandDispatch from './useCommandDispatch';

function moveLabel(move) {
  if (!move) return 'Move';
  const translation = move.translation_m || {};
  const labels = [['forward', 'Forward', 'Back'], ['right', 'Right', 'Left'],
    ['north', 'North', 'South'], ['east', 'East', 'West'], ['up', 'Up', 'Down']]
    .map(([key, positive, negative]) => translation[key]
      ? `${translation[key] > 0 ? positive : negative} ${Math.abs(translation[key])} m` : '').filter(Boolean);
  if (move.yaw?.mode === 'absolute_heading') labels.push(`Heading ${move.yaw.degrees}°`);
  if (move.yaw?.mode === 'relative_delta') labels.push(`Yaw ${move.yaw.degrees < 0 ? 'left' : 'right'} ${Math.abs(move.yaw.degrees)}°`);
  return labels.join(' · ') || 'Move';
}

// One journal per aircraft and action lets Hold interrupt a move even during POST.
function useAction(action, namespace, id, runtimeMode, operatorId) {
  const dispatch = useCommandDispatch(namespace, runtimeMode, operatorId, { awaitExecution: true });
  const { commandMonitors = [], commandHistory = [] } = useCommandActivity();
  const request = dispatch.pending[action];
  const [last, setLast] = useState(null);
  const type = action === 'move' ? DRONE_ACTION_TYPES.PRECISION_MOVE : DRONE_ACTION_TYPES.HOLD;
  const rows = [...commandMonitors, ...commandHistory];
  const tracked = request?.commandId && rows.find(row => row.commandId === request.commandId);
  const active = rows.find(row => !row.isTerminal && row.missionType === type && row.targetDrones?.includes(id));
  const previous = last?.monitor && rows.find(row => row.commandId === last.monitor.commandId);
  const monitor = request ? tracked : active || previous || last?.monitor;
  const command = request?.command || (!active && last?.command);
  const pending = Boolean(request || active || dispatch.busy);
  const summary = action === 'hold' ? 'Hold' : moveLabel(command?.precision_move);
  // A tracker timeout closes the journal entry before the aircraft may report.
  const timeout = tracked?.outcome === 'timeout' && !tracked.lateEvidence?.executions && !tracked.acks?.rejected;
  const uncertain = request && !dispatch.busy && (!tracked || tracked.trackingIssue || timeout);
  useEffect(() => {
    if (!tracked?.isTerminal || timeout) return;
    setLast({ ...request, monitor: tracked });
    dispatch.settle(action, request.command.idempotency_key);
  }, [action, dispatch, request, tracked, timeout]);

  return {
    ...dispatch, request, monitor, pending, summary, uncertain, last,
    submit: (data, interrupts) => {
      if (pending || data.mission_type !== type || !id || !dispatch.enabled) return false;
      setLast({ command: data });
      return dispatch.submit(action, { ...data, target_drone_ids: [id], trigger_time: 0 }, interrupts);
    },
    check: () => dispatch.recover(action),
  };
}

function completed(monitor) {
  return monitor?.isTerminal && (monitor.outcome === 'completed' || monitor.lateEvidence?.result === 'succeeded');
}

export default function useJogCommand({ moveStore, holdStore, id, runtimeMode, operatorId, owner: observedOwner }) {
  const owner = observedOwner || '';
  const move = useAction('move', moveStore, id, runtimeMode, operatorId);
  const hold = useAction('hold', holdStore, id, runtimeMode, operatorId);
  const moveKey = move.request?.command.idempotency_key;
  const interrupted = Boolean(moveKey && hold.last?.interrupts === moveKey && completed(hold.monitor)
    && hold.monitor.commandId === owner && move.request.command.expected_move_owner != null
    && move.request.command.expected_move_owner !== owner);
  useEffect(() => {
    // A verified, newer Hold permanently fences this unresolved move at the companion.
    if (interrupted && !move.busy) move.settle('move', moveKey);
  }, [interrupted, move, moveKey]);

  // A completed move may report sooner than the telemetry carrying its ID.
  const [completion, setCompletion] = useState(null);
  useEffect(() => {
    if (!completed(move.monitor)) return;
    const predecessor = move.request?.command.expected_move_owner ?? move.last?.command.expected_move_owner;
    setCompletion(previous => {
      if (previous?.id === move.monitor.commandId) return previous;
      const expected = previous?.observed === owner ? previous.id : owner;
      return predecessor === expected ? { id: move.monitor.commandId, observed: owner } : previous;
    });
  }, [move.monitor, move.request, move.last, owner]);
  const expected = completion && completion.observed === owner ? completion.id : owner;
  return {
    move: { ...move, submit: data => hold.pending ? false : move.submit({ ...data, expected_move_owner: expected || '' }) },
    hold: { ...hold, submit: data => hold.submit(data, moveKey) },
  };
}
