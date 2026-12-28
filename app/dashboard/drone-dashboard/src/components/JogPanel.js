import { ActionButton } from './ui/ActionButton';
import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { FaArrowsAlt, FaColumns, FaCompressAlt, FaExpandAlt, FaTimes, FaWindowRestore } from 'react-icons/fa';

export function JogStatus({ action }) {
  const { request, monitor, summary, busy, checkingAction, error, uncertain, check } = action;
  if (!request && !monitor && !busy && !error) return null;
  const timedOut = monitor?.outcome === 'timeout' || monitor?.progress?.stage === 'timeout';
  const reason = monitor?.lateEvidence?.executions ? null : monitor?.targetIssues?.[0]?.reason || monitor?.errorSummary;
  const status = busy ? (checkingAction ? 'Checking receipt…' : 'Sending…')
    : monitor?.lateEvidence?.executions ? monitor.lateEvidence.label
      : timedOut && !monitor?.acks?.rejected ? 'Timed out · outcome unconfirmed'
        : uncertain ? (request.commandId ? 'Execution unconfirmed' : 'Receipt unconfirmed')
          : monitor?.acks?.rejected || (error && !request) ? 'Rejected'
            : monitor?.progress?.label || (monitor?.isTerminal ? 'Finished' : 'Awaiting execution');
  return <div className="jog-status" role="status" aria-label={`${summary === 'Hold' ? 'Hold' : 'Move'} status`}>
    <strong>{summary}</strong><span>{status}</span>
    {uncertain && <ActionButton pendingLabel="Checking receipt…" type="button" className="operator-button" onClick={check}>
      {request.commandId ? 'Check status' : 'Check receipt'}
    </ActionButton>}
    {(error || reason) && <span className="jog-status__issue">{error || reason}</span>}
  </div>;
}

function Tool({ label, Icon, onClick }) {
  return <button type="button" className="operator-button operator-button--ghost" title={label} aria-label={label}
    onClick={onClick}><Icon aria-hidden="true" /></button>;
}

export default function JogPanel({ status, headerAction, message, onCancel, onConfirm, confirmLabel, confirmDisabled, targetLabel }) {
  const panel = useRef(null);
  const drag = useRef(null);
  const [leftDock, setLeftDock] = useState(false);
  const [collapsed, setCollapsed] = useState(false);
  const [position, setPosition] = useState(null);
  useEffect(() => {
    const previous = document.activeElement;
    panel.current.focus({ preventScroll: true });
    return () => { if (previous?.isConnected) previous.focus({ preventScroll: true }); };
  }, []);
  const start = event => {
    if (event.button !== 0 || drag.current) return;
    const rect = panel.current.getBoundingClientRect();
    drag.current = { id: event.pointerId, x: event.clientX - rect.left, y: event.clientY - rect.top };
    event.currentTarget.setPointerCapture(event.pointerId);
  };
  const move = event => {
    const grab = drag.current;
    if (grab && event.pointerId === grab.id) setPosition({ left: event.clientX - grab.x, top: event.clientY - grab.y });
  };
  const nudge = event => {
    const offset = { ArrowLeft: [-32, 0], ArrowRight: [32, 0], ArrowUp: [0, -32], ArrowDown: [0, 32] }[event.key];
    if (!offset) return;
    event.preventDefault();
    const rect = panel.current.getBoundingClientRect();
    setPosition({ left: rect.left + offset[0], top: rect.top + offset[1] });
  };
  return createPortal(<section role="dialog" tabIndex={-1} aria-label={`${targetLabel} · Jog`} ref={panel}
    className="jog-panel operator-console" data-collapsed={collapsed || undefined}
    data-left={leftDock || undefined}
    style={position ? { '--jog-x': `${position.left}px`, '--jog-y': `${position.top}px` } : undefined}
    onKeyDown={event => { if (event.key === 'Escape') onCancel(); }}>
    <header className="jog-panel__tools">
      <button type="button" className="operator-button jog-panel__handle" title="Drag or use arrow keys to move Jog"
        aria-label="Move Jog panel" onKeyDown={nudge} onPointerDown={start} onPointerMove={move}
        onLostPointerCapture={() => { drag.current = null; }}>
        <FaArrowsAlt aria-hidden="true" /> Jog
      </button>
      <Tool label={leftDock ? 'Dock Jog right' : 'Dock Jog left'} Icon={FaColumns}
        onClick={() => { setPosition(null); setLeftDock(!leftDock); }} />
      <Tool label="Reset Jog position" Icon={FaWindowRestore} onClick={() => { setPosition(null); setLeftDock(false); }} />
      <Tool label={collapsed ? 'Expand Jog' : 'Minimize Jog'} Icon={collapsed ? FaExpandAlt : FaCompressAlt}
        onClick={() => setCollapsed(!collapsed)} />
      <Tool label="Close Jog" Icon={FaTimes} onClick={onCancel} />
    </header>
    <div className="jog-panel__safety"><strong>{targetLabel}</strong>{headerAction}</div>
    <div className="jog-panel__status">{status}</div>
    <div className="jog-panel__body" hidden={collapsed}>{message}</div>
    {!collapsed && onConfirm && <ActionButton pendingLabel="Sending…" type="button" className="operator-button operator-button--primary"
      disabled={confirmDisabled} onClick={onConfirm}>{confirmLabel}</ActionButton>}
  </section>, document.fullscreenElement || document.body);
}
