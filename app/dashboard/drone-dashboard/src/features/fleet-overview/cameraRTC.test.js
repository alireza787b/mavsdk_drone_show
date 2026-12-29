import { startCameraPreview } from './cameraPreview';

const identity = {
  instance_id: 'fc0428cb-332e-4884-8ad4-ff1683161f44',
  runtime_id: 'bd96c3da-4a2a-4862-aa72-0baaf4974aa4',
  stream_id: '2ced8da5-2428-4cf3-900e-beee830191fb',
  stream_epoch: '3c1ed643-14b6-49a0-beda-9bd63afad26e',
  source_epoch: '1c6f7a94-8414-46da-a21c-de96ede9023a',
};
const sdp = 'v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=rtcp-mux\r\n';
const answer = { type: 'answer', payload: { type: 'answer', sdp: sdp + 'a=sendonly\r\n' } };
const vp8 = { mimeType: 'video/VP8' };
const h264 = { mimeType: 'video/H264', sdpFmtpLine: 'level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f' };
const original = { crypto: window.crypto, socket: window.WebSocket, bitmap: window.createImageBitmap,
  peer: window.RTCPeerConnection, receiver: window.RTCRtpReceiver, stream: window.MediaStream };
let stop, report, reportSource, socket, sockets, track, tx, pc, video, canvas, image, now, frame;
const receive = data => socket.onmessage({ data: JSON.stringify(data) });
const sent = () => socket.send.mock.calls.map(([json]) => JSON.parse(json));
const bind = (rtc_codecs = ['vp8'], source = {}) => receive({ type: 'camera-bound', ...identity, rtc_codecs, ...source });
const meta = (id = 1) => ({ type: 'frame-context', payload: { provider_epoch: 'a'.repeat(32), ssrc: 44,
  rtp_timestamp: 199 + id, context: { ...identity, frame_id: String(id), capture_id: String(id),
    capture_state: 'fresh', capture_age_ms: 20, encoded_width: 640, encoded_height: 360,
    age_bound_token: sent().find(item => item.type === 'frame-challenge').payload.token } } });
const decode = (rtpTimestamp = 200) => frame(now, { rtpTimestamp, width: 640, height: 360 });
async function connect(source) {
  await bind(['vp8'], source);
  await receive(answer);
  pc.ontrack({ track, receiver: tx.receiver, transceiver: tx });
  await track.onunmute?.();
  await Promise.resolve();
  jest.advanceTimersByTime(100);
}

beforeEach(() => {
  jest.useFakeTimers();
  now = 100;
  let byte = 0;
  Object.defineProperty(window, 'crypto', { configurable: true, value: { getRandomValues: bytes => bytes.fill(++byte) } });
  jest.spyOn(performance, 'now').mockImplementation(() => now);
  jest.spyOn(window, 'location', 'get').mockReturnValue(new URL('https://station.example:5030'));
  sockets = [];
  window.WebSocket = jest.fn(() => {
    const ws = { readyState: 1, send: jest.fn(), close: jest.fn() };
    sockets.push(ws);
    return ws;
  });
  window.createImageBitmap = jest.fn();
  track = { kind: 'video', muted: true, stop: jest.fn() };
  tx = { setCodecPreferences: jest.fn(), receiver: { getSynchronizationSources: () => [{ source: 44 }] } };
  pc = { addTransceiver: jest.fn(() => tx), createOffer: jest.fn().mockResolvedValue({
    type: 'offer', sdp: sdp + 'a=recvonly\r\na=candidate:browser-address\r\na=end-of-candidates\r\n',
  }), setLocalDescription: jest.fn(), setRemoteDescription: jest.fn(), addIceCandidate: jest.fn(), close: jest.fn() };
  window.RTCPeerConnection = jest.fn(() => pc);
  window.RTCRtpReceiver = { getCapabilities: () => ({ codecs: [h264, { mimeType: 'video/rtx' }, vp8] }) };
  window.MediaStream = jest.fn();
  video = { videoWidth: 640, videoHeight: 360, play: jest.fn().mockResolvedValue(), pause: jest.fn(),
    requestVideoFrameCallback: jest.fn(cb => { frame = cb; return 1; }), cancelVideoFrameCallback: jest.fn() };
  image = { drawImage: jest.fn(), clearRect: jest.fn() };
  canvas = { width: 0, height: 0, getContext: () => image };
  jest.spyOn(document, 'createElement').mockImplementation(tag => tag === 'video' ? video
    : { getContext: () => ({ drawImage: jest.fn() }) });
  report = jest.fn();
  reportSource = jest.fn();
  stop = startCameraPreview('7', canvas, report, reportSource);
  socket = sockets[0];
});
afterEach(() => {
  stop?.();
  Object.defineProperty(window, 'crypto', { configurable: true, value: original.crypto });
  window.WebSocket = original.socket;
  window.createImageBitmap = original.bitmap;
  window.RTCPeerConnection = original.peer;
  window.RTCRtpReceiver = original.receiver;
  window.MediaStream = original.stream;
  jest.restoreAllMocks();
  jest.useRealTimers();
});

