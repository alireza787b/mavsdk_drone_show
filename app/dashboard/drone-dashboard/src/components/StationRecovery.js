import { ActionButton } from './ui/ActionButton';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { FaCheck, FaCloudUploadAlt, FaDatabase, FaDownload, FaKey, FaRedo, FaUndo } from 'react-icons/fa';
import { ConfirmDialog, OperatorNotice } from './ui';
import usePollingResource from '../hooks/usePollingResource';
import { browserUuid } from '../utilities/browserUuid';
import { createStationBackup, discardStationRestore, readRecovery, readRecoveryKey, restoreStationBackup,
  stationBackupUrl, uploadStationBackup, verifyStationBackup } from '../services/stationRecoveryApi';
import '../styles/StationRecovery.css';

const activePhases = new Set(['preparing', 'queued', 'running', 'uploading', 'verifying', 'restoring']);
const labels = { preparing: 'Preparing', queued: 'Queued', running: 'Working', uploading: 'Uploading backup', uploaded: 'Choose recovery key',
  verifying: 'Verifying backup', verified: 'Ready to restore', restoring: 'Restoring station',
  ready: 'Backup ready', restored: 'Station restored', discarded: 'Restore cancelled', failed: 'Could not finish' };

function sameUpload(selected, receipt) {
  return selected?.kind === 'restore' && receipt?.kind === 'restore' &&
    selected.id === receipt.id && selected.phase === receipt.phase && selected.sha256 === receipt.sha256;
}

