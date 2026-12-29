import React, { forwardRef, useEffect, useRef, useState } from 'react';
import { FaCheck, FaCircleNotch, FaExclamationTriangle, FaRedoAlt } from 'react-icons/fa';
import '../../styles/ActionButton.css';

// Promise settlement ends local pending feedback. Only the operation owner can
// confirm success, distinguish partial receipts or authorize another submission.
export const ActionButton = forwardRef(function ActionButton({
  phase, pendingLabel = 'Working…', checkingLabel = 'Checking…', retryLabel = 'Retry',
  successLabel = 'Done', partialLabel = 'Partial', uncertainLabel = 'Check status',
  children, onClick, onRetry, className = '', disabled, iconOnly = false, ...props
}, ref) {
  const [settled, setSettled] = useState(false);
  const [local, setLocal] = useState('idle');
  const submitting = useRef(false);
  useEffect(() => {
    if (phase !== 'success') { setSettled(false); return undefined; }
    const timer = setTimeout(() => setSettled(true), 1500);
    return () => clearTimeout(timer);
  }, [phase]);
  const state = phase === 'success' && settled ? 'idle' : phase ?? local;
  const waiting = state === 'pending' || state === 'checking';
  const review = state === 'uncertain' || state === 'partial';
  const label = { success: successLabel, pending: pendingLabel, checking: checkingLabel,
    error: retryLabel, partial: partialLabel, uncertain: uncertainLabel }[state];
  const Icon = waiting ? FaCircleNotch : state === 'success' ? FaCheck : review ? FaExclamationTriangle : FaRedoAlt;
  const action = review ? onRetry : state === 'error' ? onRetry || onClick : onClick;
  function activate(event) {
    if (submitting.current) return;
    const task = action?.(event);
    if (phase != null || !task || typeof task.then !== 'function') return;
    submitting.current = true;
    setLocal('pending');
    Promise.resolve(task).then(() => setLocal('idle'), () => setLocal('uncertain'))
      .finally(() => { submitting.current = false; });
  }
  return <button type="button" ref={ref} {...props} className={`action-button ${className}`}
    data-action-state={state} data-icon-only={iconOnly || undefined} aria-busy={waiting || undefined}
    title={iconOnly && typeof label === 'string' ? label : props.title}
    disabled={disabled || waiting || state === 'success' || (review && !onRetry)} onClick={activate}>
    <span className="action-button__rest" aria-hidden={Boolean(label) || undefined}>{children}</span>
    <span className="action-button__change" aria-live="polite" aria-atomic="true">
      {label && <><Icon aria-hidden="true" /><span className={iconOnly ? 'action-button__spoken' : undefined}>{label}</span></>}
    </span>
  </button>;
});
