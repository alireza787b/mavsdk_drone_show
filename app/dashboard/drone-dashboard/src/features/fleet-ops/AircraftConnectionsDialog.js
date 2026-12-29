import { ActionButton } from '../../components/ui/ActionButton';
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { FaCheck, FaRedo, FaSearch, FaTrashAlt } from 'react-icons/fa';
import { ConfirmDialog } from '../../components/ui/OperatorPrimitives';
import InfoHint from '../../components/InfoHint';
import { extractServerNowMs } from '../../constants/fieldMappings';
import useObservationClock from '../../hooks/useObservationClock';
import {
  findCurrentEnrolledCandidate, probeAircraftConnection, readAircraftConnections, saveAircraftConnections,
} from '../../services/fleetEnrollmentApiService';
import { canonicalHost } from '../../utilities/networkAddress';
import AddressChoice, { resolveAddressChoice } from './AddressChoice';
import { telemetryPathLabel } from './telemetryConnection';
import './AircraftConnectionsDialog.css';

const EMPTY_DRAFT = { choice: '', custom: '', enabled: false };
const REMOVE_BACKUP = { ...EMPTY_DRAFT, choice: 'remove' };

function suggestionsFor(review) {
  return Array.from(new Map((review?.suggestions || []).map(({ address, network, interface: name }) => [address, {
    id: 'observed:' + address, ip: address, network, label: (network === 'vpn' ? 'VPN' : 'LAN') + ' · ' + name,
  }])).values());
}

function detail(error, fallback) {
  const message = error.response?.data?.detail;
  return typeof message === 'string' ? message : fallback;
}

function readBinding(review) {
  return JSON.stringify([review.candidate_id, review.node_uuid, String(review.hw_id), review.runtime_mode, review.incarnation]);
}

function isBackupAddress(address) {
  if (!canonicalHost(address, true)) return false;
  const [first, second] = address.split('.').map(Number);
  return first > 0 && first !== 127 && first < 224 && !(first === 169 && second === 254);
}