function saveKey(blob, id) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = `mds-recovery-${id}.agekey`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function StationRecovery() {
  const [requestId, setRequestId] = useState(null);
  const [epoch, setEpoch] = useState(0);
  const [submitted, setSubmitted] = useState(null);
  const [busy, setBusy] = useState(null);
  const [notice, setNotice] = useState(null);
  const [confirmation, setConfirmation] = useState(null);
  const [plainKey, setPlainKey] = useState(null);
  const [checksum, setChecksum] = useState(null);
  const [uploadBytes, setUploadBytes] = useState(null);
  const backupInput = useRef(null);
  const keyInput = useRef(null);
  const live = useRef(true);
  const reviewedUpload = useRef(null);
  const readableReceipt = useRef(null);
  const inFlight = useRef(false);
  const retrySubmission = useRef(null);
  useEffect(() => { live.current = true; return () => { live.current = false; }; }, []);
  const load = useCallback(async options => {
    const reply = await readRecovery(requestId, options);
    if (requestId && reply.data?.operation && reply.data.operation.id !== requestId) {
      throw new Error('Station returned a different recovery receipt.');
    }
    return { ...reply, recoveryRequestId: requestId };
  }, [requestId]);
  const resource = usePollingResource(load, 2000, epoch);
  const snapshot = resource.response?.recoveryRequestId === requestId ? resource.response.data : null;
  const current = snapshot ? snapshot.operation : submitted;
  const available = Boolean(!resource.error && snapshot?.available);
  readableReceipt.current = available ? snapshot.operation : null;
  const active = Boolean(busy || activePhases.has(current?.phase));
  const retryVerify = current?.phase === 'failed' && current.action === 'verify';
  const stagedRestore = current?.kind === 'restore' && (['uploaded', 'verified'].includes(current.phase) || retryVerify);
  const legacyKey = sameUpload(plainKey?.operation, current) ? plainKey : null;
  const expectedDigest = current && checksum?.id === current.id ? checksum.value : '';
  const uncertain = notice?.uncertain;
  const blocked = !available || active || uncertain || Boolean(current && !labels[current.phase]);
  const canStart = !blocked && !stagedRestore;
  useEffect(() => {
    const receipt = snapshot?.operation;
    if (!receipt || !uncertain || receipt.id !== notice.id) return;
    if (notice.expectedPhases && (!notice.expectedPhases.includes(receipt.phase) ||
        (notice.action && receipt.action !== notice.action) ||
        (notice.priorPhase === receipt.phase && notice.priorUpdate === receipt.updated_at))) return;
    retrySubmission.current = null;
    setNotice(null);
  }, [snapshot, notice, uncertain]);

  const begin = async (label, action, { id, expectedPhases, receiptAction, original = false }) => {
    if (inFlight.current) return;
    inFlight.current = true;
    setRequestId(id);
    setSubmitted(original ? null : current);
    setBusy(label);
    setNotice(null);
    try {
      const reply = await action();
      if (!live.current) return;
      const result = reply?.data?.operation || reply?.data;
      if (result?.id !== id || !result.phase) throw new Error('Missing receipt');
      setSubmitted(result);
      retrySubmission.current = null;
    } catch (error) {
      if (!live.current) return;
      const status = error.response?.status;
      const uncertainReply = !status || status === 408 || status >= 500;
      const detail = error.response?.data?.detail;
      setNotice({ message: uncertainReply ? 'Checking the original request' :
        (typeof detail === 'string' ? detail : 'Request could not be completed.'), uncertain: uncertainReply,
        id, expectedPhases, action: receiptAction, priorPhase: current?.phase, priorUpdate: current?.updated_at });
      if (!uncertainReply) {
        retrySubmission.current = null;
        if (original) setRequestId(null);
      }
    } finally {
      inFlight.current = false;
      if (live.current) {
        setBusy(null);
        setUploadBytes(null);
        setEpoch(value => value + 1);
      }
    }
  };
  const newRequest = () => {
    try { return browserUuid(); }
    catch { setNotice({ message: 'Use a browser with secure random-number support.' }); return null; }
  };
  const create = () => {
    const id = newRequest();
    if (!id) return;
    const action = () => createStationBackup(id);
    retrySubmission.current = { id, label: 'Creating backup', action };
    begin('Creating backup', action, { id, original: true });
  };
  const upload = event => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || !canStart || inFlight.current) return;
    const id = newRequest();
    if (!id) return;
    setUploadBytes({ loaded: 0, total: file.size });
    const action = () => uploadStationBackup(file, id, progress => {
      if (live.current && inFlight.current) setUploadBytes({ loaded: progress.loaded, total: file.size });
    });
    retrySubmission.current = { id, label: 'Uploading backup', action };
    begin('Uploading backup', action, { id, original: true });
  };
  const verifyFile = async (file, selected, suppliedDigest = '') => {
    if (!file || blocked || !sameUpload(selected, readableReceipt.current)) return;
    if (file.size > 2048) { setNotice({ message: 'Choose an age recovery key file.' }); return; }
    setBusy('Reading recovery key');
    setNotice(null);
    try {
      const identity = await file.text();
      if (!live.current) return;
      if (!sameUpload(selected, readableReceipt.current)) {
        setBusy(null);
        return;
      }
      const stamp = /^# MDS archive SHA256: ([a-f0-9]{64})\r?$/m.exec(identity);
      const digest = stamp?.[1] || suppliedDigest;
      if (!digest) {
        setPlainKey({ operation: selected, file });
        setChecksum(null);
        setBusy(null);
        return;
      }
      setPlainKey(null);
      await begin('Verifying backup', () => verifyStationBackup(selected.id, identity, digest),
        { id: selected.id, receiptAction: 'verify', expectedPhases: ['queued', 'running', 'verifying', 'verified', 'failed'] });
    } catch {
      if (live.current) { setBusy(null); setNotice({ message: 'Could not read the selected key file.' }); }
    }
  };
  const verify = event => {
    const file = event.target.files?.[0];
    const selected = reviewedUpload.current;
    reviewedUpload.current = null;
    event.target.value = '';
    if (file) { setPlainKey(null); verifyFile(file, selected); }
  };
  const downloadKey = async () => {
    const selected = readableReceipt.current;
    if (blocked || !selected || inFlight.current) return;
    inFlight.current = true;
    setBusy('Preparing recovery key');
    setNotice(null);
    try {
      const { data } = await readRecoveryKey(selected.id);
      if (live.current && readableReceipt.current?.id === selected.id) saveKey(data, selected.id);
    } catch {
      if (live.current && readableReceipt.current?.id === selected.id) {
        setNotice({ message: 'Key download failed. Select Save recovery key to download the same key again.' });
      }
    } finally {
      inFlight.current = false;
      if (live.current) setBusy(null);
    }
  };
  const restarting = (activePhases.has(current?.phase) && ['capture', 'apply'].includes(current?.action)) ||
    current?.phase === 'restoring' || busy === 'Restoring station' || busy === 'Creating backup' ||
    (uncertain && (notice.action === 'apply' || retrySubmission.current?.label === 'Creating backup'));
  const stateLabel = resource.error ? (restarting ? 'Waiting for station restart' : 'Status unavailable') :
    busy || (uncertain ? 'Checking recovery status' : labels[current?.phase]) || (current ? 'Checking recovery status' : resource.loading ? 'Checking station'
      : snapshot?.available ? 'Ready' : 'Recovery helper unavailable');
  const confirmBackup = confirmation?.kind === 'create';
  const canConfirm = confirmBackup ? canStart && confirmation.id === (current?.id || null) :
    !blocked && sameUpload(confirmation, readableReceipt.current) && current?.phase === 'verified';

  return <section className="station-recovery operator-console" aria-label="Station backup and restore">
    <div className="station-recovery__actions">
      <ActionButton className="operator-button operator-button--primary"
        phase={busy === 'Creating backup' ? 'pending' : 'idle'} pendingLabel="Requesting backup…" disabled={!canStart} onClick={() => setConfirmation({ kind: 'create', id: current?.id || null })}>
        <FaDatabase aria-hidden="true" /> Back up station
      </ActionButton>
      <ActionButton className="operator-button" phase={busy === 'Uploading backup' ? 'pending' : 'idle'}
        pendingLabel="Uploading backup…" disabled={!canStart} onClick={() => backupInput.current?.click()}>
        <FaCloudUploadAlt aria-hidden="true" /> Restore backup
      </ActionButton>
      <input ref={backupInput} type="file" accept=".age" hidden aria-label="Station backup file" onChange={upload} />
    </div>
    <div className="station-recovery__status" role="status" aria-live="polite">
      <span>{current && ['ready', 'verified', 'restored'].includes(current.phase) && !resource.error ? <FaCheck aria-hidden="true" /> : <FaDatabase aria-hidden="true" />} {stateLabel}</span>
      {(active || resource.loading) && !resource.error && <progress className="operator-progress" aria-label={stateLabel}
        {...(uploadBytes?.total ? { value: uploadBytes.loaded, max: uploadBytes.total } : {})} />}
      {(current?.stage || current?.detail) && <span className="station-recovery__detail">{current.stage || current.detail}</span>}
      {current?.phase === 'failed' && current?.stage && current?.detail && <span className="station-recovery__detail">{current.detail}</span>}
      {resource.error && <button type="button" className="operator-button" onClick={() => setEpoch(value => value + 1)}><FaRedo aria-hidden="true" /> Check again</button>}
    </div>
    <p className="station-recovery__scope">
      Station backup includes projects, assets, settings, accounts, history, logs and recovery data.
      Aircraft-local Wi-Fi/MAVLink profiles and credentials are handled per aircraft in Enrollment.
    </p>
    {notice && <OperatorNotice tone={uncertain ? 'warning' : 'danger'} title={notice.message}
      action={uncertain && <><button type="button" className="operator-button" onClick={() => setEpoch(value => value + 1)}>Check again</button>
        {retrySubmission.current && <button type="button" className="operator-button" disabled={active} onClick={() => {
          const attempt = retrySubmission.current;
          begin(attempt.label, attempt.action, { id: attempt.id, original: true });
        }}>Retry original request</button>}</>} />}
    {!resource.loading && !resource.error && snapshot?.available === false &&
      <OperatorNotice tone="info" title={snapshot.reason || 'Install the station recovery helper'} />}
    {current?.kind === 'backup' && current.phase === 'ready' && available && <div className="station-recovery__downloads">
      <a className="operator-button operator-button--primary" href={stationBackupUrl(current.id)} download><FaDownload aria-hidden="true" /> Save backup</a>
      {current.key_available && <ActionButton className="operator-button" disabled={active} phase={busy === 'Preparing recovery key' ? 'checking' : 'idle'}
        checkingLabel="Reading recovery key…" onClick={downloadKey}>
        <FaKey aria-hidden="true" /> Save recovery key
      </ActionButton>}
    </div>}
    {stagedRestore && (current.phase === 'uploaded' || retryVerify) && <>
      <button type="button" className="operator-button" disabled={blocked} onClick={() => {
        reviewedUpload.current = current;
        keyInput.current?.click();
      }}><FaKey aria-hidden="true" /> {legacyKey ? 'Change recovery key' : 'Choose recovery key'}</button>
      {legacyKey && <>
        <label className="station-recovery__checksum">Original backup SHA-256
          <input autoComplete="off" spellCheck={false} value={expectedDigest} disabled={blocked} maxLength={128}
            placeholder="Paste the checksum from the original backup"
            onChange={event => setChecksum({ id: current.id, value: event.target.value.trim().toLowerCase() })} />
        </label>
        <ActionButton className="operator-button" disabled={blocked || !/^[a-f0-9]{64}$/.test(expectedDigest)}
          phase={busy === 'Reading recovery key' || busy === 'Verifying backup' ? 'checking' : 'idle'} checkingLabel="Verifying backup…"
          onClick={() => verifyFile(legacyKey.file, legacyKey.operation, expectedDigest)}>Verify backup</ActionButton>
      </>}
    </>}
    <input ref={keyInput} type="file" accept=".agekey,.txt" hidden aria-label="Recovery key file" onChange={verify} />
    {stagedRestore && current.phase === 'verified' && <button type="button" className="operator-button operator-button--primary" disabled={blocked} onClick={() => setConfirmation(current)}>
      <FaUndo aria-hidden="true" /> Restore station
    </button>}
    {stagedRestore && <ActionButton className="operator-button" phase={busy === 'Cancelling restore' ? 'pending' : 'idle'}
      pendingLabel="Cancelling…" disabled={blocked} onClick={() => {
      retrySubmission.current = null;
      begin('Cancelling restore', () => discardStationRestore(current.id), { id: current.id, expectedPhases: ['discarded'] });
    }}>Cancel restore</ActionButton>}
    {current?.phase === 'failed' && !stagedRestore && <button type="button" className="operator-button" onClick={() => { setNotice(null); setSubmitted(null); setRequestId(null); setEpoch(value => value + 1); }}>
      <FaRedo aria-hidden="true" /> Review station
    </button>}
    <details className="station-recovery__inventory"><summary>Included data</summary>
      {(snapshot?.inventory || []).map(item => <div key={item.name}>
        <span>{item.label}</span><span>{item.state}</span>
      </div>)}
      {current?.kind === 'backup' && current.phase === 'ready' && current.sha256 && <label className="station-recovery__checksum">
        Original backup SHA-256
        <input readOnly value={current.sha256} onFocus={event => event.target.select()} />
      </label>}
      <p>Contains private station data. Keep the backup and recovery key separately.</p>
    </details>
    <ConfirmDialog open={Boolean(confirmation)} appearance="console" title={confirmBackup ? 'Back up station' : 'Restore station'} tone={confirmBackup ? 'neutral' : 'danger'}
      message={<div className="station-recovery__confirm-message">{confirmBackup ? 'The dashboard pauses briefly while a consistent snapshot is made.' :
        <><p>The station will restart with this backup. If restart fails, the previous station is restored automatically.</p>
          <p>Keep the original station stopped. After restart, use the backup’s sign-in.</p></>}</div>}
      confirmLabel={confirmBackup ? 'Back up station' : 'Restore & restart'} confirmDisabled={!canConfirm}
      onCancel={() => setConfirmation(null)} onConfirm={() => {
        if (!canConfirm || inFlight.current) return;
        const selected = confirmation;
        setConfirmation(null);
        if (confirmBackup) { create(); return; }
        retrySubmission.current = null;
        begin('Restoring station', () => restoreStationBackup(selected.id), { id: selected.id, receiptAction: 'apply',
          expectedPhases: ['queued', 'running', 'restoring', 'restored', 'failed'] });
      }} />
  </section>;
}
