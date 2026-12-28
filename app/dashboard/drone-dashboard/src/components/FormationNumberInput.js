import React, { useState } from 'react';
import { formatFormationDistance } from '../utilities/swarmDesignPresentation';

export default function FormationNumberInput({ value, onChange, onEditBegin, onEditEnd, ...props }) {
  const [focused, setFocused] = useState(false);
  return <input {...props} type="number" step="any" value={focused ? value : formatFormationDistance(value)}
    title={String(value ?? '')} onFocus={() => setFocused(true)}
    onChange={event => {
      if (focused) onEditBegin?.();
      onChange?.(event);
    }}
    onBlur={() => { setFocused(false); onEditEnd?.(); }} />;
}
