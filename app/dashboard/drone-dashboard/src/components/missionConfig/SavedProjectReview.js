import React, { useEffect, useRef, useState } from 'react';
import { ConfirmDialog } from '../ui';
import { archiveSavedProject, renameSavedProject, reviewSavedProject } from '../../services/gcsApiService';

const names = new Map([['fleet-plan', 'Setup'], ['fleet', 'Aircraft'], ['swarm', 'Formation'], ['origin', 'Origin']]);
const itemKey = (domain, id) => `${domain}:${id}`;

function itemLabels(items, references) {
  const groups = new Map(), labels = new Map();
  for (const { domain, resource_id: id } of [...items, ...references]) {
    const label = names.get(domain) || 'Saved item';
    if (!groups.has(label)) groups.set(label, new Set());
    groups.get(label).add(itemKey(domain, id));
  }
  for (const [label, keys] of groups) {
    [...keys].forEach((key, index) => labels.set(key, keys.size > 1 ? `${label} ${index + 1}` : label));
  }
  return labels;
}

function SavedItemList({ items, references }) {
  if (!items.length) return <p>No saved items.</p>;
  const labels = itemLabels(items, references);
  const usage = new Map();
  for (const reference of references) {
    const key = itemKey(reference.target_domain, reference.target_resource_id);
    if (!usage.has(key)) usage.set(key, []);
    usage.get(key).push(labels.get(itemKey(reference.domain, reference.resource_id)));
  }
  return (
    <ul className="saved-project-review__items" aria-label="Saved items">
      {items.map(({ domain, resource_id: id }) => {
        const key = itemKey(domain, id);
        const usedBy = usage.get(key);
        return (
          <li key={key}>
            <strong>{labels.get(key)}</strong>
            {usedBy ? <small>Referenced by {usedBy.join(', ')}</small> : null}
          </li>
        );
      })}
    </ul>
  );
}

export default function SavedProjectReview({ id, onClose, onSaved, onMoved }) {
  const [requestVersion, setRequestVersion] = useState(0);
  const [review, setReview] = useState(null);
  const [name, setName] = useState('');
  const [failure, setFailure] = useState(null);
  const [saving, setSaving] = useState(false);
  const active = useRef(false);
  const editing = useRef(false);
  useEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  useEffect(() => {
    const request = new AbortController();
    reviewSavedProject(id, request.signal)
      .then(({ data, headers }) => {
        if (request.signal.aborted) return;
        if (data?.project?.project_id !== id || typeof data.project.name !== 'string'
          || typeof data.archived !== 'boolean' || typeof data.has_retained_assignment !== 'boolean'
          || !Array.isArray(data.items) || !Array.isArray(data.references) || !headers?.etag) {
          throw new Error('Missing saved project review');
        }
        setName(data.project.name);
        setReview({ ...data, tag: headers.etag });
      })
      .catch((error) => {
        if (request.signal.aborted) return;
        const status = error?.response?.status;
        setFailure(status === 413 ? { message: 'Too many saved items to review here. Download the project to inspect it.' }
          : status === 404 ? { message: 'This saved project is no longer available.' }
            : { message: 'Could not load the saved project.', reload: true });
      });
    return () => request.abort();
  }, [id, requestVersion]);

  const action = async (move = false) => {
    if (!review || failure || editing.current) return;
    if (move ? review.has_retained_assignment || name.trim() !== review.project.name
      : !name.trim() || name.trim() === review.project.name) return;
    const archived = !review.archived;
    editing.current = true;
    setSaving(true);
    try {
      const { data } = move ? await archiveSavedProject(id, archived, review.tag)
        : await renameSavedProject(id, name.trim(), review.tag);
      if (!active.current) return;
      if (data?.project?.project_id !== id || data.operational_adoption !== false
        || (move ? data.archived !== archived : data.project.name !== name.trim())) {
        throw new Error('Missing saved project receipt');
      }
      if (move) onMoved(data.project);
      else onSaved(data.project);
    } catch (error) {
      if (active.current) {
        const changed = error?.response?.status === 409;
        setFailure({ message: changed ? 'The project changed. Reload to review it.'
          : 'Could not confirm the change. Reload to check.', reload: true });
      }
    } finally {
      editing.current = false;
      if (active.current) setSaving(false);
    }
  };

  const reload = () => {
    setReview(null);
    setFailure(null);
    setRequestVersion(value => value + 1);
  };

  return (
    <ConfirmDialog open title={review?.archived ? 'Archived project' : 'Saved project'}
      cancelLabel="Close" confirmLabel="Save name"
      busy={saving} appearance="console" onConfirm={() => action()} onCancel={onClose}
      confirmDisabled={!review || !!failure || !name.trim() || name.trim() === review.project.name}
      message={(
        <div className="saved-project-review">
          {review ? (
            <>
              <label className="saved-project-review__name">
                <span>Project name</span>
                <input type="text" value={name} maxLength={160} onChange={event => setName(event.target.value)}
                  disabled={saving || !!failure} />
              </label>
              <SavedItemList items={review.items} references={review.references} />
              {review.has_retained_assignment ? <p>Referenced in setup history.</p> : (
                <button type="button" className="saved-project-review__move operator-button operator-button--ghost"
                  disabled={saving || !!failure || name.trim() !== review.project.name} onClick={() => action(true)}>
                  {review.archived ? 'Restore to saved projects' : 'Archive project'}
                </button>
              )}
            </>
          ) : !failure ? <p role="status">Loading saved project…</p> : null}
          {failure ? (
            <div role="status">
              <p>{failure.message}</p>
              {failure.reload ? (
                <button type="button" className="operator-button operator-button--ghost" onClick={reload}>Reload</button>
              ) : null}
            </div>
          ) : null}
        </div>
      )} />
  );
}
