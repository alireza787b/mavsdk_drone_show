import React, { useEffect, useId, useRef, useState } from 'react';
import Popper from '@mui/material/Popper';
import { FaEllipsisH } from 'react-icons/fa';

export default function SwarmOtherActions({ children }) {
  const [open, setOpen] = useState(false);
  const trigger = useRef(null);
  const panel = useRef(null);
  const id = useId();

  useEffect(() => {
    if (!open) return undefined;
    // Return controls render into this panel through portals.
    const dismiss = event => {
      if (trigger.current?.contains(event.target)) return;
      if (!panel.current?.contains(event.target) || event.target.closest('button, a')) setOpen(false);
    };
    const escape = event => {
      if (event.key !== 'Escape') return;
      setOpen(false);
      trigger.current?.focus({ preventScroll: true });
    };
    document.addEventListener('click', dismiss);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('click', dismiss);
      document.removeEventListener('keydown', escape);
    };
  }, [open]);

  return <>
    <button ref={trigger} type="button" className="operator-button operator-button--ghost swarm-ops__overflow"
      aria-label="Other actions" title="Other actions" aria-expanded={open} aria-controls={open ? id : undefined}
      onClick={() => setOpen(value => !value)}><FaEllipsisH aria-hidden="true" /></button>
    {open && <Popper open disablePortal placement="bottom-end" anchorEl={trigger.current}
      ref={panel} id={id} role="group" aria-label="Other actions" className="swarm-ops__advanced">
      {children}
    </Popper>}
  </>;
}