test.each([['vp8', vp8], ['h264', h264]])('offers only the negotiated %s, no local ICE addresses or send track', async (codec, expected) => {
  expect(window.WebSocket).toHaveBeenCalledWith('wss://station.example:5030/ws/camera/7/rtc');
  expect(window.RTCPeerConnection).not.toHaveBeenCalled();
  await bind([codec]);
  expect(window.RTCPeerConnection).toHaveBeenCalledWith({ iceServers: [] });
  expect(pc.addTransceiver).toHaveBeenCalledWith('video', { direction: 'recvonly' });
  expect(tx.setCodecPreferences).toHaveBeenCalledWith([expected]);
  expect(sent()[0]).toEqual({ type: 'offer', payload: { type: 'offer', sdp: sdp + 'a=recvonly\r\n' } });
  expect(pc.onicecandidate).toBeFalsy();
  const candidate = { candidate: 'candidate:1 1 UDP 42 192.0.2.1 5555 typ host', sdpMLineIndex: 0 };
  await receive({ type: 'ice-candidate', payload: candidate });
  expect(pc.addIceCandidate).not.toHaveBeenCalled();
  await receive(answer);
  expect(pc.addIceCandidate).toHaveBeenCalledWith(candidate);
});

test.each(['metadata', 'video'])('renders exact RTP association with %s first and expires at challenge deadline', async first => {
  await connect();
  const data = meta();
  if (first === 'metadata') await receive(data);
  else decode();
  expect(image.drawImage).not.toHaveBeenCalled();
  now += 80;
  if (first === 'metadata') decode();
  else await receive(data);
  expect(image.drawImage).toHaveBeenCalledTimes(1);
  expect(report).toHaveBeenLastCalledWith('drawn', 'WebRTC');
  jest.advanceTimersByTime(100);
  expect(sent().at(-1).payload.presentation).toMatchObject({ version: 1, verified_frames: 1,
    presented_frames: 1, last_presented_age_bound_ms: 100 });
  jest.advanceTimersByTime(800);
  expect(image.clearRect).toHaveBeenCalledWith(0, 0, 640, 360);
  expect(report).toHaveBeenLastCalledWith('waiting');
});

test('mismatched RTP and stale challenge never reach the visible canvas', async () => {
  await connect();
  await receive(meta());
  decode(201);
  expect(image.drawImage).not.toHaveBeenCalled();
  now += 981;
  await receive(meta(2));
  expect(image.drawImage).not.toHaveBeenCalled();
});

test.each(['stream_epoch', 'age_bound_token', 'capture_state', 'provider_epoch', 'ssrc', 'encoded_width', 'frame_id'])(
  'rejects changed or invalid %s without fallback', async field => {
    await connect();
    await receive(meta());
    decode();
    const data = meta(2);
    if (field === 'provider_epoch') data.payload.provider_epoch = 'b'.repeat(32);
    else if (field === 'ssrc') data.payload.ssrc++;
    else if (field === 'encoded_width') data.payload.context.encoded_width++;
    else if (field === 'frame_id') data.payload.context.frame_id = '1';
    else data.payload.context[field] = 'invalid';
    await receive(data);
    decode(201);
    expect(image.drawImage).toHaveBeenCalledTimes(1);
    expect(image.clearRect).toHaveBeenCalled();
    expect(pc.close).toHaveBeenCalled();
    expect(report).toHaveBeenLastCalledWith('unavailable');
    expect(sockets).toHaveLength(1);
  });

