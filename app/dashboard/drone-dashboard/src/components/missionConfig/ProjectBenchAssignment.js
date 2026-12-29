import { ActionButton } from '../ui/ActionButton';
import React, { useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useReconnectRehearsal } from '../../features/fleet-ops/ReconnectRehearsalContext';
import { ConfirmDialog } from '../ui';

export default function ProjectBenchAssignment({ name, saved, fleet, disabled, onRefresh }) {
  const rehearsal = useReconnectRehearsal();
  const [review, setReview] = useState(null);
  const [selected, setSelected] = useState([]);
  const [canReplace, setCanReplace] = useState(false);
  const [failure, setFailure] = useState(false);
  const [refreshError, setRefreshError] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [receipt, setReceipt] = useState(null);
  const firstTarget = useRef(null);
  const { snapshot, busy, sourceError, actionError, act } = rehearsal || {};
  const eligible = review?.eligible || [];
  const targets = eligible.filter(node => selected.includes(node.id));
  const needsReplacement = targets.some(node => node.canCancel);
  const waiting = Boolean(busy || sourceError || !snapshot?.catalogEnabled || !snapshot.libraryId || !snapshot.mode);
  const stale = Boolean(review && (review.generation !== snapshot?.generation
    || review.libraryId !== snapshot?.libraryId || review.mode !== snapshot?.mode));
  const close = () => setReview(null);
  const show = () => {
    setSelected([]);
    setCanReplace(false);
    setFailure(false);
    setRefreshError(false);
    setReview({ saved, generation: snapshot.generation, libraryId: snapshot.libraryId, mode: snapshot.mode,
      eligible: snapshot.nodes.filter(node => fleet.some(row => 'H' + row.hw_id === node.id)) });
  };
  const submit = async () => {
    if (waiting || disabled || stale || failure || !review || !targets.length || (needsReplacement && !canReplace)) return;
    const ids = targets.map(node => node.id);
    setFailure(false);
    if (await act('assign_saved', { ...review.saved, generation: review.generation, library_id: review.libraryId, mode: review.mode, targets: ids,
      ...(needsReplacement ? { replace_pending: true } : {}) })) {
      setReceipt({ revision: review.saved.revision, targets: ids });
      close();
    } else setFailure(true);
  };
  const refresh = async () => {
    setRefreshing(true);
    const checked = await onRefresh();
    setRefreshing(false);
    if (checked) close();
    else setRefreshError(true);
  };

  return <section className="project-bench" aria-label="Local bench assignment">
    <div><strong>Local bench</strong><p>Simulated aircraft</p></div>
    <button type="button" className="operator-button operator-button--ghost" disabled={disabled || !saved || waiting} onClick={show}>
      Assign saved revision
    </button>
    {receipt && <p className="project-bench__receipt" role="status">Assigned r{receipt.revision} to {receipt.targets.join(', ')}.{' '}
      <Link to={'/fleet-ops?bench=' + receipt.targets[0]}>Open Fleet Ops</Link></p>}
    {sourceError && <p className="project-bench__receipt" role="status">Bench unavailable. No assignment can be requested.</p>}
    {snapshot && !snapshot.catalogEnabled && <p className="project-bench__receipt" role="status">The local bench is not running in catalog rehearsal mode.</p>}
    <ConfirmDialog open={Boolean(review)} appearance="console" title="Assign saved revision" confirmLabel="Assign selected aircraft"
      onConfirm={submit} onCancel={close} busy={Boolean(busy || refreshing)} initialFocusRef={firstTarget}
      confirmDisabled={waiting || disabled || stale || failure || !targets.length || (needsReplacement && !canReplace)}
      message={<div className="project-bench-dialog">
        <p><strong>{name}</strong> · r{review?.saved.revision} · <code>{review?.saved.digest.slice(0, 8)}</code></p>
        <p>Offline aircraft wait to reconnect.</p>
        {eligible.length ? <fieldset><legend>Bench aircraft</legend>{eligible.map((node, index) => <label key={node.id}>
          <input type="checkbox" aria-label={node.id} checked={selected.includes(node.id)} disabled={waiting || stale || refreshing}
            ref={index === 0 ? firstTarget : undefined}
            onChange={() => { setSelected(current => current.includes(node.id) ? current.filter(id => id !== node.id) : [...current, node.id]); setCanReplace(false); }} />
          <strong>{node.id}</strong><span>{node.online ? 'Online' : 'Offline'}{node.canCancel ? ' · Assignment pending' : ''}</span>
        </label>)}</fieldset> : <p>No aircraft in this saved revision match the local bench.</p>}
        {needsReplacement && <label><input type="checkbox" checked={canReplace} disabled={waiting || stale || refreshing}
          onChange={event => setCanReplace(event.target.checked)} />Replace pending assignments</label>}
        {stale && <p role="status">Bench assignments changed while you were reviewing. Refresh before choosing aircraft again.</p>}
        {failure && <p role="alert">{actionError || 'Assignment unconfirmed. Check Fleet Ops before trying again.'}</p>}
        {refreshError && <p role="alert">Could not check the saved copy. Try again.</p>}
        {(failure || stale) && <ActionButton phase={refreshing ? 'checking' : 'idle'} type="button" className="operator-button operator-button--ghost" disabled={busy || disabled || refreshing}
          onClick={refresh}>Refresh saved revision</ActionButton>}
      </div>} />
  </section>;
}
