import React, { useRef, useState } from 'react';
import { FaDotCircle } from 'react-icons/fa';
import { aircraftName } from '../utilities/aircraftName';
import { freshSwarmPosition } from '../utilities/swarmOperationModel';
import { currentHeading } from '../utilities/swarmSpacing';
import { useBriefLossGraceByKey } from '../hooks/useBriefLossGrace';
import LiveMetricScene from './LiveMetricScene';
import ViewFullscreen from './ViewFullscreen';

const signed = value => Number.isFinite(value) ? (value > 0 ? '+' : '') + value.toFixed(2) : '—';

function SpacingReadout({ spacing, inspected, members }) {
  const compared = [...spacing.values()].filter(entry => Number.isFinite(entry.distanceM));
  const followers = members.filter(m => spacing.has(String(m.hw_id)));
  const selected = followers.find(m => String(m.hw_id) === inspected);
  const label = id => aircraftName(members.find(m => String(m.hw_id) === String(id)) || { hw_id: id }, members);
  const describe = row => {
    const gap = spacing.get(String(row.hw_id));
    return <span key={row.hw_id}>
      <strong>{label(row.hw_id)} · Follows {label(row.follow)}</strong>
      {gap.reason ? ' · ' + gap.reason : <>
        {' · '}{gap.distanceM.toFixed(2)} m horizontal
        {' · '}N {signed(gap.northM)} · E {signed(gap.eastM)} · Up {signed(gap.upM)} m
        {' · '}{(gap.ageMs / 1000).toFixed(1)} s ago
      </>}
    </span>;
  };
  return <div className="live-formation__legend">
    <details><summary>○ Expected follower positions · {compared.length}/{spacing.size}</summary>
      <p>Measured minus planned · oldest input age</p>
      {followers.filter(row => row !== selected).map(describe)}
    </details>
    {selected && describe(selected)}
  </div>;
}

export default function LiveFormation({ members, targets, inspected, onInspect, observedAt, sampleAt, statuses,
  branch, spacing, onToggleSpacing, scope }) {
  const root = useRef(null);
  const [following, setFollowing] = useState(true);
  const leader = members.find(m => String(m.follow) === '0');
  const elapsed = Number.isFinite(observedAt) && Number.isFinite(sampleAt) ? Math.max(0, observedAt - sampleAt) : NaN;
  const entries = members.map(m => {
    const point = freshSwarmPosition(m, elapsed);
    return { key: String(m.hw_id), value: point && { ...point, alt: m.position_alt,
      stamp: sampleAt - m.global_position_age_ms }, missing: !point };
  });
  const visible = useBriefLossGraceByKey(entries, scope);
  const rows = members.map(member => {
    const id = String(member.hw_id), row = visible.get(id);
    const yaw = row.retained ? null : currentHeading(member, observedAt);
    const delayed = row.retained && `Last seen ${Math.max(0, Math.floor((observedAt - row.value.stamp) / 1000))} s ago`;
    const name = aircraftName(member, members);
    const target = targets.includes(id);
    const parent = String(member.follow);
    return { ...row.value, id, name, target, yaw, follow: parent, delayed, branch: branch?.has(id),
      tone: statuses[id]?.tone, tracking: !delayed && !visible.get(parent)?.retained && statuses[id]?.tracking,
      accessible: `Inspect ${name}, ${target ? 'recipient' : 'excluded'}, ${delayed || (yaw != null ? Math.round(yaw) + ' degrees' : 'heading unknown')}` };
  });
  return <figure className="live-formation" aria-label="Live positions" ref={root}>
    <figcaption>
      <span>Live · {entries.filter(e => !e.missing).length}/{members.length}</span>
      <select aria-label="Camera reference" value={following ? 'follow' : 'fixed'} onChange={event => setFollowing(event.target.value === 'follow')}>
        <option value="follow">Follow leader</option><option value="fixed">Ground fixed</option>
      </select>
      {onToggleSpacing && <button type="button" className="operator-button operator-button--ghost" aria-pressed={Boolean(spacing)}
        title="Compare measured positions with saved offsets" onClick={onToggleSpacing}>
        <FaDotCircle aria-hidden="true" /> {spacing ? 'Hide spacing' : 'Show spacing'}
      </button>}
    </figcaption>
    <LiveMetricScene rows={rows} initialView="top" selected={inspected} onSelect={onInspect} formation
      tracking={following && leader ? String(leader.hw_id) : null} onTrack={id => setFollowing(Boolean(id))}
      controls={<ViewFullscreen container={root} />} spacing={spacing} />
    {spacing && <SpacingReadout spacing={spacing} inspected={inspected} members={members} />}
  </figure>;
}
