import React, { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { toast } from 'react-toastify';
import { MdCloudUpload, MdDescription, MdRoute } from 'react-icons/md';
import useGcsResourcePolling from '../hooks/useGcsResourcePolling';
import { useTheme } from '../contexts/ThemeContext';
import CustomShowOperate from '../components/CustomShowOperate';
import { extractApiErrorMessage } from '../services/apiError';
import { buildGcsUrl, GCS_ROUTE_KEYS, importCustomShowResponse, postGcsResource } from '../services/gcsApiService';
import FullSizePlot from '../components/FullSizePlot';
import ShowMetrics from '../components/ShowMetrics';
import { OperatorNotice, PageShell } from '../components/ui';
import '../styles/DroneShowWorkspace.css';
import '../styles/CustomShowWorkspace.css';

const COLUMNS = ['t', 'px', 'py', 'pz', 'vx', 'vy', 'vz', 'ax', 'ay', 'az', 'yaw', 'mode'];
export default function CustomShowWorkspace({ runtimeMode = 'unknown' }) {
  const [params, setParams] = useSearchParams();
  const tab = params.get('tab') === 'setup' ? 'setup' : 'operate';
  const setTab = next => setParams(previous => { const result = new URLSearchParams(previous); result.set('tab', next); return result; });
  const [selectedFile, setSelectedFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const [warnings, setWarnings] = useState([]);
  const [imageFailed, setImageFailed] = useState(false);
  const input = useRef(null);
  const { theme } = useTheme();
  const infoState = useGcsResourcePolling(GCS_ROUTE_KEYS.customShowInfo, 15000, refreshKey);
  const info = infoState.data;
  const loaded = Boolean(info?.exists);
  const needsPreview = loaded && (!info.preview_exists || (theme === 'dark' && info.preview_themes?.dark === false));
  useEffect(() => setImageFailed(false), [info?.sha256, refreshKey, theme]);
  const chooseFile = event => {
    const file = event.target.files?.[0];
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.csv')) { setSelectedFile(null); toast.error('Choose a CSV file.'); return; }
    setSelectedFile(file);
  };
  const upload = async () => {
    if (!selectedFile || busy) return;
    const form = new FormData(); form.append('file', selectedFile);
    setBusy(true); setWarnings([]);
    try {
      const { data } = await importCustomShowResponse(form);
      if (!data?.success) throw new Error(data?.detail || data?.message || 'CSV import failed');
      setWarnings(data.warnings || []); setSelectedFile(null);
      if (input.current) input.current.value = '';
      setRefreshKey(previous => previous + 1);
      toast.success('Path saved to station.');
    } catch (error) { toast.error(await extractApiErrorMessage(error, 'CSV import failed.')); }
    finally { setBusy(false); }
  };
  const refreshPreview = async () => {
    if (busy) return;
    setBusy(true);
    try { await postGcsResource(GCS_ROUTE_KEYS.customShowImage, {}); setRefreshKey(previous => previous + 1); }
    catch (error) { toast.error(await extractApiErrorMessage(error, 'Preview refresh failed.')); }
    finally { setBusy(false); }
  };
  const previewUrl = `${buildGcsUrl(GCS_ROUTE_KEYS.customShowImage)}?theme=${theme}&revision=${encodeURIComponent(info?.sha256 || refreshKey)}&refresh=${refreshKey}`;
  const preview = <figure className="show-design__preview">

    {loaded && info.preview_exists && !needsPreview && !imageFailed
      ? <FullSizePlot src={previewUrl} label="custom path preview">
        <img className="drone-show-workspace__preview" alt="Custom CSV path and height profile"
          src={previewUrl} onError={() => setImageFailed(true)} />
      </FullSizePlot>
      : <div className="custom-show-page__empty-preview"><MdRoute aria-hidden="true" />
        <span>{loaded ? 'Preview unavailable' : 'Load a CSV to preview the path'}</span>
        {loaded && <button type="button" className="operator-button" disabled={busy} onClick={refreshPreview}>Refresh preview</button>}
      </div>}
  </figure>;
  return <PageShell className="drone-show-workspace custom-show-page operator-console" title="Custom Show">
    <div className="drone-show-workspace__tabs" role="tablist" aria-label="Custom CSV workspace">
      {['operate', 'setup'].map(key => <button type="button" role="tab" key={key} id={`custom-tab-${key}`} aria-controls={`custom-panel-${key}`}
        aria-selected={tab === key} className={tab === key ? 'is-active' : ''} onClick={() => setTab(key)}>{key === 'operate' ? 'Operate' : 'Design / Setup'}</button>)}
    </div>
    {infoState.error && infoState.error.response?.status !== 404 && <OperatorNotice tone="warning" title="CSV information unavailable">Refresh the connection before launch.</OperatorNotice>}
    <div id="custom-panel-operate" role="tabpanel" aria-labelledby="custom-tab-operate" hidden={tab !== 'operate'}>
      <CustomShowOperate infoState={infoState} runtimeMode={runtimeMode} onSetup={() => setTab('setup')} />
      {tab === 'operate' && loaded && <details className="drone-show-workspace__evidence-panel"><summary>Path preview</summary>{preview}</details>}
    </div>
    <section id="custom-panel-setup" role="tabpanel" aria-labelledby="custom-tab-setup" hidden={tab !== 'setup'}>
      {tab === 'setup' && <div className="show-design custom-show-design">
        <header className="show-design__header"><div>
          <span className="drone-show-workspace__eyebrow">Station CSV · local frame</span>
          <h2>{loaded ? info.filename : 'Import a custom path'}</h2>
        </div></header>
        {loaded && <ShowMetrics custom={info} />}
        <div className="show-design__import">
          <input ref={input} type="file" accept=".csv,text/csv" hidden aria-label="CSV file" onChange={chooseFile} disabled={busy} />
          <div className="show-design__actions"><button type="button"
            className={selectedFile || loaded ? 'operator-button' : 'operator-button operator-button--primary'}
            onClick={() => input.current?.click()} disabled={busy}><MdDescription aria-hidden="true" />Choose CSV</button>
            {selectedFile && <><span className="show-design__filename">{selectedFile.name}</span>
              <button type="button" className="operator-button operator-button--primary" onClick={upload} disabled={busy}>
                <MdCloudUpload aria-hidden="true" />{busy ? 'Processing…' : 'Validate & load'}</button></>}
          </div>
          {warnings.length > 0 && <OperatorNotice tone="warning" title="Import notes">{warnings.map(warning => <p key={warning}>{warning}</p>)}</OperatorNotice>}
        </div>
        {loaded && preview}
        <details className="show-design__disclosure"><summary>CSV format</summary>
          <p>One local path from each selected aircraft’s launch point.</p>
          <code>{(info?.required_columns || COLUMNS).join(', ')}</code>
          {loaded && <p>{info.row_count} samples</p>}
        </details>
        <nav className="show-design__links" aria-label="Related show tools"><Link to="/drone-show?tab=setup">Skybrush show</Link></nav>
      </div>}
    </section>
  </PageShell>;
}