test('unusable ICE closes the peer and waits for 1013 before starting JPEG with the same binding', async () => {
  await connect();
  jest.advanceTimersByTime(2100);
  expect(pc.close).toHaveBeenCalledTimes(1);
  expect(track.stop).toHaveBeenCalled();
  expect(sent().at(-1)).toEqual({ type: 'rtc-fallback', payload: {} });
  expect(sockets).toHaveLength(1);
  socket.onclose({ code: 1013 });
  expect(window.WebSocket).toHaveBeenLastCalledWith('wss://station.example:5030/ws/camera/7');
  socket = sockets[1];
  await receive({ type: 'camera-bound', ...identity, runtime_id: identity.source_epoch });
  expect(socket.send).not.toHaveBeenCalled();
  expect(report).toHaveBeenLastCalledWith('unavailable');
});

test.each([1008, 1006, 1000])('never downgrades on signaling closure %i', async code => {
  await connect();
  socket.onclose({ code });
  expect(sockets).toHaveLength(1);
  expect(pc.close).toHaveBeenCalled();
  expect(report).toHaveBeenLastCalledWith('unavailable');
});

test('1013 without a binding or without a post-live switch request never starts JPEG', async () => {
  socket.onclose({ code: 1013 });
  expect(sockets).toHaveLength(1);
  stop();
  stop = startCameraPreview('7', canvas, report);
  socket = sockets[1];
  await connect();
  await receive(meta());
  decode();
  socket.onclose(switchApproved);
  expect(sockets).toHaveLength(2);
  expect(report).toHaveBeenLastCalledWith('unavailable');
});

test('late offer completion cannot resume a closed player', async () => {
  const operation = bind();
  stop();
  await operation;
  expect(socket.send).not.toHaveBeenCalled();
  expect(socket.close).toHaveBeenCalled();
});

test('tab hiding closes the peer, socket and decoder and invalidates late callbacks', async () => {
  await connect();
  await receive(meta());
  jest.spyOn(document, 'hidden', 'get').mockReturnValue(true);
  document.dispatchEvent(new Event('visibilitychange'));
  decode();
  expect(pc.close).toHaveBeenCalled();
  expect(socket.close).toHaveBeenCalled();
  expect(image.drawImage).not.toHaveBeenCalled();
  expect(video.srcObject).toBeNull();
});

test('a station without direct capability grants JPEG on 1013 and pins the same camera', async () => {
  await bind([]);
  expect(socket.send).not.toHaveBeenCalled();
  socket.onclose({ code: 1013 });
  socket = sockets[1];
  await receive({ type: 'camera-bound', ...identity });
  expect(sent()[0]).toMatchObject({ type: 'stream_capabilities' });
  expect(pc.addTransceiver).not.toHaveBeenCalled();
});

test('unsupported selected codec requests a switch and refuses revoked access', async () => {
  window.RTCRtpReceiver.getCapabilities = () => ({ codecs: [vp8] });
  stop();
  stop = startCameraPreview('7', canvas, report);
  socket = sockets[1];
  await bind(['h264']);
  expect(sent()).toEqual([{ type: 'rtc-fallback', payload: {} }]);
  socket.onclose({ code: 1008 });
  expect(sockets).toHaveLength(2);
  expect(report).toHaveBeenLastCalledWith('unavailable');
});

test('repeated RTP timestamp cannot render twice and a stale source requires retry', async () => {
  await connect();
  await receive(meta());
  decode();
  decode();
  expect(image.drawImage).toHaveBeenCalledTimes(1);
  now += 3100;
  jest.advanceTimersByTime(3100);
  expect(pc.close).toHaveBeenCalledTimes(1);
  pc.connectionState = 'failed';
  pc.onconnectionstatechange();
  expect(report).toHaveBeenLastCalledWith('unavailable');
  expect(sent().some(message => message.type === 'rtc-fallback')).toBe(false);
  expect(sockets).toHaveLength(1);
});

test('actual RTP sender must agree with the signed-in station', async () => {
  await connect();
  tx.receiver.getSynchronizationSources = () => [{ source: 46 }];
  await receive(meta());
  decode();
  expect(image.drawImage).not.toHaveBeenCalled();
  expect(report).toHaveBeenLastCalledWith('unavailable');
});

test('a reordered answer before binding cannot open another transport', async () => {
  await receive(answer);
  expect(report).toHaveBeenLastCalledWith('unavailable');
  expect(sockets).toHaveLength(1);
  expect(pc.setRemoteDescription).not.toHaveBeenCalled();
});

