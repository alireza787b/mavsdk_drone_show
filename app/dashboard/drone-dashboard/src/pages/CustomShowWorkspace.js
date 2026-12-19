import React, { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import useGcsResourcePolling from '../hooks/useGcsResourcePolling';
import { GCS_ROUTE_KEYS } from '../services/gcsApiService';
// Load operation styles before installation styles, as in DroneShowWorkspace.
import CustomShowOperate from '../components/CustomShowOperate';
import CustomShowDesign from '../components/CustomShowDesign';
import CustomShowPreview from '../components/CustomShowPreview';
import { OperatorNotice, PageShell } from '../components/ui';
import '../styles/DroneShowWorkspace.css';
import '../styles/CustomShowWorkspace.css';

export default function CustomShowWorkspace({ runtimeMode = 'unknown' }) {
  const [params, setParams] = useSearchParams();
  const tab = params.get('tab') === 'setup' ? 'setup' : 'operate';
  const setTab = next => setParams(previous => {
    const result = new URLSearchParams(previous);
    result.set('tab', next);
    return result;
  });
  const [refreshKey, setRefreshKey] = useState(0);
  const refresh = () => setRefreshKey(value => value + 1);
  const station = useGcsResourcePolling(GCS_ROUTE_KEYS.customShowInfo, 15000, refreshKey);

  return <PageShell className="drone-show-workspace custom-show-page operator-console" title="Custom Show">
    <div className="drone-show-workspace__tabs" role="tablist" aria-label="Custom CSV workspace">
      {['operate', 'setup'].map(key => <button type="button" role="tab" key={key} id={`custom-tab-${key}`} aria-controls={`custom-panel-${key}`}
        aria-selected={tab === key} className={tab === key ? 'is-active' : ''} onClick={() => setTab(key)}>{key === 'operate' ? 'Operate' : 'Design / Setup'}</button>)}
    </div>
    <div id="custom-panel-operate" role="tabpanel" aria-labelledby="custom-tab-operate" hidden={tab !== 'operate'}>
      {station.error && station.error.response?.status !== 404 && <OperatorNotice tone="warning" title="CSV information unavailable">Refresh the connection before launch.</OperatorNotice>}
      <CustomShowOperate infoState={station} runtimeMode={runtimeMode} onSetup={() => setTab('setup')} />
      {tab === 'operate' && station.data?.exists && <details className="drone-show-workspace__evidence-panel">
        <summary>Path preview</summary><CustomShowPreview info={station.data} refreshKey={refreshKey} onRefresh={refresh} />
      </details>}
    </div>
    <section id="custom-panel-setup" role="tabpanel" aria-labelledby="custom-tab-setup" hidden={tab !== 'setup'}>
      {tab === 'setup' && <CustomShowDesign station={station.data} refreshKey={refreshKey} onRefresh={refresh} />}
    </section>
  </PageShell>;
}
