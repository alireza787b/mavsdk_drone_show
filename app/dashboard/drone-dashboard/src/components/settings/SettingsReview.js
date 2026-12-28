import React, { useState } from 'react';
import { ConfirmDialog } from '../ui';
import { inheritedLabel, settingValue } from '../../utilities/environmentSettings';

const STATION_CREDENTIAL_PATHS = new Set([
  'MDS_AUTH_USERS_FILE',
  'MDS_API_TOKENS_FILE',
  'MDS_AUTH_SESSION_SECRET_FILE',
  'MDS_AUTH_CSRF_SECRET_FILE',
]);

export function RunningSetting({ entry }) {
  const source = entry.effective_source === 'running_companion' ? null : entry.effective_source;
  return entry.effective_value == null || entry.secret ? null : (
    <div><dt>Running</dt><dd>{settingValue(entry.effective_value, entry)}{source && ` (${source})`}</dd></div>
  );
}

export default function SettingsReview({ plan, busy, onConfirm, onClose }) {
  const keepStationPath = ({ name }) => plan.stationProfile && STATION_CREDENTIAL_PATHS.has(name);
  const credentialChanges = plan.changes.filter(keepStationPath);
  const ordinaryChanges = plan.changes.filter(change => !keepStationPath(change));
  const [selected, setSelected] = useState(() => ordinaryChanges.map(({ name }) => name));
  const selectedPaths = credentialChanges.filter(({ name }) => selected.includes(name)).length;
  const updates = Object.fromEntries(plan.changes
    .filter(({ name }) => selected.includes(name))
    .map(({ name, after }) => [name, after]));
  const groundStationPreset = plan.projectScope === 'gcs';

  const renderChange = ({ name, before, before_present, after, entry, restart_pending }) => (
    <section key={name} aria-label={name}>
      <label>
        <input type="checkbox" aria-label={`Include ${name}`} checked={selected.includes(name)} disabled={busy}
          onChange={(event) => {
            const include = event.target.checked;
            setSelected((previous) => include ? [...previous, name] : previous.filter((key) => key !== name));
          }}
        />
        <span><strong>{entry.title}</strong><code>{name}</code></span>
      </label>
      <dl>
        <div><dt>Saved</dt><dd>{before_present ? settingValue(before, entry) : (plan.projectId ? inheritedLabel(entry) : 'Absent from file')}</dd></div>
        <div><dt>Proposed</dt><dd>{plan.projectId && after == null ? inheritedLabel(entry) : settingValue(after, entry)}</dd></div>
        {entry.default != null && <div><dt>Default</dt><dd>{settingValue(entry.default, entry)}</dd></div>}
        <RunningSetting entry={entry} />
        {(groundStationPreset || plan.stagedPreset) && entry.effective_value == null && <div><dt>Running</dt><dd>Unavailable</dd></div>}
      </dl>
      {groundStationPreset ? restart_pending && <small>Requires a ground station restart</small> : plan.nodeKey
        ? ['node', 'node_service'].includes(entry.restart_required) && <small>Requires a node service restart</small>
        : (entry.restart_required === 'gcs' || entry.apply_action === 'restart_gcs') && <small>Requires a ground station restart</small>}
    </section>
  );

  return (
    <ConfirmDialog
      open
      appearance="console"
      title={plan.projectId ? 'Review project preset' : (plan.nodeKey ? `Review settings for ${plan.aircraftLabel}` : 'Review ground station settings')}
      confirmLabel={plan.projectId ? 'Save preset' : 'Save selected changes'}
      busy={busy}
      busyLabel="Saving settings…"
      confirmDisabled={!selected.length && !plan.referenceChanged && !plan.retireKeys?.length}
      onCancel={onClose}
      onConfirm={() => onConfirm(updates)}
      message={(
        <div className="environments-page__review">
          {!!plan.retireKeys?.length && <p>Remove from the current preset · {plan.retireKeys.join(', ')}. The previous revision stays in station history.</p>}
          {plan.referenceChanged && <p>Imported defaults reference · {plan.defaultsReference.software_version} · {String(plan.defaultsReference.source_commit).slice(0, 10)}</p>}
          {plan.projectId && <>
            <strong>{plan.projectName || plan.projectId}</strong>
            <p>{groundStationPreset ? 'Ground station preferences' : 'Aircraft preferences'}</p>
          </>}
          {plan.skipped > 0 && <p>{plan.skipped} unsupported {plan.skipped === 1 ? 'setting' : 'settings'} skipped.</p>}
          {plan.retiredKeys?.length > 0 && <p>{plan.retiredKeys.length} retired {plan.retiredKeys.length === 1 ? 'setting' : 'settings'} skipped.</p>}
          {plan.projectPreferenceKeys?.length > 0 && <div role="status">
            <p>{plan.projectPreferenceKeys.length} {plan.projectPreferenceKeys.length === 1 ? 'preference belongs' : 'preferences belong'} to Project preset.</p>
            <p>Import the same file there under Ground station preferences.</p>
          </div>}
          {ordinaryChanges.map(renderChange)}
          {credentialChanges.length > 0 && (
            <details>
              <summary>Credential paths · {selectedPaths
                ? `${selectedPaths} of ${credentialChanges.length} selected`
                : credentialChanges.length === 1 ? 'Keep current' : `Keep all ${credentialChanges.length}`}</summary>
              {credentialChanges.map(renderChange)}
            </details>
          )}
          <details>
            <summary>Details</summary>
            {plan.retiredKeys?.length > 0 && <p>Retired · {plan.retiredKeys.join(', ')}</p>}
            {plan.projectId && <p>{groundStationPreset
              ? 'Saved with this project. Use Restart GCS from Ground station settings to load the changes.'
              : 'Saved with this project. Apply to a companion from Fleet nodes.'}</p>}
            <code>{plan.projectId || plan.path}</code>
            {plan.warnings?.length > 0 && <p>{plan.warnings.join(' ')}</p>}
          </details>
        </div>
      )}
    />
  );
}
