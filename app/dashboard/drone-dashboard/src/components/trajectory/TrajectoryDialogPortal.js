import useDialogScrollLock from '../../hooks/useDialogScrollLock';
import React, { useEffect } from 'react';
import { createPortal } from 'react-dom';
import '../../styles/TrajectoryDialogPortal.css';

// Map controls and transformed workspace ancestors must never cover a dialog.
// One body-level host owns stacking and background scrolling for every editor
// dialog; each child retains its existing fields and action semantics.
export default function TrajectoryDialogPortal({ children }) {
  useDialogScrollLock(true);
  useEffect(() => {
    const previousFocus = document.activeElement;
    return () => {
      if (previousFocus?.isConnected) previousFocus.focus?.({ preventScroll: true });
    };
  }, []);

  return createPortal(<div className="trajectory-dialog-host">{children}</div>, document.body);
}
