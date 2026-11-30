import React, { useState } from 'react';
import { MdRoute } from 'react-icons/md';
import { useTheme } from '../contexts/ThemeContext';
import { buildCustomShowPreviewUrl, GCS_ROUTE_KEYS, postGcsResource } from '../services/gcsApiService';
import { extractApiErrorMessage } from '../services/apiError';
import FullSizePlot from './FullSizePlot';

export default function CustomShowPreview({ info, refreshKey, onRefresh }) {
  const { theme } = useTheme();
  const [failedUrl, setFailedUrl] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const src = buildCustomShowPreviewUrl(info, theme, refreshKey);
  const available = info.preview_exists && info.preview_themes?.[theme] !== false && failedUrl !== src;

  async function refresh() {
    setBusy(true);
    setError('');
    try {
      if (info.source !== 'project') await postGcsResource(GCS_ROUTE_KEYS.customShowImage, {});
      setFailedUrl('');
      onRefresh();
    } catch (exc) {
      setError(await extractApiErrorMessage(exc, 'Could not refresh the preview.'));
    } finally {
      setBusy(false);
    }
  }
  return <figure className="show-design__preview">
    {available ? <FullSizePlot src={src} label="custom path preview">
      <img className="drone-show-workspace__preview" alt="Custom CSV path and height profile"
        src={src} onError={() => setFailedUrl(src)} />
    </FullSizePlot> : <div className="custom-show-page__empty-preview">
      <MdRoute aria-hidden="true" /><span role="status">{error || 'Preview unavailable'}</span>
      <button type="button" className="operator-button" disabled={busy} onClick={refresh}>
        {busy ? 'Loading…' : 'Refresh preview'}
      </button>
    </div>}
  </figure>;
}
