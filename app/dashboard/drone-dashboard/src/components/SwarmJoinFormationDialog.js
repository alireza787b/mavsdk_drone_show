import React, { useMemo, useState } from 'react';
import FormationNumberInput from './FormationNumberInput';
import SwarmFormationCanvas from './SwarmFormationCanvas';
import { ConfirmDialog } from './ui/OperatorPrimitives';
import { buildSwarmViewModel } from '../utilities/swarmDesignUtils';

/** Independent groups have no measured separation; joining needs explicit spacing. */
export default function SwarmJoinFormationDialog({ request, configData, previewHeadings, onUse, onClose }) {
  const [offsets, setOffsets] = useState({ offset_x: '', offset_y: '', offset_z: '' });
  const valid = Object.values(offsets).every(value => value !== '' && Number.isFinite(Number(value)));
  const row = request.assignments.find(item => String(item.hw_id) === request.hwId);
  const model = useMemo(() => buildSwarmViewModel(request.assignments, configData), [request.assignments, configData]);
  const aircraft = model.dronesById[request.hwId];
  const parent = model.dronesById[String(request.patch.follow)];
  const label = item => item?.callsign || item?.title || `H${item?.hw_id}`;
  const patch = { ...request.patch, ...Object.fromEntries(Object.entries(offsets).map(([key, value]) => [key, Number(value)])) };
  const candidate = request.assignments.map(item => String(item.hw_id) === request.hwId ? { ...item, ...patch } : item);
  const root = parent?.clusterRootId;
  const labels = row.frame === 'body' ? ['Forward', 'Right', 'Above'] : ['North', 'East', 'Above'];
  return <ConfirmDialog open title="Join this formation?" confirmLabel="Use spacing" onCancel={onClose}
    onConfirm={() => valid && onUse(patch)} confirmDisabled={!valid} appearance="console"
    message={<div className="swarm-join-review">
      <p>{label(aircraft)} → {label(parent)}. Enter the intended spacing; these groups have no shared position reference.</p>
      <div className="swarm-join-fields">{Object.keys(offsets).map((key, index) => <label key={key}>
        {labels[index]}<span className="formation-unit-input"><FormationNumberInput aria-label={`${labels[index]}, metres`}
          value={offsets[key]} onChange={event => setOffsets(current => ({ ...current, [key]: event.target.value }))} /><span>m</span></span>
      </label>)}</div>
      {valid && <SwarmFormationCanvas assignments={candidate} configData={configData} clusterId={root}
        selectedId={request.hwId} previewHeadings={previewHeadings} readOnly />}
      <p>Draft only. Dependents move with this aircraft; Apply remains separate.</p>
    </div>} />;
}
