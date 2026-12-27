import React, { useMemo, useState } from 'react';
import SwarmCaptureScene from './SwarmCaptureScene';
import useSwarmCaptureLiveView from '../hooks/useSwarmCaptureLiveView';
import { formatFormationDistance } from '../utilities/swarmDesignPresentation';
import { resolveFormationPositions } from '../utilities/swarmFormationGeometry';

const EMPTY_HEADINGS = {};
const EMPTY_ENTRIES = [];

const HEIGHT_REFERENCES = {
  current: 'captured PX4 estimate',
  keep: 'planned reference',
  level: 'same height',
};

/** One shared drawing model; captured targets never move with live telemetry. */
export default function SwarmCapturePreview({ request, snapshot, candidate, settings, labels }) {
  const [selectedId, setSelectedId] = useState(settings.leaderId);
  const live = useSwarmCaptureLiveView(request.hwIds, snapshot?.reference, request.clusterId);
  const base = snapshot?.observations?.[settings.leaderId];
  const overlays = live.positions.map(point => ({ ...point, north: point.north - (base?.north_m || 0),
    east: point.east - (base?.east_m || 0), up: point.up - (base?.current_up_m || 0) }));
  const headings = candidate?.headings || EMPTY_HEADINGS;
  const entries = useMemo(() => candidate?.assignments?.filter(entry => request.hwIds.includes(String(entry.hw_id)))
    || EMPTY_ENTRIES, [candidate, request.hwIds]);
  const selected = entries.find(entry => String(entry.hw_id) === selectedId);
  const root = entries.find(entry => String(entry.follow) === '0');
  const positions = useMemo(() => resolveFormationPositions(entries, headings), [entries, headings]);
  const heightReference = candidate ? HEIGHT_REFERENCES[settings.heightMode] : undefined;
  return <section className="swarm-capture-preview" aria-label="Capture visual preview">
    <div className="swarm-capture-preview__legend">
      <span><i className="is-captured" aria-hidden="true" /> Capture</span>
      <span><i className={live.freshCount === request.hwIds.length ? 'is-live' : 'is-delayed'} aria-hidden="true" />
        {live.loading ? 'Connecting…' : live.freshCount === request.hwIds.length ? 'Live' : 'Delayed'} · {live.freshCount}/{request.hwIds.length}</span>
    </div>
    {!snapshot && <div className="swarm-capture-progress" aria-label="Live position reports">
      {request.hwIds.map(id => {
        const ready = live.positions.some(point => String(point.hw_id ?? point.id) === id && !point.stale);
        return <span key={id} data-ready={ready}>{ready ? '●' : '○'} D{id}</span>;
      })}
    </div>}
    <SwarmCaptureScene entries={entries} headings={headings} positions={positions} overlays={overlays}
      labels={labels} selectedId={selectedId} onSelect={setSelectedId}
      frame={candidate ? settings.frame : 'ned'} heading={candidate?.headings?.[settings.leaderId] || 0}
      heightReference={heightReference}
      captureId={`${snapshot?.capture_id || ''}:${root?.hw_id || ''}:${settings.frame}:${settings.heightMode || ''}`} />
    {selected && <div className="swarm-capture-preview__selection" aria-live="polite">
      <strong>{labels[selectedId] || `H${selectedId}`}</strong>
      <span>{String(selected.follow) === '0' ? 'Leader' : `→ ${labels[String(selected.follow)] || `H${selected.follow}`}`}</span>
      {String(selected.follow) !== '0' && <span>
        {settings.frame === 'body' ? 'Forward' : 'North'} {formatFormationDistance(selected.offset_x)} ·
        {' '}{settings.frame === 'body' ? 'Right' : 'East'} {formatFormationDistance(selected.offset_y)} ·
        {' '}Above {formatFormationDistance(selected.offset_z)} m
      </span>}
      <span>Height from leader {formatFormationDistance(positions[selectedId].up)} m</span>
    </div>}
  </section>;
}
