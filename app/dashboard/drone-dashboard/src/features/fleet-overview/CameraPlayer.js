import React, { useEffect, useRef, useState } from 'react';
import { FaArrowsAlt, FaExternalLinkAlt, FaRedo, FaRegWindowRestore, FaTimes, FaVideo } from 'react-icons/fa';
import { startCameraPreview } from './cameraPreview';
import './CameraPlayer.css';

const docked = { x: 0, y: 0 };
const nudge = { ArrowLeft: [-24, 0], ArrowRight: [24, 0], ArrowUp: [0, -24], ArrowDown: [0, 24] };

export function CameraButton({ hwId, onOpen }) {
  const label = 'View camera on H' + hwId;
  return <button type="button" className="fleet-camera-open" aria-label={label} title={label}
    onClick={() => onOpen(hwId)}><FaVideo aria-hidden="true" /></button>;
}

export default function CameraPlayer({ hwId, mode, onClose }) {
  const canvas = useRef(null);
  const close = useRef(null);
  const player = useRef(null);
  const grip = useRef(null);
  const drag = useRef(null);
  const openLabel = 'Open PixEagle for H' + hwId + ' in new tab';
  const [state, setState] = useState('waiting');
  const [sourceKind, setSourceKind] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [offset, setOffset] = useState(docked);
  const moved = offset.x !== 0 || offset.y !== 0;
  useEffect(() => {
    const opener = document.activeElement;
    close.current.focus({ preventScroll: true });
    return () => { if (opener?.isConnected) opener.focus({ preventScroll: true }); };
  }, []);
  useEffect(() => startCameraPreview(hwId, canvas.current, setState, setSourceKind), [hwId, attempt]);
  const setPosition = (x, y) => {
    const frame = player.current.getBoundingClientRect();
    const workspace = player.current.closest('.fleet-overview').querySelector('.fleet-surface').getBoundingClientRect();
    const minX = Math.min(0, workspace.left - frame.left + offset.x);
    const minY = Math.min(0, Math.max(0, workspace.top) - frame.top + offset.y);
    setOffset({ x: Math.min(0, Math.max(minX, x)), y: Math.min(0, Math.max(minY, y)) });
  };
  useEffect(() => {
    const reset = () => { drag.current = null; setOffset(docked); };
    const surface = player.current.closest('.fleet-overview').querySelector('.fleet-surface');
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(reset);
    observer?.observe(surface);
    observer?.observe(player.current);
    window.addEventListener('resize', reset);
    return () => { observer?.disconnect(); window.removeEventListener('resize', reset); };
  }, []);

  return <section ref={player} className="fleet-camera-player" aria-label={'Camera on H' + hwId}
    style={{ '--camera-offset-x': `${offset.x}px`, '--camera-offset-y': `${offset.y}px` }}
    onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); onClose(); } }}>
    <header>
      <button type="button" className="fleet-camera-position fleet-camera-grip" ref={grip}
        aria-label="Move camera preview" title="Drag or use arrow keys to move the camera preview"
        onKeyDown={event => {
          const direction = nudge[event.key];
          if (!direction) return;
          event.preventDefault();
          setPosition(offset.x + direction[0], offset.y + direction[1]);
        }}
        onPointerDown={event => {
          if (!event.isPrimary || event.button !== 0) return;
          drag.current = { id: event.pointerId, x: event.clientX - offset.x, y: event.clientY - offset.y };
          event.currentTarget.setPointerCapture(event.pointerId);
        }}
        onPointerMove={event => {
          if (drag.current?.id !== event.pointerId) return;
          setPosition(event.clientX - drag.current.x, event.clientY - drag.current.y);
        }}
        onLostPointerCapture={() => { drag.current = null; }}><FaArrowsAlt aria-hidden="true" /></button>
      <strong>H{hwId} · {mode.toUpperCase()}</strong>
      <span role="status">{state === 'unavailable' ? 'Unavailable' : state === 'drawn' ? 'View only' : 'Waiting…'}</span>
      {sourceKind === 'recording' && <span className="fleet-camera-recording">Recording</span>}
      {state === 'unavailable' && <button type="button" onClick={() => {
        setState('waiting');
        setSourceKind(null);
        setAttempt(n => n + 1);
        close.current.focus({ preventScroll: true });
      }}><FaRedo aria-hidden="true" /> Retry</button>}
      {moved && <button type="button" className="fleet-camera-position" aria-label="Dock camera preview" title="Dock camera preview"
        onClick={() => { setOffset(docked); grip.current.focus({ preventScroll: true }); }}><FaRegWindowRestore aria-hidden="true" /></button>}
      <a href={'/api/v1/fleet/camera/' + encodeURIComponent(hwId) + '/open'} target="_blank"
        rel="noopener noreferrer" aria-label={openLabel} title={openLabel}><FaExternalLinkAlt aria-hidden="true" /></a>
      <button type="button" ref={close} aria-label="Close camera" title="Close camera" onClick={onClose}><FaTimes aria-hidden="true" /></button>
    </header>
    <canvas ref={canvas} aria-label={'Camera image from H' + hwId} role="img" />
  </section>;
}
