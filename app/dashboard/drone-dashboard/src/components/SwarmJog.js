import React, { useEffect, useRef, useState } from 'react';
import { useCommandActivity } from '../contexts/CommandActivityContext';
import { submitCommandWithLifecycleFeedback } from '../utilities/commandLifecycleFeedback';
import { freshSwarmPosition, swarmDisplacement, memberFlightState, memberLabel, holdNodeStatus } from '../utilities/swarmOperationModel';
import { createCommandIdempotencyKey } from '../services/droneApiService';
import PrecisionMoveDialog from './PrecisionMoveDialog';
import { ConfirmDialog } from './ui/OperatorPrimitives';

const HOLD = 102;
const MOVE = 112;

// Keep a follower handoff across picker dismissal, target edits and navigation.
function useJogReleases(context) {
  const key = 'mds.jog.hold:' + context;
  const [records, setRecords] = useState(() => {
    try { return JSON.parse(sessionStorage.getItem(key)) || {}; }
    catch { return {}; }
  });
  const update = (id, value) => {
    setRecords(previous => {
      if (value?.commandId && previous[id]?.key !== value.key) return previous;
      const next = { ...previous };
      if (value) next[id] = value;
      else delete next[id];
      return next;
    });
  };
  useEffect(() => {
    try {
      if (Object.keys(records).length) sessionStorage.setItem(key, JSON.stringify(records));
      else sessionStorage.removeItem(key);
    } catch { /* Continue tracking in memory. */ }
  }, [records, key]);
  return { records, update };
}

export default function SwarmJog({ context, open, ...props }) {
  const releases = useJogReleases(context);
  return open ? <JogPicker key={JSON.stringify(props.targets)} releases={releases} {...props} /> : null;
}

function JogPicker({ members, targets, initialId, nodes, releases, sampleAgeMs, telemetryDelayed, onClose, onHoldAll }) {
  const { commandMonitors = [], commandHistory = [], commandLifecycleCallbacks } = useCommandActivity();
  const candidates = members.filter(m => targets.includes(m.hw_id));
  const [id, choose] = useState(() => initialId || candidates.find(m => String(m.follow) === '0')?.hw_id || targets[0]);
  const [selected, setSelected] = useState(false);
  const release = releases.records[id];
  const [moving, setMoving] = useState(false);
  const [error, setError] = useState('');
  const pending = useRef(null);
  const aircraft = candidates.find(m => m.hw_id === id);
  const [origin, setOrigin] = useState(null);
  const position = freshSwarmPosition(aircraft, sampleAgeMs);
  const delta = origin?.id === id && position ? swarmDisplacement(origin, position) : null;
  const airborne = !telemetryDelayed && memberFlightState(aircraft) === 'Airborne';
  const follower = aircraft && String(aircraft.follow) !== '0';
  const following = follower && (aircraft.smart_swarm_active === true ||
    (aircraft.smart_swarm_active == null && nodes?.[id]?.has_session));
  const monitor = release && (commandMonitors.find(m => m.commandId === release.commandId)
    || commandHistory.find(m => m.commandId === release.commandId));
  const held = airborne && release?.commandId && aircraft?.last_control_command_id === release.commandId
    && holdNodeStatus(aircraft, monitor?.executionDetails?.[id]).label === 'Held';
  // The first move replaces the confirmed Hold as the aircraft's command owner.
  useEffect(() => {
    if (held && !following) releases.update(id, null);
  }, [held, following, releases, id]);
  const releasing = Boolean(release);
  const label = aircraft && memberLabel(aircraft);

  async function send(data, options = {}) {
    const hold = data.mission_type === HOLD;
    if (!aircraft || (pending.current && (!hold || pending.current.hold))) return false;
    if (!hold && (!airborne || following || releasing || data.mission_type !== MOVE)) return false;
    const key = createCommandIdempotencyKey();
    if (options.release) releases.update(id, { key, requestedAt: Date.now() });
    const intent = { hold };
    setOrigin(!hold && position ? { id, ...position } : null);
    pending.current = intent;
    setMoving(true);
    setError('');
    try {
      const result = await submitCommandWithLifecycleFeedback({
        ...data, idempotency_key: key, target_drone_ids: [id],
        uiMeta: { ...data.uiMeta, targetLabel: label },
      }, commandLifecycleCallbacks);
      if (pending.current !== intent) return false;
      if (!result?.accepted_for_tracking || !result.command_id) throw new Error('Unconfirmed receipt');
      if (options.release) {
        releases.update(id, { key, commandId: result.command_id, requestedAt: Date.now() });
        setSelected(true);
      }
      else if (options.closeOnSuccess !== false) onClose();
      return true;
    } catch (failure) {
      if (pending.current === intent) {
        setError(failure.response?.data?.detail?.message || `D${id} · ${hold ? 'Hold' : 'Move'} unconfirmed. Check Activity.`);
      }
      return false;
    } finally {
      if (pending.current === intent) {
        pending.current = null;
        setMoving(false);
      }
    }
  }

  if (selected && airborne && !following && !releasing) {
    return <PrecisionMoveDialog isOpen initialMode="live_jog" targetCount={1} targetHwId={id}
      targetLabel={label} targetDescriptor={follower ? 'Independent' : 'Leader'} scopeLocked
      liveMonitor={commandMonitors.find(m => m.missionType === MOVE && m.targetDrones?.length === 1
        && m.targetDrones[0] === id && !m.isTerminal)} submitting={moving}
      displacementM={delta ? Math.hypot(delta.x, delta.y) : null}
      feedback={error} onHoldAll={onHoldAll} onClose={onClose} onEditTargetScope={onClose}
      onSubmit={send} onSubmitHold={send} />;
  }
  const waiting = releasing && !monitor?.isTerminal && !monitor?.trackingIssue && Date.now() - release.requestedAt < 15000;
  const stop = following && !release;
  const retry = releasing && !waiting && !moving;
  return <ConfirmDialog appearance="console" open title="Jog aircraft" onCancel={onClose}
    headerAction={<button className="operator-button" type="button" onClick={onHoldAll}>Hold all</button>}
    onConfirm={() => {
      if (stop || retry) {
        void send({ mission_type: HOLD, trigger_time: 0 }, { release: true });
      } else if (airborne && !releasing) setSelected(true);
    }}
    confirmLabel={stop ? `Stop following · Hold D${id}` : retry ? `Hold D${id} again` : releasing ? 'Waiting for Hold' : 'Open Jog'}
    confirmDisabled={!airborne || waiting || moving}
    message={<div className="swarm-confirm-summary">
      <select aria-label="Jog aircraft" value={id} disabled={selected || moving}
        onChange={event => { choose(event.target.value); setError(''); }}>
        {candidates.map(m => <option key={m.hw_id} value={m.hw_id}>{memberLabel(m)} · {String(m.follow) === '0' ? 'Leader' : 'Follower'}</option>)}
      </select>
      {!airborne ? <p role="status">Waiting for D{id} in flight</p>
        : releasing ? <p role="status">{waiting ? `Checking D${id} Hold` : `D${id} Hold unconfirmed. Check Activity.`}</p>
          : stop && <p>Only D{id} will stop following. Choose Rejoin when finished.</p>}
      {error && <p role="alert">{error}</p>}
    </div>} />;
}
