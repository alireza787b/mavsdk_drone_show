import React from 'react';
import { FaUndo } from 'react-icons/fa';
import FormationNumberInput from './FormationNumberInput';
import { captureLink } from '../utilities/swarmCaptureDraft';
import { formationViewLabels } from '../utilities/swarmFormationGeometry';

export default function SwarmCaptureOffsets({ rows, selectedId, onSelect, labels, history, onEdit, partial, onPartial }) {
  const selected = rows.find(row => String(row.hw_id) === selectedId);
  const axes = formationViewLabels(selected?.frame);
  const edits = history.assignments;
  const edited = selected && edits.some(edit => captureLink(edit) === captureLink(selected));
  const reset = () => {
    onPartial(null);
    history.replace(edits.filter(edit => captureLink(edit) !== captureLink(selected)), history.metadata);
  };
  return <div className="swarm-capture-offsets">
    {selected && <>
      <label>Follower
        <select value={selectedId} disabled={Boolean(partial)} onChange={event => onSelect(event.target.value)}>
          {rows.map(row => <option key={row.hw_id} value={row.hw_id}>
            {labels[row.hw_id] || `D${row.hw_id}`} → {labels[row.follow] || `D${row.follow}`}
          </option>)}
        </select>
      </label>
      <div className="swarm-capture-offsets__fields">
        {[['offset_x', axes.axis1], ['offset_y', axes.axis2], ['offset_z', 'Above']].map(([key, name]) =>
          <label key={key}>{name} (m)
            <FormationNumberInput aria-label={`${name}, metres`} value={partial === key ? '' : selected[key]}
              aria-invalid={partial === key} disabled={Boolean(partial && partial !== key)}
              onEditBegin={history.begin} onEditEnd={history.end}
              onChange={event => {
                const value = event.target.valueAsNumber;
                onPartial(Number.isFinite(value) ? null : key);
                if (Number.isFinite(value)) onEdit(selected, { [key]: value });
              }} />
          </label>)}
      </div>
      {partial && <small role="alert">Complete the offset or choose Reset.</small>}
    </>}
    <div className="swarm-capture-offsets__actions">
      {selected && <button type="button" className="operator-button" disabled={!edited && !partial} onClick={reset}>Reset</button>}
      <button type="button" className="operator-button" disabled={!edits.length && !partial}
        onClick={() => { onPartial(null); history.replace([], history.metadata); }}>Reset all</button>
      <button type="button" className="operator-button" disabled={!history.canUndo && !partial}
        onClick={() => { if (!partial) history.undo(); onPartial(null); }}><FaUndo aria-hidden="true" /> Undo</button>
    </div>
  </div>;
}
