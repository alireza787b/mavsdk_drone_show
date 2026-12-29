import React, { useEffect, useRef, useState } from 'react';
import PrecisionMoveDialog from '../../components/PrecisionMoveDialog';
import { ConfirmDialog } from '../../components/ui';
import useJogCommand from '../../hooks/useJogCommand';

export default function FleetMoveControl({ targetId, targetLabel, owner, runtimeMode, operatorId = '', onClose }) {
  const [scope] = useState(() => ({ id: String(targetId || ''), label: targetLabel || `Aircraft ${targetId}`,
    mode: runtimeMode, operatorId }));
  const current = useRef(null);
  current.current = { id: String(targetId || ''), mode: runtimeMode, operatorId };
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const matchesScope = () => mounted.current && scope.id && current.current.id === scope.id
    && current.current.mode === scope.mode && current.current.operatorId === scope.operatorId;
  const store = `fleet-move:${scope.id}`;
  const { move, hold } = useJogCommand({ moveStore: store, holdStore: store, id: scope.id, runtimeMode, operatorId, owner });
  const close = () => { mounted.current = false; onClose(); };
  const submit = async (command, options = {}) => {
    if (!matchesScope() || hold.pending || move.pending) return false;
    const accepted = await move.submit(command);
    if (accepted && matchesScope() && options.closeOnSuccess !== false) close();
    return Boolean(accepted && matchesScope());
  };
  if (!matchesScope() || !move.enabled || !hold.enabled) {
    return <ConfirmDialog open appearance="console" title="Precision Move status"
      onCancel={close} cancelLabel="Close" confirmLabel="Back to move" confirmDisabled onConfirm={() => {}}
      message={<div><strong>{scope.label} · H{scope.id}</strong>
        <p role="alert">{move.error || hold.error || 'Aircraft or runtime context unavailable or changed. Close and inspect again.'}</p>
      </div>} />;
  }
  return <PrecisionMoveDialog isOpen targetHwId={scope.id} targetLabel={scope.label} targetDescriptor={`Aircraft H${scope.id}`}
    targetCount={1} scopeLocked jog={{ move, hold }} onClose={close} onEditTargetScope={() => {}}
    onSubmit={submit} onSubmitHold={data => matchesScope() && hold.submit(data)} />;
}
