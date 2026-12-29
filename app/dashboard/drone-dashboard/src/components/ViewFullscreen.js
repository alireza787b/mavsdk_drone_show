import React, { useEffect, useState } from 'react';
import { FaCompress, FaExpand } from 'react-icons/fa';

export default function ViewFullscreen({ container }) {
  const [active, setActive] = useState(false);
  useEffect(() => {
    const update = () => setActive(document.fullscreenElement === container.current);
    document.addEventListener('fullscreenchange', update);
    return () => document.removeEventListener('fullscreenchange', update);
  }, [container]);
  useEffect(() => {
    if (!active) return undefined;
    const escape = event => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (document.fullscreenElement === container.current) {
        document.exitFullscreen().catch(() => {});
      } else {
        container.current?.classList.remove('view-fullscreen');
        setActive(false);
      }
    };
    document.addEventListener('keydown', escape);
    return () => document.removeEventListener('keydown', escape);
  }, [active, container]);
  const toggle = async () => {
    if (document.fullscreenElement) return document.exitFullscreen();
    if (container.current.requestFullscreen) {
      try { await container.current.requestFullscreen(); return; } catch (_) { /* Embedded browser. */ }
    }
    container.current.classList.toggle('view-fullscreen', !active);
    setActive(!active);
  };
  const label = active ? 'Exit fullscreen' : 'Fullscreen';
  return <button type="button" aria-label={label} title={label} onClick={toggle}>
    {active ? <FaCompress aria-hidden="true" /> : <FaExpand aria-hidden="true" />}
  </button>;
}