async function interruptVideo({ fresh = true } = {}) {
  await connect();
  await receive(meta());
  decode();
  now += 2100;
  jest.advanceTimersByTime(2100);
  expect(report).toHaveBeenLastCalledWith('waiting');
  expect(sent().some(message => message.type === 'rtc-fallback')).toBe(false);
  const next = meta(2);
  if (fresh) next.payload.context.age_bound_token = sent().at(-1).payload.token;
  await receive(next);
  now += 200;
  jest.advanceTimersByTime(200);
}

const switchApproved = { code: 1013, reason: 'Switch to adaptive JPEG' };

test('labels verified RTC frames and requires the new JPEG binding to show the label after a switch', async () => {
  await connect({ source_kind: 'recording' });
  expect(reportSource.mock.calls).toEqual([[null]]);
  await receive(meta());
  decode();
  expect(reportSource).toHaveBeenLastCalledWith('recording');
  now += 2100;
  jest.advanceTimersByTime(2100);
  expect(reportSource).toHaveBeenLastCalledWith(null);
  const next = meta(2);
  next.payload.context.age_bound_token = sent().at(-1).payload.token;
  await receive(next);
  now += 200;
  jest.advanceTimersByTime(200);
  socket.onclose(switchApproved);
  socket = sockets[1];
  await receive({ type: 'camera-bound', ...identity, source_kind: 'recording' });
  expect(reportSource).toHaveBeenLastCalledWith(null);
  window.createImageBitmap.mockResolvedValue({ width: 640, height: 360, close: jest.fn() });
  const picture = Uint8Array.from([255, 216, 255, 217]).buffer;
  await receive({ type: 'frame', frame_id: 1, size: picture.byteLength,
    delivery_token: sent().at(-1).delivery_token, provenance: { ...identity, capture_id: 'jpeg-1',
      capture_age_ms: 20, encoded_width: 640, encoded_height: 360 } });
  await socket.onmessage({ data: picture });
  expect(reportSource.mock.calls).toEqual([[null], ['recording'], [null], ['recording']]);
  stop();
  expect(reportSource).toHaveBeenLastCalledWith(null);
});

test('lost video with advancing trusted metadata can switch once after explicit station confirmation', async () => {
  await interruptVideo();
  expect(pc.close).toHaveBeenCalledTimes(1);
  expect(track.stop).toHaveBeenCalled();
  expect(image.clearRect).toHaveBeenCalled();
  expect(sockets).toHaveLength(1);
  jest.advanceTimersByTime(500);
  expect(sent().filter(message => message.type === 'rtc-fallback')).toHaveLength(1);
  socket.onclose(switchApproved);
  expect(sockets).toHaveLength(2);
  socket = sockets[1];
  await receive({ type: 'camera-bound', ...identity });
  expect(sent()[0]).toMatchObject({ type: 'stream_capabilities' });
});

test.each([{ code: 1008 }, { code: 1006 }, { code: 1013, reason: 'Direct camera delivery unavailable' }])(
  'lost video requires specific approval, rejected closure %j', async closure => {
    await interruptVideo();
    socket.onclose(closure);
    expect(sockets).toHaveLength(1);
    expect(report).toHaveBeenLastCalledWith('unavailable');
  });

test('stale capture challenge cannot authorize a post-live switch', async () => {
  await interruptVideo({ fresh: false });
  socket.onclose(switchApproved);
  expect(sent().some(message => message.type === 'rtc-fallback')).toBe(false);
  expect(sockets).toHaveLength(1);
  expect(report).toHaveBeenLastCalledWith('unavailable');
});

test('a late approval after the capture expires cannot resume playback', async () => {
  await interruptVideo();
  now += 1000;
  socket.onclose(switchApproved);
  expect(sockets).toHaveLength(1);
  expect(report).toHaveBeenLastCalledWith('unavailable');
});

test('changing the camera binding during a post-live switch blocks JPEG before its first challenge', async () => {
  await interruptVideo();
  socket.onclose(switchApproved);
  socket = sockets[1];
  await receive({ type: 'camera-bound', ...identity, source_epoch: identity.instance_id });
  expect(socket.send).not.toHaveBeenCalled();
  expect(report).toHaveBeenLastCalledWith('unavailable');
});

test.each([
  [1008, 'Camera access changed', 'access'],
  [1013, 'Camera has no live source', 'offline'],
  [1008, 'untrusted text', 'unavailable'],
])('offers bounded recovery for %s %s', (code, reason, state) => {
  socket.onclose({ code, reason });
  expect(report).toHaveBeenLastCalledWith(state);
  expect(window.WebSocket).toHaveBeenCalledTimes(1);
});
