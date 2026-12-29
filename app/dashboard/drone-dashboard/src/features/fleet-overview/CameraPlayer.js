import React, { useEffect, useRef, useState } from 'react';
import { FaArrowsAlt, FaExternalLinkAlt, FaRedo, FaRegWindowRestore, FaTimes, FaVideo, FaVideoSlash } from 'react-icons/fa';
import { Link } from 'react-router-dom';
import { cameraSetupPath, cameraState } from '../cameraStatus';
import { startCameraPreview } from './cameraPreview';
import './CameraPlayer.css';

const docked = { x: 0, y: 0 };
const nudge = { ArrowLeft: [-24, 0], ArrowRight: [24, 0], ArrowUp: [0, -24], ArrowDown: [0, 24] };

const unavailable = {
  offline: 'Camera offline',
  unknown: 'Camera status unavailable',
  setup: 'Set up camera',
  review: 'Check camera access',
};

export function CameraButton({ item, onOpen }) {
  const hwId = item.id;
  const state = cameraState(item);
  if (!state) return null;
  if (state !== 'ready') {
    const help = unavailable[state] + ' on H' + hwId + ' in Fleet Ops';
    return <Link className="fleet-camera-open" aria-label={help} title={help} to={cameraSetupPath(hwId)}>
      <FaVideoSlash aria-hidden="true" /><small>{state === 'setup' ? 'Set up' : 'Check'}</small>
    </Link>;
  }
  const label = 'View camera on H' + hwId;
  return <button type="button" className="fleet-camera-open" aria-label={label} title={label}
    onClick={() => onOpen(hwId)}><FaVideo aria-hidden="true" /></button>;
}

const messages = {
  waiting: 'Connecting…', stale: 'Stale frame · Waiting for video…', retry: 'Ready to retry',
  paused: 'Preview paused while away', access: 'Check camera access',
  offline: 'Camera offline', unavailable: 'Preview unavailable',
  WebRTC: 'WebRTC', JPEG: 'Adaptive JPEG',
};

export default function CameraPlayer({ request, name, mode, availability, onClose }) {
  const hwId = request.id;
  const retryButton = useRef(null);
  const canvas = useRef(null);
  const close = useRef(null);
  const player = useRef(null);
  const grip = useRef(null);
  const drag = useRef(null);
  const openLabel = 'Open PixEagle for H' + hwId + ' in new tab';
  const [state, setState] = useState('waiting');
  const [sourceKind, setSourceKind] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const ready = availability === 'ready';
  const streaming = state === 'WebRTC' || state === 'JPEG';
  const picture = sourceKind === 'recording' ? 'Playback' : 'Live';
  const status = !ready ? unavailable[availability] || unavailable.unknown
    : streaming ? picture + ' · ' + messages[state] : messages[state];
  const retry = ready && ['retry', 'paused', 'access', 'offline', 'unavailable'].includes(state);
  const review = !ready || ['access', 'offline', 'unavailable'].includes(state);
  const title = name && !name.endsWith('H' + hwId) ? name + ' · H' + hwId : name || 'H' + hwId;
  const [offset, setOffset] = useState(docked);
  const moved = offset.x !== 0 || offset.y !== 0;
  useEffect(() => {
    const opener = document.activeElement;
    const workspace = player.current.closest('.fleet-overview');
    return () => {
      const target = opener?.isConnected && opener !== document.body ? opener
        : workspace?.querySelector(`[data-aircraft-id="${hwId}"] .fleet-camera-open`) || workspace?.querySelector('.fleet-view-switch [aria-pressed=true]');
      target?.focus({ preventScroll: true });
    };
  }, [hwId]);
  useEffect(() => {
    (retryButton.current || close.current).focus({ preventScroll: true });
  }, [request]);
  // Losing the grant retires this attempt. A later heartbeat must never restart it.
  const interrupted = useRef(false);
  useEffect(() => {
    if (!ready) {
      interrupted.current = true;
      setState('retry');
      setSourceKind(null);
      return;
    }
    if (interrupted.current) return;
    const report = (next, transport) => {
      if (next === 'drawn') setState(transport);
      else if (next === 'waiting') setState(previous => previous === 'waiting' ? previous : 'stale');
      else setState(next);
    };
    return startCameraPreview(hwId, canvas.current, report, setSourceKind);
  }, [hwId, attempt, ready]);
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
      <strong title={title}>{title}</strong>
      <small>{mode.toUpperCase()}</small>
      {moved && <button type="button" className="fleet-camera-position" aria-label="Dock camera preview" title="Dock camera preview"
        onClick={() => { setOffset(docked); grip.current.focus({ preventScroll: true }); }}><FaRegWindowRestore aria-hidden="true" /></button>}
      {ready && <a href={'/api/v1/fleet/camera/' + encodeURIComponent(hwId) + '/open'} target="_blank"
        rel="noopener noreferrer" aria-label={openLabel} title={openLabel}>PixEagle <FaExternalLinkAlt aria-hidden="true" /></a>}
      <button type="button" ref={close} aria-label="Close camera" title="Close camera" onClick={onClose}><FaTimes aria-hidden="true" /></button>
    </header>
    <div className="fleet-camera-status">
      <span role="status">{status}</span>
      {review && <Link to={cameraSetupPath(hwId)}>Fleet Ops</Link>}
      {retry && <button type="button" ref={retryButton} onClick={() => {
        interrupted.current = false;
        setState('waiting');
        setSourceKind(null);
        setAttempt(n => n + 1);
        close.current.focus({ preventScroll: true });
      }}><FaRedo aria-hidden="true" /> Retry</button>}
      {!review && !retry && <small>View only</small>}
    </div>
    {ready && <canvas ref={canvas} aria-label={'Camera image from H' + hwId} role="img" />}
  </section>;
}
