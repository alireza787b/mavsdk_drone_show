import React, { useEffect, useMemo, useRef, useState } from 'react';
import { ConfirmDialog, OperatorNotice } from './ui/OperatorPrimitives';
import InfoHint from './InfoHint';
import { FaCheck, FaCrosshairs, FaGlobe, FaLayerGroup, FaSlidersH, FaExclamationTriangle } from 'react-icons/fa';
import { previewSwarmCaptureResponse } from '../services/gcsApiService';
import { buildAircraftLabels, formationReferenceLabel } from '../utilities/swarmDesignPresentation';
import { deriveSwarmCaptureDraft, swarmCaptureError } from '../utilities/swarmCaptureDraft';
import SwarmCapturePreview from './SwarmCapturePreview';
import { HeightChoiceSymbol } from './SwarmAircraftSymbol';
import '../styles/SwarmCapture.css';

/** A read-only sample preview; only Use capture edits the browser draft. */
function CaptureCluster({ request, configData, onUse, onClose, scopeControl }) {
  const [settings, setSettings] = useState({ leaderId: request.clusterId, frame: request.frame, heightMode: null });
  const heightExplicit = useRef(false);
  const settingsRef = useRef(settings);
  settingsRef.current = settings;
  const retryTimer = useRef(null);
  const retryDelay = useRef(500);
  const sequence = useRef(0);
  const controller = useRef(null);
  const [snapshot, setSnapshot] = useState(null);
  const [verified, setVerified] = useState(false);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState('');
  const labels = useMemo(() => buildAircraftLabels(configData), [configData]);
  const candidate = useMemo(() => {
    if (!snapshot) return null;
    try { return deriveSwarmCaptureDraft(request.assignments, snapshot, { ...settings, heightMode: settings.heightMode || 'keep' }); }
    catch (failure) { return { error: failure.message }; }
  }, [request.assignments, snapshot, settings]);

  const refresh = async () => {
    clearTimeout(retryTimer.current);
    const attempt = ++sequence.current;
    let delay = 3000;
    controller.current?.abort();
    controller.current = new AbortController();
    setBusy(true);
    try {
      const current = settingsRef.current;
      const { data } = await previewSwarmCaptureResponse({ revision: request.revision,
        assignments: request.assignments, cluster_id: request.clusterId,
        frame: current.frame, height_mode: 'keep', leader_hw_id: current.leaderId,
        ...(request.targetHwIds !== undefined ? { target_hw_ids: request.targetHwIds } : {}) },
        { signal: controller.current.signal });
      if (sequence.current !== attempt) return;
      if (data?.revision !== request.revision || data?.saved !== false || data?.commands_sent !== false
        || !data?.capture_id || !Number.isFinite(data?.captured_at_ms)) {
        throw new Error('Capture response could not be verified. Refresh before using it.');
      }
      const observedIds = Object.keys(data.observations || {});
      if (observedIds.length !== request.hwIds.length || request.hwIds.some((id) => !observedIds.includes(id))) {
        throw new Error('Selected aircraft and their references were not captured. Refresh before using it.');
      }
      if (request.targetHwIds !== undefined) {
        const sameIds = (actual, expected) => Array.isArray(actual) && actual.length === expected.length
          && new Set(actual.map(String)).size === expected.length && expected.every(id => actual.map(String).includes(id));
        if (!sameIds(data.captured_hw_ids, request.targetHwIds)
          || !sameIds(data.reference_hw_ids, request.hwIds.filter(id => !request.targetHwIds.includes(id)))
          || !sameIds(data.unchanged_hw_ids, request.unchangedHwIds)) {
          throw new Error('Capture scope changed. Refresh before using it.');
        }
      }
      retryDelay.current = 500;
      setError('');
      setSnapshot(data);
      if (!heightExplicit.current) setSettings(value => ({ ...value,
        heightMode: ['level', 'current'].includes(data.recommended_height_mode) ? data.recommended_height_mode : null }));
      setVerified(true);
    } catch (failure) {
      if (sequence.current !== attempt) return;
      const status = failure?.response?.status;
      const detail = failure?.response?.data?.detail;
      const retry = (!status && (failure.request || failure.code || failure.message === 'Network Error'))
        || [408, 429, 502, 503, 504].includes(status)
        || (status === 409 && /^capture_(position|heading|activity|samples|telemetry|timestamp|gps|fix)_/.test(detail?.code));
      if (retry) {
        delay = retryDelay.current;
        retryDelay.current = Math.min(3000, delay * 2);
        setError(detail?.hw_id ? `Reconnecting · D${detail.hw_id}` : 'Reconnecting…');
      } else {
        delay = null;
        setVerified(false);
        setError(swarmCaptureError(failure));
      }
    } finally {
      if (sequence.current === attempt) {
        setBusy(false);
        if (delay) retryTimer.current = setTimeout(refresh, delay);
      }
    }
  };
  useEffect(() => {
    refresh();
    return () => { sequence.current += 1; clearTimeout(retryTimer.current); controller.current?.abort(); };
    // This component is mounted for one immutable draft/revision request.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const change = (field, value) => {
    if (field === 'heightMode') heightExplicit.current = true;
    setSettings((current) => ({ ...current, [field]: value }));
  };
  const ids = request.targetHwIds || request.hwIds;
  const unchanged = request.unchangedHwIds || [];
  const close = () => { sequence.current += 1; clearTimeout(retryTimer.current); controller.current?.abort(); onClose(); };
  const ready = verified && settings.heightMode && candidate && !candidate.error;
  const capturedTime = snapshot ? new Date(snapshot.captured_at_ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : '';
  return <ConfirmDialog open appearance="console" size="wide" title="Capture current spacing"
    confirmLabel="Use capture" cancelLabel="Cancel" busy={false} allowDismissWhileBusy
    confirmDisabled={!ready} onCancel={close}
    onConfirm={() => ready && onUse(candidate, snapshot, settings)}
    message={<div className="swarm-capture">
      {scopeControl}
      <div className="swarm-capture__status" role="status">
        <strong><FaLayerGroup aria-hidden="true" /> {ids.length} aircraft</strong>
        {unchanged.length > 0 && <InfoHint className="swarm-capture__unchanged" hoverable
          icon={<FaExclamationTriangle aria-hidden="true" />}
          label={unchanged.map(id => labels[id] || `Aircraft ${id}`).join(', ') + ' unchanged'}
          content={unchanged.map(id => labels[id] || `Aircraft ${id}`).join(', ') + ' unchanged'} />}
        <span>{verified ? `Captured ${capturedTime}` : busy ? 'Collecting samples…' : error ? 'Check signal' : snapshot?.flight_state === 'grounded' ? 'Grounded'
          : snapshot?.flight_state === 'airborne' ? 'Airborne' : 'Review height'}</span>
        <InfoHint label="Capture status help" content={snapshot ? `Captured ${capturedTime}. Use capture updates the draft. Apply publishes it.` : 'Collecting two advancing native position samples. No flight commands. Delayed readings retry automatically.'} />
        <button type="button" className="operator-button operator-button--ghost" disabled={busy} onClick={refresh}><FaCrosshairs aria-hidden="true" /> Refresh</button>
      </div>
      <div className="swarm-capture__body">
      <SwarmCapturePreview request={request} snapshot={snapshot} candidate={candidate?.error ? null : candidate}
        settings={settings} labels={labels} configData={configData} />
      </div>
      {verified && Object.entries(snapshot.observations).map(([id, row]) => row.quality?.length > 0 &&
        <small key={id}>D{id} · {row.quality.join(' · ')}</small>)}
      <fieldset className="capture-height-choices"><legend>Height <InfoHint content="Same height sets relative heights to zero. Current uses measured differences in altitude. Keep plan retains saved heights. Defaults come from the captured aircraft state, never cached live markers." label="Capture height help" /></legend>
        {[['level', 'Same height'], ['current', 'Current'], ['keep', 'Keep plan']].map(([value, label]) => <label key={value}>
          <input type="radio" name="capture-height" aria-label={label} value={value}
            disabled={value === 'current' && snapshot?.current_heights_available !== true}
            checked={settings.heightMode === value} onChange={() => change('heightMode', value)} />
          <HeightChoiceSymbol mode={value} /><span>{label}</span><FaCheck className="capture-height-choices__check" aria-hidden="true" />
        </label>)}
        {snapshot?.current_heights_available !== true && <InfoHint label="Current heights availability"
          content={snapshot?.current_heights_reason || 'Current needs comparable height readings.'} />}
      </fieldset>
      {verified && !settings.heightMode && <span className="swarm-capture__choice-needed" role="status">Choose height before continuing.</span>}
      <details className="swarm-capture__adjust"><summary><FaSlidersH aria-hidden="true" /> Adjust formation
        <span>{labels[settings.leaderId] || `H${settings.leaderId}`} · {formationReferenceLabel(settings.frame)}</span></summary>
      <fieldset className="swarm-capture__settings">
        <label htmlFor="capture-leader">Leader <InfoHint label="Capture leader help" content="Changing leader reverses its path to the previous leader. Other relay branches stay linked. Review the resulting roles below." /></label>
        <select id="capture-leader" value={settings.leaderId} onChange={(event) => change('leaderId', event.target.value)}>
          {request.hwIds.map((id) => <option key={id} value={id}>{labels[id] || `H${id}`}</option>)}
        </select>
        <fieldset><legend>Reference <InfoHint content="Geographic (NED) keeps North/East spacing. Leader-relative (Body) rotates spacing with the followed aircraft’s heading. This preview uses captured headings; turning before Start can change target positions." label="Capture reference help" /></legend>
          <label><input type="radio" name="capture-frame" value="ned" checked={settings.frame === 'ned'} onChange={() => change('frame', 'ned')} /> <FaGlobe aria-hidden="true" /> Geographic</label>
          <label><input type="radio" name="capture-frame" value="body" checked={settings.frame === 'body'} onChange={() => change('frame', 'body')} /> <FaCrosshairs aria-hidden="true" /> Leader-relative</label>
        </fieldset>
      </fieldset>
      </details>
      {(error || candidate?.error) && <OperatorNotice tone="warning" title={verified ? "Last capture" : "Capture"}><span>{error || candidate.error}</span></OperatorNotice>}
    </div>} />;
}

/** One-cluster use has no scope selection; multi-cluster capture never merges roots. */
export default function SwarmCaptureDialog({ request, configData, onUse, onClose, onRetry }) {
  const scopes = request.clusters || [];
  const labels = useMemo(() => buildAircraftLabels(configData), [configData]);
  const [scopeId, setScopeId] = useState(request.clusterId || (scopes.length === 1 ? scopes[0].clusterId : ''));
  const selectedScopeId = scopeId || request.clusterId || (scopes.length === 1 ? scopes[0].clusterId : '');
  const scope = scopes.find(item => item.clusterId === selectedScopeId);
  const control = scopes.length > 1 ? <label className="swarm-capture__scope">Formation
    <select aria-label="Capture formation" value={selectedScopeId} onChange={event => setScopeId(event.target.value)}>
      <option value="" disabled>Select formation</option>
      {scopes.map(item => <option key={item.clusterId} value={item.clusterId}>
        {labels[item.clusterId] || `H${item.clusterId}`} · {item.hwIds.length} aircraft</option>)}
    </select>
  </label> : null;
  if (request.pending || request.error) return <ConfirmDialog open appearance="console" size="wide" title="Capture current spacing"
    confirmLabel={onRetry ? 'Retry' : 'Use capture'} confirmDisabled={!onRetry}
    busy={request.pending} allowDismissWhileBusy onCancel={onClose} onConfirm={onRetry || (() => {})}
    message={<div className="swarm-capture__status" role="status">{request.pending ? 'Checking selection…' : request.error}</div>} />;
  if (!scope || scope.targetHwIds?.length === 0) return <ConfirmDialog open appearance="console" title="Capture current spacing"
    confirmLabel="Use capture" confirmDisabled onCancel={onClose} onConfirm={() => {}}
    message={<>{control}<p>{scope ? 'Choose aircraft in To before Capture.' : 'No formation with followers is available.'}</p></>} />;
  return <CaptureCluster key={scope.clusterId} request={{ ...request, ...scope }} configData={configData}
    scopeControl={control} onUse={onUse} onClose={onClose} />;
}
