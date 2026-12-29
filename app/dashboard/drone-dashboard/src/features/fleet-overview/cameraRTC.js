import { cameraFailure, validBinding } from './cameraFrames';
import { cameraRTCFrames } from './cameraRTCFrames';

function selectCodec(codecs, available) {
  for (const name of available) {
    const codec = codecs.find(c => name === 'vp8' ? c.mimeType.toLowerCase() === 'video/vp8'
      : c.mimeType.toLowerCase() === 'video/h264'
        && /(?:^|;)packetization-mode=1(?:;|$)/i.test(c.sdpFmtpLine)
        && /(?:^|;)profile-level-id=42e01f(?:;|$)/i.test(c.sdpFmtpLine));
    if (codec) return codec;
  }
}

export function startCameraRTC(url, canvas, context, report, startJPEG) {
  const video = document.createElement('video');
  const codecs = window.RTCRtpReceiver?.getCapabilities?.('video')?.codecs;
  if (!window.RTCPeerConnection || !window.MediaStream || !codecs?.length
      || !video.requestVideoFrameCallback || !video.cancelVideoFrameCallback) return startJPEG();

  let socket, source, pc, track, frames, interval, timeout;
  let offered = false, answering = false, answered = false, switching = false, closed = false;
  const candidates = [];
  const active = () => !closed && !switching;
  const send = (type, payload) => socket.send(JSON.stringify({ type, payload }));
  function arm(action, ms) {
    clearTimeout(timeout);
    timeout = setTimeout(action, ms);
  }
  function stopMedia() {
    clearInterval(interval);
    frames?.close();
    if (track) {
      track.onunmute = track.onended = null;
      track.stop();
      video.pause();
      video.srcObject = null;
    }
    pc?.close();
  }
  function stop() {
    if (closed) return;
    closed = true;
    clearTimeout(timeout);
    document.removeEventListener('visibilitychange', hide);
    window.removeEventListener('pagehide', fail);
    if (!switching) stopMedia();
    socket?.close();
  }
  function fail(event) {
    if (closed) return;
    stop();
    report(cameraFailure(event));
  }
  function hide() { if (document.hidden) fail(); }

  // The station rechecks access and releases its upstream before granting a
  // switch with 1013. A silent socket loss never authorizes another transport.
  function requestJPEG() {
    if (!active()) return;
    if (!source || document.hidden || socket.readyState !== 1
        || (frames?.live() && !frames.freshCapture())) return fail();
    switching = true;
    stopMedia();
    report('waiting');
    arm(fail, 5000);
    send('rtc-fallback', {});
  }
  function challenge() {
    if (!active()) return;
    if (document.hidden || socket.readyState !== 1 || socket.bufferedAmount > 20480) return fail();
    send('frame-challenge', frames.challenge());
  }

  async function offer(binding) {
    const available = binding?.rtc_codecs;
    if (!validBinding(binding) || !Array.isArray(available) || available.length > 2
        || !available.every(name => name === 'vp8' || name === 'h264')) return fail();
    source = binding;
    // An empty capability list is followed immediately by the station's close.
    if (!available.length) return;
    const codec = selectCodec(codecs, available);
    if (!codec) return requestJPEG();
    frames = cameraRTCFrames(source, video, canvas, context, state => {
      if (state === 'drawn') arm(requestJPEG, 2300);
      report(state, source);
    }, fail);
    pc = new window.RTCPeerConnection({ iceServers: [] });
    const tx = pc.addTransceiver('video', { direction: 'recvonly' });
    if (!tx.setCodecPreferences || !tx.receiver.getSynchronizationSources) return requestJPEG();
    tx.setCodecPreferences([codec]);
    pc.onconnectionstatechange = () => {
      if (active() && !frames.live() && pc.connectionState === 'failed') requestJPEG();
    };
    pc.ontrack = event => {
      if (!active()) return;
      if (track || event.transceiver !== tx || event.track.kind !== 'video') return fail();
      track = event.track;
      track.onended = fail;
      track.onunmute = async () => {
        if (!active()) return;
        track.onunmute = null;
        video.muted = video.playsInline = true;
        video.srcObject = new window.MediaStream([track]);
        try {
          await video.play();
          if (active()) frames.watch(tx.receiver);
        } catch { requestJPEG(); }
      };
      if (!track.muted) track.onunmute();
    };
    const description = await pc.createOffer();
    if (!active()) return;
    await pc.setLocalDescription(description);
    if (!active()) return;
    const sdp = description.sdp.split(/\r?\n/)
      .filter(line => !/^a=(candidate:|remote-candidates:|end-of-candidates)/i.test(line)).join('\r\n');
    offered = true;
    send('offer', { type: 'offer', sdp });
    interval = setInterval(challenge, 100);
  }

  async function signal({ data }) {
    if (!active()) return;
    try {
      if (document.hidden || typeof data !== 'string' || data.length > 20480) return fail();
      const message = JSON.parse(data);
      if (!source) return await offer(message);
      const { type, payload } = message;
      if (!offered || !payload) return fail();
      if (type === 'answer' && !answering) {
        const lines = payload.sdp.split(/\r?\n/);
        if (payload.type !== 'answer' || lines.filter(line => line.startsWith('m=')).length !== 1
            || !lines.some(line => /^m=video \d+ UDP\/TLS\/RTP\/SAVPF \d+$/.test(line))
            || !lines.includes('a=sendonly')) return fail();
        answering = true;
        await pc.setRemoteDescription(payload);
        if (!active()) return;
        answered = true;
        arm(requestJPEG, 2200);
        for (const candidate of candidates) {
          if (!active()) return;
          await pc.addIceCandidate(candidate);
        }
      } else if (type === 'ice-candidate') {
        if (payload.sdpMLineIndex !== 0 || !/^candidate:\S+ 1 UDP \d+ \S+ \d+ typ host( |$)/i.test(payload.candidate)) return fail();
        if (answered) await pc.addIceCandidate(payload);
        else if (candidates.length < 16) candidates.push(payload);
        else fail();
      } else if (type === 'frame-context' && answering) {
        frames.metadata(payload);
      } else fail();
    } catch { fail(); }
  }

  try {
    socket = new WebSocket(url);
    socket.onmessage = signal;
    socket.onerror = fail;
    socket.onclose = ({ code, reason }) => {
      if (closed) return;
      if (code !== 1013 || !source || document.hidden || reason === 'Camera has no live source') return fail({ code, reason });
      if (frames?.live() && (!switching || reason !== 'Switch to adaptive JPEG' || !frames.freshCapture())) return fail();
      stop();
      startJPEG(source);
    };
    document.addEventListener('visibilitychange', hide);
    window.addEventListener('pagehide', fail);
    arm(fail, 5000);
  } catch { fail(); }
  return stop;
}
