import React, { forwardRef, useEffect, useState } from 'react';
import { FaCheck, FaCircleNotch, FaRedoAlt } from 'react-icons/fa';
import '../../styles/ActionButton.css';

// The caller owns the operation and its receipt. A resolved HTTP request alone
// cannot tell us whether an aircraft performed the requested action.
export const ActionButton = forwardRef(function ActionButton({
  phase = 'idle', pendingLabel = 'Working…', checkingLabel = 'Checking…', retryLabel = 'Retry',
  successLabel = 'Done', children, onClick, onRetry, className = '', disabled, ...props
}, ref) {
  const [settled, setSettled] = useState(false);
  useEffect(() => {
    if (phase !== 'success') { setSettled(false); return undefined; }
    const timer = setTimeout(() => setSettled(true), 1500);
    return () => clearTimeout(timer);
  }, [phase]);
  const state = phase === 'success' && settled ? 'idle' : phase;
  const waiting = state === 'pending' || state === 'checking';
  const label = { success: successLabel, pending: pendingLabel, checking: checkingLabel, error: retryLabel }[state];
  const Icon = waiting ? FaCircleNotch : state === 'success' ? FaCheck : FaRedoAlt;
  return <button type="button" ref={ref} {...props} className={`action-button ${className}`}
    data-action-state={state} aria-busy={waiting || undefined}
    disabled={disabled || waiting || state === 'success'} onClick={state === 'error' ? onRetry || onClick : onClick}>
    <span className="action-button__rest" aria-hidden={Boolean(label) || undefined}>{children}</span>
    <span className="action-button__change" aria-live="polite" aria-atomic="true">
      {label && <><Icon aria-hidden="true" />{label}</>}
    </span>
  </button>;
});
