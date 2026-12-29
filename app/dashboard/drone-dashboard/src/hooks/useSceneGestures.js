import { useEffect, useRef } from 'react';

function measure(pointers) {
  const [first, second = first] = pointers.values();
  return { x: (first.x + second.x) / 2, y: (first.y + second.y) / 2,
    span: Math.hypot(first.x - second.x, first.y - second.y) };
}

export default function useSceneGestures(surface, adjust, fit) {
  const pointers = useRef(new Map());
  const moved = useRef(false);
  const latest = useRef(adjust);
  latest.current = adjust;
  useEffect(() => {
    const element = surface.current;
    const wheel = event => {
      event.preventDefault();
      latest.current(0, 0, event.deltaY > 0 ? 0.85 : 1 / 0.85);
    };
    element.addEventListener('wheel', wheel, { passive: false });
    return () => element.removeEventListener('wheel', wheel);
  }, [surface]);
  const release = event => pointers.current.delete(event.pointerId);
  return {
    onPointerDown(event) {
      if (event.target.closest('[data-globe-aircraft]')) { moved.current = false; return; }
      const active = pointers.current;
      if (!active.size) moved.current = false;
      active.set(event.pointerId, { x: event.clientX, y: event.clientY });
      event.currentTarget.setPointerCapture?.(event.pointerId);
    },
    onPointerMove(event) {
      const active = pointers.current;
      if (!active.has(event.pointerId)) return;
      const prior = measure(active);
      active.set(event.pointerId, { x: event.clientX, y: event.clientY });
      const next = measure(active);
      const dx = next.x - prior.x, dy = next.y - prior.y;
      if (!dx && !dy && prior.span === next.span) return;
      moved.current = true;
      adjust(dx, dy, (next.span && prior.span) ? next.span / prior.span : 1,
        active.size === 1 && !event.shiftKey && !(event.buttons & 2));
    },
    onPointerCancel: release, onPointerUp: release, onLostPointerCapture: release,
    onContextMenu: event => event.preventDefault(),
    onClickCapture(event) {
      if (moved.current && event.detail) { event.stopPropagation(); moved.current = false; }
    },
    onKeyDown(event) {
      if (event.target !== event.currentTarget) return;
      const arrow = { ArrowLeft: [-24, 0], ArrowRight: [24, 0], ArrowUp: [0, -24], ArrowDown: [0, 24] }[event.key];
      if (arrow) adjust(...arrow, 1, !event.shiftKey);
      else if (['=', '+', '-'].includes(event.key)) adjust(0, 0, event.key === '-' ? 0.8 : 1.25);
      else if (event.key.toLowerCase() === 'f') fit();
      else return;
      event.preventDefault();
    },
  };
}
