import React from 'react';
import useFetch from '../hooks/useFetch';
import { GCS_ROUTE_KEYS } from '../services/gcsApiService';
import { classifyGitSync } from '../utilities/fleetOpsViewModel';

export default function AircraftSoftwareStatus({ hwId, online }) {
  const git = useFetch(GCS_ROUTE_KEYS.gitStatus);
  const reported = git.data?.git_status?.[hwId];
  const status = classifyGitSync(git.error ? null : reported, git.data?.gcs_status);
  return <section aria-label="Aircraft software">
    <h3>Software</h3>
    <p className="data-settings-status" data-tone={online ? status.tone : 'muted'}>{status.label}{!online && ' · Last observed'}</p>
    <details><summary>Software details</summary><p>{status.detail}</p></details>
  </section>;
}