export default function AircraftConnectionsDialog({ candidateId, nodeUuid, hwId, runtimeMode, onClose, onSaved,
  telemetryRow, telemetryCurrent, telemetryClock }) {
  const [review, setReview] = useState(null);
  const now = useObservationClock();
  const [draft, setDraft] = useState(EMPTY_DRAFT);
  const [editing, setEditing] = useState(false);
  const [proof, setProof] = useState(null);
  const [pending, setPending] = useState('read');
  const [requiresRead, setRequiresRead] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const request = useRef(null);
  const binding = useRef(null);

  const reload = useCallback(async () => {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setPending('read');
    setError('');
    setProof(null);
    setSaved(false);
    try {
      let id = candidateId;
      let expectedUuid = nodeUuid;
      if (!id) {
        const candidate = await findCurrentEnrolledCandidate(hwId, runtimeMode, controller.signal);
        if (controller.signal.aborted) return;
        ({ candidate_id: id, node_uuid: expectedUuid } = candidate);
      }
      const { data, headers } = await readAircraftConnections(id, controller.signal);
      if (controller.signal.aborted) return;
      if (data?.candidate_id !== id || data.node_uuid !== expectedUuid || String(data.hw_id) !== String(hwId)
        || data.runtime_mode !== runtimeMode || !data.incarnation || !data.revision
        || (binding.current && readBinding(data) !== binding.current)) {
        throw new Error('The enrolled aircraft changed. Close this review and open it again.');
      }
      binding.current = readBinding(data);
      setReview({ ...data, receiptClock: { receivedAtMs: Date.now(), serverNowMs: extractServerNowMs(headers) } });
      setDraft({ choice: data.backup_ip ? 'gcs' : '', custom: '', enabled: data.enabled });
      setEditing(false);
      setRequiresRead(false);
    } catch (failure) {
      if (!controller.signal.aborted) {
        setReview(null);
        setError(detail(failure, failure.response ? 'Aircraft addresses unavailable.' : failure.message));
      }
    } finally {
      if (request.current === controller) { request.current = null; setPending(''); }
    }
  }, [candidateId, nodeUuid, hwId, runtimeMode]);

  useEffect(() => {
    reload();
    return () => {
      request.current?.abort();
      request.current = null;
    };
  }, [reload]);

  useEffect(() => {
    if (!proof?.verified) return undefined;
    const timeout = setTimeout(() => setProof(current => current === proof ? null : current), 30000);
    return () => clearTimeout(timeout);
  }, [proof]);

  const observed = suggestionsFor(review);
  const addressProps = { configuredIp: review?.backup_ip, observed,
    occupied: review?.primary_ip ? [{ id: 'the preferred connection', ip: review.primary_ip }] : [], ipv4Only: true };
  const address = resolveAddressChoice({ ...addressProps, value: draft }).address;
  const valid = isBackupAddress(address) && address !== review?.primary_ip;
  const changed = Boolean(review && ((address || null) !== review.backup_ip || draft.enabled !== review.enabled));
  const canSave = changed && !requiresRead && (draft.choice === 'remove' || valid)
    && (!draft.enabled || (proof?.verified === true && proof.address === address));

  const choose = next => {
    if (pending === 'save' || pending === 'read') return;
    request.current?.abort();
    request.current = null;
    setPending('');
    const nextAddress = resolveAddressChoice({ ...addressProps, value: next }).address;
    if (proof?.address !== nextAddress) setProof(null);
    setDraft(next);
    setSaved(false);
    setError('');
  };

  const probe = async (addresses, recommend = false) => {
    if (!review || !addresses.length || request.current || requiresRead) return;
    const controller = new AbortController();
    request.current = controller;
    setPending('probe');
    setProof(null);
    setError('');
    try {
      let result;
      let peerResult;
      for (const candidate of addresses) {
        const { data } = await probeAircraftConnection(review.candidate_id,
          { expected_revision: review.revision, backup_ip: candidate }, controller.signal);
        if (controller.signal.aborted) return;
        if (data?.address !== candidate || typeof data.verified !== 'boolean') throw new Error('Incomplete address verification');
        result = data;
        if (result.verified) {
          if (result.proof_mode !== 'reported_peer') break;
          peerResult ??= result;
        }
      }
      if (!result.verified || result.proof_mode === 'reported_peer') result = peerResult || result;
      setProof({ ...result, recommended: recommend && result.verified });
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (failure.response?.status === 409) setRequiresRead(true);
      setError(detail(failure, 'Address verification unavailable. Try again.'));
    } finally {
      if (request.current === controller) { request.current = null; setPending(''); }
    }
  };

  const save = async () => {
    if (!canSave || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setPending('save');
    setError('');
    try {
      const { data } = await saveAircraftConnections(review.candidate_id,
        { expected_revision: review.revision, backup_ip: address || null, enabled: draft.enabled }, controller.signal);
      if (controller.signal.aborted) return;
      if (!data || readBinding(data) !== binding.current || !data.revision
        || data.primary_ip !== review.primary_ip || data.backup_ip !== (address || null) || data.enabled !== draft.enabled) {
        throw new Error('Save readback did not match');
      }
      setReview(data);
      setDraft({ choice: data.backup_ip ? 'gcs' : '', custom: '', enabled: data.enabled });
      setProof(null);
      setEditing(false);
      setSaved(true);
      onSaved?.();
    } catch (failure) {
      if (controller.signal.aborted) return;
      setProof(null);
      setRequiresRead(true);
      setError(detail(failure, 'Save unconfirmed. Check the saved addresses.'));
    } finally {
      if (request.current === controller) { request.current = null; setPending(''); }
    }
  };

  const detectable = ['lan', 'vpn'].flatMap(network => {
    const option = observed.find(entry => entry.network === network);
    return option ? [option.ip] : [];
  });
  const locked = pending === 'read' || pending === 'save' || requiresRead;
  const liveReceipt = telemetryRow?.connection;
  const liveMatches = liveReceipt && liveReceipt.revision === review?.revision
    && liveReceipt.address === (liveReceipt.path === 'backup' ? review.backup_ip : review.primary_ip);
  const path = review?.enabled && (liveMatches
    ? telemetryPathLabel(liveReceipt, !requiresRead && telemetryCurrent, telemetryClock, now)
    : telemetryPathLabel(review.observation, !requiresRead && !telemetryRow && review.observation_current, review.receiptClock, now));

  return <ConfirmDialog open appearance="console" title={`Aircraft H${hwId} connection`}
    headerAction={String(runtimeMode).toUpperCase()} confirmLabel="Save addresses" busyLabel="Saving…"
    busy={pending === 'save'} confirmPhase={saved ? 'success' : undefined} successLabel="Saved"
    confirmDisabled={!canSave || Boolean(pending)} onCancel={onClose} onConfirm={save}
    message={<div className="aircraft-connections">
      {pending === 'read' && <p role="status">Reading station addresses…</p>}
      {review && <dl className="aircraft-connections__readings">
        <div><dt>Preferred address</dt><dd><code>{review.primary_ip}</code></dd></div>
        <div><dt>{review.proof_mode === 'reported_peer' ? <>
          <span>Aircraft-only backup</span><InfoHint hoverable label="About aircraft-only backup"
            content="Aircraft-to-aircraft backup. The station uses the preferred address." />
        </> : 'Alternate address'}</dt>
          <dd>{review.backup_ip && <code>{review.backup_ip}</code>}</dd></div>
        {review.backup_ip && review.proof_mode !== 'reported_peer' && <div><dt>Approval</dt>
          <dd>{review.enabled ? 'Verified' : 'Needs verification'}</dd></div>}
        {review.enabled && review.proof_mode !== 'reported_peer' && <div><dt>Telemetry path</dt><dd>{path || 'Unknown'}</dd></div>}
      </dl>}
      {saved && <p role="status"><FaCheck aria-hidden="true" /> {review?.backup_ip && !review.enabled
        ? 'Saved · verify address' : 'Addresses saved'}</p>}
      {error && <p role="alert">{error}</p>}
      {(requiresRead || (!review && error)) && <ActionButton pendingLabel="Checking…" type="button" className="operator-button" disabled={pending === 'read'}
        onClick={reload}><FaRedo aria-hidden="true" /> Check saved addresses</ActionButton>}
      {review && !editing && <div className="aircraft-connections__actions">
        <button type="button" className="operator-button" disabled={locked} onClick={() => {
          setDraft({ ...draft, enabled: true });
          setEditing(true); setSaved(false);
        }}>
          {address ? 'Change backup' : 'Add backup'}
        </button>
        {address && <button type="button" className="operator-button operator-button--ghost" disabled={locked}
          onClick={() => choose(REMOVE_BACKUP)}><FaTrashAlt aria-hidden="true" /> Remove backup</button>}
      </div>}
      {review && editing && <>
        <AddressChoice {...addressProps} value={draft} busy={locked} showUnavailable={false}
          legend="Backup address" savedLabel="Saved backup" inputMode="url" placeholder="IPv4 address"
          onChange={(choice, _address, _error, custom) => choose({ ...draft, choice, custom })} />
        {address && !valid && <p role="status">{address === review.primary_ip ? 'Choose a different address from preferred.' : 'Enter an assigned IPv4 address.'}</p>}
        <div className="aircraft-connections__actions">
          <ActionButton pendingLabel="Verifying…" type="button" className="operator-button" disabled={locked || pending === 'probe' || !valid}
            onClick={() => probe([address])}><FaCheck aria-hidden="true" /> Verify address</ActionButton>
          {detectable.length > 0 && <ActionButton pendingLabel="Searching…" type="button" className="operator-button operator-button--ghost"
            disabled={locked || pending === 'probe'} onClick={() => probe(detectable, true)}>
            <FaSearch aria-hidden="true" /> Find backup
          </ActionButton>}
          {address && <button type="button" className="operator-button operator-button--ghost" disabled={locked}
            onClick={() => { choose(REMOVE_BACKUP); setEditing(false); }}><FaTrashAlt aria-hidden="true" /> Remove backup</button>}
        </div>
        <p className="aircraft-connections__proof" role="status">
          {pending === 'probe' ? 'Checking address…' : proof && (proof.recommended && proof.proof_mode !== 'reported_peer'
            ? `Recommended backup · ${proof.address}` : `${proof.address} · ${proof.reason}`)}
        </p>
        <p className="aircraft-connections__policy" role="note">
          A verified address follows the fleet LAN/VPN policy. Remove the address to exclude this aircraft.
        </p>
      </>}
      {review && !editing && draft.choice === 'remove' && <p role="status">Save addresses to remove the backup.</p>}
    </div>} />;
}
