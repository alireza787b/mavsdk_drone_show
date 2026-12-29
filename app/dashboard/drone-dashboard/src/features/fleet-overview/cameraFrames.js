const identityFields = ['instance_id', 'runtime_id', 'stream_id', 'stream_epoch', 'source_epoch'];
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
export const maxAgeMs = 1000;

export function cameraChallenge() {
  const bytes = window.crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
}

export function validBinding(message, expected) {
  return message?.type === 'camera-bound'
    && identityFields.every(key => typeof message[key] === 'string' && uuid.test(message[key])
      && (!expected || expected[key] === message[key]));
}

export function validCapture(p, source, capture) {
  return identityFields.every(key => p?.[key] === source[key])
    && typeof p.capture_id === 'string' && p.capture_id.length > 0 && p.capture_id.length <= 80 && p.capture_id !== capture
    && Number.isFinite(p.capture_age_ms) && p.capture_age_ms >= 0 && p.capture_age_ms < 60000
    && Number.isSafeInteger(p.encoded_width) && p.encoded_width > 0
    && Number.isSafeInteger(p.encoded_height) && p.encoded_height > 0
    && p.encoded_width * p.encoded_height <= 16777216;
}

// Never display raw peer errors or infer a credential failure from a generic close code.
export function cameraFailure(event) {
  if (document.hidden) return 'paused';
  if (event?.code === 1008 && ['Camera access changed', 'Camera access requires review'].includes(event.reason)) return 'access';
  if (event?.code === 1013 && event.reason === 'Camera has no live source') return 'offline';
  return 'unavailable';
}
