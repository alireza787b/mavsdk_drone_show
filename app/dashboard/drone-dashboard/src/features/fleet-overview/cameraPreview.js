import { buildGcsWebSocketUrl } from '../../services/gcsApiService';

const identityFields = ['instance_id', 'runtime_id', 'stream_id', 'stream_epoch', 'source_epoch'];
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
const maxAgeMs = 1000;
const maxPictureBytes = 4 * 1024 * 1024;

function validFrame(data, source, challenge, sequence, capture) {
  const p = data?.provenance;
  return data?.type === 'frame' && Number.isSafeInteger(data.frame_id) && data.frame_id > sequence
    && data.delivery_token === challenge && Number.isSafeInteger(data.size) && data.size >= 4 && data.size <= maxPictureBytes
    && identityFields.every(key => p?.[key] === source[key])
    && typeof p.capture_id === 'string' && p.capture_id.length > 0 && p.capture_id.length <= 80 && p.capture_id !== capture
    && Number.isFinite(p.capture_age_ms) && p.capture_age_ms >= 0 && p.capture_age_ms < 60000
    && Number.isSafeInteger(p.encoded_width) && p.encoded_width > 0
    && Number.isSafeInteger(p.encoded_height) && p.encoded_height > 0
    && p.encoded_width * p.encoded_height <= 16777216;
}

// A token covers exactly one metadata/JPEG pair, including its decode and draw.
export function startCameraPreview(hwId, canvas, report) {
  const url = buildGcsWebSocketUrl('/ws/camera/' + hwId);
  const context = canvas.getContext('2d');
  if (window.location.protocol !== 'https:' || !/^[1-9]\d*$/.test(hwId)
      || url !== 'wss://' + window.location.host + '/ws/camera/' + hwId
      || !context || !window.crypto?.getRandomValues || !window.createImageBitmap || document.hidden) {
    report('unavailable');
    return undefined;
  }
  let socket, source, pending, challenge, sentAt, capture, expires, watchdog;
  let closed = false, decoding = false, sequence = 0;
  const clear = () => context.clearRect(0, 0, canvas.width, canvas.height);
  const stop = () => {
    if (closed) return;
    closed = true;
    clearTimeout(expires);
    clearTimeout(watchdog);
    clear();
    document.removeEventListener('visibilitychange', hide);
    window.removeEventListener('pagehide', fail);
    socket?.close();
  };
  function fail() {
    if (closed) return;
    stop();
    report('unavailable');
  }
  function hide() { if (document.hidden) fail(); }
  function armTimeout() {
    clearTimeout(watchdog);
    watchdog = setTimeout(fail, 5000);
  }
  function send(message) {
    const bytes = window.crypto.getRandomValues(new Uint8Array(16));
    challenge = Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
    sentAt = performance.now();
    socket.send(JSON.stringify({ ...message, delivery_token: challenge }));
  }
  async function present(frame, bytes) {
    const p = frame.provenance;
    // The local challenge clock includes upstream transit and all browser work.
    const deadline = sentAt + maxAgeMs - p.capture_age_ms;
    if (performance.now() > deadline) return 'superseded';
    let bitmap;
    try {
      bitmap = await window.createImageBitmap(new Blob([bytes], { type: 'image/jpeg' }));
      if (closed || document.hidden || performance.now() > deadline) return 'superseded';
      if (bitmap.width !== p.encoded_width || bitmap.height !== p.encoded_height) return 'decode_failed';
      if (canvas.width !== bitmap.width) canvas.width = bitmap.width;
      if (canvas.height !== bitmap.height) canvas.height = bitmap.height;
      context.drawImage(bitmap, 0, 0);
      const remaining = deadline - performance.now();
      if (remaining < 0) { clear(); return 'superseded'; }
      clearTimeout(expires);
      expires = setTimeout(() => { clear(); report('waiting'); }, remaining);
      armTimeout();
      report('drawn');
      return 'drawn';
    } catch {
      return 'decode_failed';
    } finally {
      bitmap?.close();
    }
  }

  try {
    socket = new WebSocket(url);
    socket.binaryType = 'arraybuffer';
    socket.onclose = socket.onerror = fail;
    socket.onmessage = async ({ data }) => {
      if (closed) return;
      try {
        if (document.hidden || decoding) return fail();
        if (typeof data === 'string') {
          if (pending || data.length > 8192) return fail();
          const message = JSON.parse(data);
          if (!source) {
            if (message?.type !== 'camera-bound'
                || !identityFields.every(key => typeof message[key] === 'string' && uuid.test(message[key]))) return fail();
            source = message;
            send({ type: 'stream_capabilities' });
          } else {
            if (!validFrame(message, source, challenge, sequence, capture)) return fail();
            pending = message;
          }
          return;
        }
        if (!pending || !(data instanceof ArrayBuffer) || data.byteLength !== pending.size) return fail();
        const bytes = new Uint8Array(data);
        if (bytes[0] !== 255 || bytes[1] !== 216 || bytes.at(-2) !== 255 || bytes.at(-1) !== 217) return fail();
        const received = performance.now();
        decoding = true;
        sequence = pending.frame_id;
        capture = pending.provenance.capture_id;
        const status = await present(pending, bytes);
        if (closed) return;
        pending = null;
        decoding = false;
        send({ type: 'frame_ack', frame_id: sequence, presentation_status: status,
          presentation_delay_ms: Math.min(10000, Math.max(0, performance.now() - received)),
          dropped_frames: status === 'drawn' ? 0 : 1 });
      } catch {
        fail();
      }
    };
    document.addEventListener('visibilitychange', hide);
    window.addEventListener('pagehide', fail);
    armTimeout();
  } catch {
    fail();
  }
  return stop;
}
