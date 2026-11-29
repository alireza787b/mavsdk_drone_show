import React from 'react';
import { legacyGcsAddressEntries } from '../../utilities/missionConfigFields';

export default function LegacyGcsAddress({ aircraft }) {
  const entries = legacyGcsAddressEntries(aircraft).filter(([, value]) => (
    typeof value === 'string' ? value.trim() : value != null
  ));
  if (!entries.length) return null;

  return (
    <details className="mission-config-legacy-gcs">
      <summary>Legacy GCS address</summary>
      {entries.map(([key, value]) => (
        <div key={key}>
          {entries.length > 1 && <><code>{key}</code>{' · '}</>}
          <code>{typeof value === 'string' ? value : JSON.stringify(value)}</code>
        </div>
      ))}
      <p>Saved for compatibility. Configure the companion’s GCS address during bootstrap or in <code>/etc/mds/local.env</code>.</p>
    </details>
  );
}
