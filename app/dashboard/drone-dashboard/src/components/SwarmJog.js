import React, { useEffect, useState } from 'react';
import { useCommandActivity } from '../contexts/CommandActivityContext';
import useJogCommand from '../hooks/useJogCommand';
import { freshSwarmPosition, swarmDisplacement, memberFlightState, memberLabel, holdNodeStatus } from '../utilities/swarmOperationModel';
import { createCommandIdempotencyKey } from '../services/droneApiService';
import PrecisionMoveDialog from './PrecisionMoveDialog';
import { ConfirmDialog } from './ui/OperatorPrimitives';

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
  return open ? <JogPicker key={JSON.stringify([props.targets, props.initialId])}
    context={context} releases={releases} {...props} /> : null;
}

function JogPicker({ members, targets, initialId, ...props }) {
  const candidates = members.filter(m => targets.includes(m.hw_id));
  const [id, choose] = useState(() => initialId || candidates.find(m => String(m.follow) === '0')?.hw_id || targets[0]);
  return <AircraftJog key={id} id={id} choose={choose} members={members} candidates={candidates} {...props} />;
}

function AircraftJog({ context, runtimeMode, members, candidates, id, choose, nodes, releases, sampleAgeMs, telemetryDelayed, onClose, onHoldAll }) {
  const { commandMonitors = [], commandHistory = [] } = useCommandActivity();
  const [selected, setSelected] = useState(false);
  const release = releases.records[id];
  const aircraft = candidates.find(m => m.hw_id === id);
  const { move, hold } = useJogCommand({
    moveStore: `swarm-move:${context}:${id}`, holdStore: `swarm-hold:${context}:${id}`,
    id, runtimeMode, owner: aircraft?.last_control_command_id,
  });
  const [origin, setOrigin] = useState(null);
  const position = freshSwarmPosition(aircraft, sampleAgeMs);
  const delta = origin && position ? swarmDisplacement(origin, position) : null;
  const airborne = !telemetryDelayed && memberFlightState(aircraft) === 'Airborne';
  const follower = aircraft && String(aircraft.follow) !== '0';
  const following = follower && (nodes?.[id]?.starting || aircraft.smart_swarm_active === true ||
    (aircraft.smart_swarm_active == null && nodes?.[id]?.has_session));
  const monitor = release?.commandId && (commandMonitors.find(m => m.commandId === release.commandId)
    || commandHistory.find(m => m.commandId === release.commandId));
  const held = airborne && release?.commandId && aircraft?.last_control_command_id === release.commandId
    && holdNodeStatus(aircraft, monitor?.executionDetails?.[id]).label === 'Held';
  useEffect(() => {
    if (held && !following) releases.update(id, null);
    else if (release && !release.commandId && hold.request?.commandId
      && hold.request.command.idempotency_key === release.key) {
      releases.update(id, { ...release, commandId: hold.request.commandId });
    }
  }, [held, following, releases, release, hold.request, id]);
  const label = memberLabel(aircraft || { hw_id: id }, members);

  if (selected && airborne && !following && !release) {
    return <PrecisionMoveDialog isOpen initialMode="live_jog" targetCount={1} targetHwId={id}
      targetLabel={label} targetDescriptor={follower ? 'Independent' : 'Leader'} scopeLocked
      jog={{ move, hold }} displacementM={delta ? Math.hypot(delta.x, delta.y) : null}
      onHoldAll={onHoldAll} onClose={onClose} onEditTargetScope={onClose}
      onSubmit={data => {
        if (move.pending || hold.pending) return false;
        setOrigin(position);
        return move.submit(data);
      }} onSubmitHold={hold.submit} />;
  }
  const waiting = hold.busy || (release && !monitor?.isTerminal && !monitor?.trackingIssue
    && Date.now() - release.requestedAt < 15000 && !hold.error);
  const stop = following && !release;
  const retry = release && !waiting;
  const check = release && hold.uncertain && (!waiting || !hold.request.commandId);
  return <ConfirmDialog appearance="console" open title="Jog aircraft" onCancel={onClose}
    headerAction={<button className="operator-button" type="button" onClick={onHoldAll}>Hold all</button>}
    onConfirm={async () => {
      if (check) return hold.check();
      if (stop || retry) {
        const key = createCommandIdempotencyKey();
        releases.update(id, { key, requestedAt: Date.now() });
        if (await hold.submit({ mission_type: 102, idempotency_key: key })) setSelected(true);
      } else if (airborne && !release) setSelected(true);
    }}
    confirmLabel={check ? 'Check receipt' : stop ? `Stop following · Hold ${label}` : retry ? `Hold ${label} again` : release ? 'Waiting for Hold' : 'Open Jog'}
    confirmDisabled={!check && (!airborne || waiting || (retry && hold.pending))}
    message={<div className="swarm-confirm-summary">
      <select aria-label="Jog aircraft" value={id} disabled={selected || hold.busy} onChange={event => choose(event.target.value)}>
        {candidates.map(m => <option key={m.hw_id} value={m.hw_id}>{memberLabel(m, members)} · {String(m.follow) === '0' ? 'Leader' : 'Follower'}</option>)}
      </select>
      {!airborne ? <p role="status">Waiting for {label} in flight</p>
        : release ? <p role="status">{waiting && !check ? `Checking ${label} Hold` : `${label} Hold unconfirmed. Check Activity.`}</p>
          : stop && <p>Only {label} will stop following. Choose Rejoin when finished.</p>}
      {hold.error && <p role="alert">{hold.error}</p>}
    </div>} />;
}
