import { useLayoutEffect } from 'react';

let locks = 0;
let restore;

export default function useDialogScrollLock(open) {
  useLayoutEffect(() => {
    if (!open) return undefined;
    if (locks++ === 0) {
      const { body, documentElement } = document;
      const { overflow, paddingInlineEnd } = body.style;
      const before = documentElement.clientWidth;
      const padding = parseFloat(getComputedStyle(body).paddingInlineEnd) || 0;
      body.style.overflow = 'hidden';
      // Overlay scrollbars and browsers with a stable gutter need no compensation.
      const shift = documentElement.clientWidth - before;
      if (shift > 0) body.style.paddingInlineEnd = `${padding + shift}px`;
      restore = () => Object.assign(body.style, { overflow, paddingInlineEnd });
    }
    return () => { if (--locks === 0) restore(); };
  }, [open]);
}
