import React, { useCallback, useEffect, useRef, useState } from 'react';
import { getProjectSettingsPreset, getReceiverSettingsPreset, removeReceiverSettingsPreset, stageReceiverSettingsPreset } from '../../services/gcsApiService';
import { FaSyncAlt, FaTimes } from 'react-icons/fa';
import { ActionIconButton, OperatorNotice } from '../ui';
import { settingValue } from '../../utilities/environmentSettings';
import { validateSnapshot } from './ProjectSettingsPreset';

const sameRevision = (left, right) => left && right &&
  ['project_id', 'workspace_generation', 'revision'].every(key => left[key] === right[key]);
const sameReceiver = (left, right) => left && right &&
  ['hw_id', 'node_uuid', 'runtime_mode', 'candidate_id'].every(key => String(left[key]) === String(right[key]));

export default function ReceiverSettingsPreset({ hwId, label, busy, connected, onCompare }) {
  const [view, setView] = useState(null);
  const [preset, setPreset] = useState(null);
  const [working, setWorking] = useState(false);
  const [notice, setNotice] = useState(null);
  const active = useRef(null);
  const currentCompare = useRef(onCompare);
  currentCompare.current = onCompare;

  const load = useCallback(async (signal) => {
    const [receiverReply, presetReply] = await Promise.all([
      getReceiverSettingsPreset(hwId, signal), getProjectSettingsPreset(signal, 'node'),
    ]);
    const snapshot = validateSnapshot(presetReply?.data, 'node');
    const current = receiverReply?.data;
    if (String(current?.receiver?.hw_id) !== hwId ||
        !['node_uuid', 'runtime_mode', 'candidate_id'].every(key => current.receiver[key]) ||
        !sameRevision(current, snapshot)) {
      throw new Error('Preset changed');
    }
    return { current, snapshot };
  }, [hwId]);

  const refresh = useCallback(async () => {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    setWorking(true);
    setView(null);
    setPreset(null);
    setNotice(null);
    try {
      const { current, snapshot } = await load(controller.signal);
      if (!controller.signal.aborted) {
        setView(current);
        setPreset(snapshot);
      }
    } catch {
      if (!controller.signal.aborted) setNotice('Project preset or enrollment unavailable. Refresh to check.');
    } finally {
      if (!controller.signal.aborted) setWorking(false);
    }
  }, [load]);

  useEffect(() => {
    refresh();
    return () => active.current?.abort();
  }, [refresh]);

  const stage = async () => {
    const signal = active.current.signal;
    setWorking(true);
    setNotice(null);
    try {
      const response = await stageReceiverSettingsPreset(hwId, {
        receiver: view.receiver,
        project_id: view.project_id,
        expected_generation: view.workspace_generation,
        expected_revision: view.revision,
        expected_stage_id: view.staged?.stage_id ?? null,
      }, signal);
      if (signal.aborted) return;
      const saved = response?.data;
      if (!saved?.staged?.stage_id || !sameRevision(saved, view) || !sameRevision(saved.staged, view) ||
          !sameReceiver(saved.receiver, view.receiver) || !sameReceiver(saved.staged.receiver, view.receiver)) {
        throw new Error('Unconfirmed stage');
      }
      setView(saved);
    } catch {
      if (signal.aborted) return;
      setView(null);
      setPreset(null);
      setNotice('Stage unconfirmed or changed. Refresh before trying again.');
    } finally {
      if (!signal.aborted) setWorking(false);
    }
  };

  const compare = async () => {
    const signal = active.current.signal;
    setWorking(true);
    setNotice(null);
    try {
      const { current, snapshot } = await load(signal);
      if (signal.aborted) return;
      if (!sameRevision(current, view) || !sameReceiver(current.receiver, view.receiver) ||
          current.staged?.stage_id !== view.staged?.stage_id ||
          !sameRevision(current.staged, current) || !sameReceiver(current.staged.receiver, current.receiver)) {
        setView(current);
        setPreset(snapshot);
        setNotice('Project or receiver changed. Check the latest preset before reviewing.');
        return;
      }
      const started = await currentCompare.current(snapshot.profile.entries, current.staged, signal);
      if (started === false && !signal.aborted) setNotice('Finish the current edit and review again.');
    } catch {
      if (!signal.aborted) setNotice('Unable to check the staged preset. Refresh before trying again.');
    } finally {
      if (!signal.aborted) setWorking(false);
    }
  };

  const remove = async () => {
    const signal = active.current.signal;
    setWorking(true);
    setNotice(null);
    try {
      const { data } = await removeReceiverSettingsPreset(hwId, view.staged.stage_id, signal);
      if (signal.aborted) return;
      if (data?.staged !== null || !sameReceiver(data.receiver, view.receiver) || !sameRevision(data, view)) {
        await refresh();
        return;
      }
      setView(data);
    } catch {
      if (signal.aborted) return;
      setView(null);
      setPreset(null);
      setNotice('Removal unconfirmed or changed. Refresh to check.');
    } finally {
      if (!signal.aborted) setWorking(false);
    }
  };

  const staged = view?.staged;
  const currentStage = !!staged?.stage_id && sameRevision(staged, view) && sameReceiver(staged.receiver, view.receiver);
  const entries = preset ? preset.profile.entries : {};
  const hasEntries = !!Object.keys(entries).length;
  return (
    <section className="environments-page__preset" aria-label={`Project preset for ${label}`}>
      <header className="environments-page__toolbar">
        <h2>Project preset for {label}</h2>
        <ActionIconButton icon={<FaSyncAlt />} label="Refresh preset" title="Refresh preset" disabled={busy || working} onClick={refresh} />
      </header>
      {notice && <OperatorNotice tone="warning" title={notice} />}
      {working && !view && <p role="status">Checking project preset…</p>}
      {view && preset && <>
        <p>{preset.project_name || preset.project_id} · Revision {preset.revision}</p>
        {staged && <p>{currentStage ? 'Preset staged for this receiver' : `Staged preset is out of date · Revision ${staged.revision}`}</p>}
        {!hasEntries && <p>No aircraft preferences saved in this project.</p>}
        {hasEntries && <dl className="environments-page__review">{preset.settings.filter(entry => Object.hasOwn(entries, entry.name)).map(entry => (
          <div key={entry.name}><dt>{entry.title}</dt><dd>{settingValue(entries[entry.name], entry)}</dd></div>
        ))}</dl>}
        {(hasEntries || staged) && <div className="environments-page__actions">
          {hasEntries && (currentStage
            ? <button type="button" className="operator-button operator-button--primary" disabled={busy || working} onClick={compare}>Review staged preset</button>
            : <button type="button" className="operator-button operator-button--primary" disabled={busy || working} onClick={stage}>Stage project preset</button>)}
          {staged && <ActionIconButton icon={<FaTimes />} label="Remove staged preset" title="Remove staged preset" disabled={busy || working} onClick={remove} />}
          {!connected && hasEntries && <small>{currentStage ? 'Connect the receiver to review.' : 'Can stage while offline.'}</small>}
        </div>}
        <details>
          <summary>Details</summary>
          <small>Staging saves a reference here, even when the receiver is offline. Review and save on the connected receiver.</small>
        </details>
      </>}
    </section>
  );
}
