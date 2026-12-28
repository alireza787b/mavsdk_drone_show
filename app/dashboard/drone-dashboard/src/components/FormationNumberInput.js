import React, { useState } from 'react';
import { formatFormationDistance } from '../utilities/swarmDesignPresentation';

export default function FormationNumberInput({ value, onChange, onEditBegin, onEditEnd, ...props }) {
  const [state, setState] = useState('idle');
  return <input {...props} type="number" step="any" value={state === 'editing' ? value : formatFormationDistance(value)}
    title={String(value ?? '')} onFocus={() => setState('focused')}
    onChange={event => {
      if (state === 'focused') {
        onEditBegin?.();
        setState('editing');
      }
      onChange?.(event);
    }}
    onBlur={() => { setState('idle'); onEditEnd?.(); }} />;
}
