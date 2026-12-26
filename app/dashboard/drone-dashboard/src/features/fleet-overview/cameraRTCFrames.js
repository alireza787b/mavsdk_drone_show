import { cameraChallenge, maxAgeMs, validCapture } from './cameraFrames';

function remember(map, key, value) {
  map.set(key, value);
  if (map.size > 32) map.delete(map.keys().next().value);
}

function uint32(value) {
  return Number.isInteger(value) && value >= 0 && value <= 0xffffffff;
}

// Media and provenance travel separately. Keep at most one undisplayed image
// so late metadata can never be applied to a different frame of a moving video.
export function cameraRTCFrames(source, video, canvas, context, report, fail) {
  const tokens = new Map(), frames = new Map();
  const scratch = document.createElement('canvas');
  const start = performance.now();
  let callback, expires, snapshot, epoch, ssrc, capture, presentedAt, age;
  let closed = false, sequence = 0, presented = 0, latestDeadline = 0;
  const clear = () => context.clearRect(0, 0, canvas.width, canvas.height);

  function challenge() {
    const token = cameraChallenge();
    const now = performance.now();
    remember(tokens, token, now);
    const presentation = { version: 1, epoch: '1', elapsed_ms: Math.floor(now - start),
      verified_frames: presented, presented_frames: presented };
    if (presented) {
      presentation.last_presented_age_bound_ms = age;
      presentation.since_last_presentation_ms = Math.floor(now - presentedAt);
    }
    return { token, presentation };
  }

  function draw(timestamp, image, width, height, sender) {
    const metadata = frames.get(timestamp);
    if (!metadata) return;
    const { deadline, encoded_width, encoded_height } = metadata;
    frames.set(timestamp, null);
    if (sender !== ssrc || width !== encoded_width || height !== encoded_height) return fail();
    if (document.hidden || performance.now() >= deadline) return;
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    context.drawImage(image, 0, 0);
    const now = performance.now();
    if (now >= deadline) { clear(); return; }
    presented++;
    presentedAt = now;
    age = maxAgeMs + now - deadline;
    clearTimeout(expires);
    expires = setTimeout(() => { clear(); report('waiting'); }, deadline - now);
    report('drawn');
  }

  function metadata(data) {
    const { rtp_timestamp: timestamp, context: p, provider_epoch } = data;
    if (!uint32(timestamp) || !uint32(data.ssrc) || typeof provider_epoch !== 'string'
        || !/^[a-f0-9]{32}$/.test(provider_epoch) || (epoch && (epoch !== provider_epoch || ssrc !== data.ssrc))
        || !validCapture(p, source, capture) || p.capture_state !== 'fresh' || !tokens.has(p.age_bound_token)
        || typeof p.frame_id !== 'string' || !/^[1-9]\d*$/.test(p.frame_id)
        || !Number.isSafeInteger(Number(p.frame_id)) || Number(p.frame_id) <= sequence || frames.has(timestamp)) return fail();
    sequence = Number(p.frame_id);
    capture = p.capture_id;
    epoch = provider_epoch;
    ssrc = data.ssrc;
    const deadline = tokens.get(p.age_bound_token) + maxAgeMs - p.capture_age_ms;
    latestDeadline = deadline;
    remember(frames, timestamp, { ...p, deadline });
    if (snapshot?.timestamp === timestamp) {
      draw(timestamp, scratch, scratch.width, scratch.height, snapshot.sender);
      snapshot = null;
    }
  }

  function watch(receiver) {
    const frame = (_, { rtpTimestamp, width, height }) => {
      if (closed) return;
      try {
        const senders = receiver.getSynchronizationSources();
        if (document.hidden || senders.length > 1 || width !== video.videoWidth || height !== video.videoHeight
            || width * height > 16777216) return fail();
        callback = video.requestVideoFrameCallback(frame);
        snapshot = null;
        if (!uint32(rtpTimestamp) || !senders.length) return;
        const sender = senders[0].source;
        if (ssrc !== undefined && sender !== ssrc) return fail();
        if (frames.has(rtpTimestamp)) return draw(rtpTimestamp, video, width, height, sender);
        if (scratch.width !== width) scratch.width = width;
        if (scratch.height !== height) scratch.height = height;
        scratch.getContext('2d').drawImage(video, 0, 0);
        snapshot = { timestamp: rtpTimestamp, sender };
      } catch {
        fail();
      }
    };
    callback = video.requestVideoFrameCallback(frame);
  }

  function close() {
    closed = true;
    clearTimeout(expires);
    if (callback !== undefined) video.cancelVideoFrameCallback(callback);
    scratch.width = 0;
    clear();
  }
  return { challenge, metadata, watch, close, live: () => presented > 0, freshCapture: () => performance.now() < latestDeadline };
}
