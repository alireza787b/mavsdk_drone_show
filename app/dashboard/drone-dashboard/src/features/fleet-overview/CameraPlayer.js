import React, { useEffect, useRef, useState } from 'react';
import { FaRedo, FaTimes, FaVideo } from 'react-icons/fa';
import { startCameraPreview } from './cameraPreview';
import './CameraPlayer.css';

export function CameraButton({ hwId, onOpen }) {
  const label = 'View camera on H' + hwId;
  return <button type="button" className="fleet-camera-open" aria-label={label} title={label}
    onClick={() => onOpen(hwId)}><FaVideo aria-hidden="true" /></button>;
}

export default function CameraPlayer({ hwId, mode, onClose }) {
  const canvas = useRef(null);
  const close = useRef(null);
  const [state, setState] = useState('waiting');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const opener = document.activeElement;
    close.current.focus({ preventScroll: true });
    return () => { if (opener?.isConnected) opener.focus({ preventScroll: true }); };
  }, []);
  useEffect(() => startCameraPreview(hwId, canvas.current, setState), [hwId, attempt]);

  return <section className="fleet-camera-player" aria-label={'Camera on H' + hwId}
    onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); onClose(); } }}>
    <header>
      <strong>H{hwId} · {mode.toUpperCase()}</strong>
      <span role="status">{state === 'unavailable' ? 'Unavailable' : state === 'drawn' ? 'View only' : 'Waiting…'}</span>
      {state === 'unavailable' && <button type="button" onClick={() => {
        setState('waiting');
        setAttempt(n => n + 1);
        close.current.focus({ preventScroll: true });
      }}><FaRedo aria-hidden="true" /> Retry</button>}
      <button type="button" ref={close} aria-label="Close camera" title="Close camera" onClick={onClose}><FaTimes aria-hidden="true" /></button>
    </header>
    <canvas ref={canvas} aria-label={'Camera image from H' + hwId} role="img" />
  </section>;
}
