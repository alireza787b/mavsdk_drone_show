import React, { useState } from 'react';
import { FaPen, FaTimes } from 'react-icons/fa';
import { ActionIconButton } from '../ui';

export function ProfileValues({ profile, onEdit, onRemove, editingRow }) {
  const [open, setOpen] = useState(false);
  const expected = open && profile.entries.some(entry => entry.expected_current_value != null);
  return <details className="px4-details" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Parameter values · {profile.entries.length}</summary>
    {open && <div className="px4-table-scroll px4-saved-values"><table className="px4-review-table">
      <thead><tr><th>Parameter</th><th>Type</th><th>Value</th>{expected && <th>Expected value</th>}{onEdit && <th><span className="px4-visually-hidden">Actions</span></th>}</tr></thead>
      <tbody>{profile.entries.map((entry, index) => <tr key={index}><th scope="row"><code>{entry.name}</code><small>Component {entry.component_id ?? 1}</small></th>
        <td>{entry.value_type}</td><td>{String(entry.value)}</td>{expected && <td>{entry.expected_current_value ?? '—'}</td>}
        {onEdit && <td><div className="px4-row-actions">
          <ActionIconButton icon={<FaPen />} label={`Edit ${entry.name} component ${entry.component_id ?? 1}`} disabled={editingRow} onClick={() => onEdit(index)} />
          <ActionIconButton icon={<FaTimes />} label={`Remove ${entry.name} component ${entry.component_id ?? 1}`} disabled={editingRow} onClick={() => onRemove(index)} />
        </div></td>}</tr>)}</tbody>
    </table></div>}
  </details>;
}

export function ProfileDetails({ profile }) {
  return <div className="px4-library-details">
    {profile.description && <p>{profile.description}</p>}
    {profile.compatibility && <p><strong>Compatibility</strong> {profile.compatibility}</p>}
    <p className="px4-muted">{[profile.profile_id, profile.recommended_scope + ' guidance', ...profile.tags].join(' · ')}</p>
    <ProfileValues profile={profile} />
  </div>;
}
