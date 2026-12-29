import { startCameraPreview } from './cameraPreview';

const identity = {
  instance_id: 'fc0428cb-332e-4884-8ad4-ff1683161f44',
  runtime_id: 'bd96c3da-4a2a-4862-aa72-0baaf4974aa4',
  stream_id: '2ced8da5-2428-4cf3-900e-beee830191fb',
  stream_epoch: '3c1ed643-14b6-49a0-beda-9bd63afad26e',
  source_epoch: '1c6f7a94-8414-46da-a21c-de96ede9023a',
};
const picture = Uint8Array.from([255, 216, 255, 217]).buffer;
let socket, context, bitmap, report, reportSource, stop, now, canvas;
const original = { crypto: window.crypto, bitmap: window.createImageBitmap, socket: window.WebSocket };
const message = data => socket.onmessage({ data: typeof data === 'object' && data !== null
  && !(data instanceof ArrayBuffer) ? JSON.stringify(data) : data });
const sent = () => socket.send.mock.calls.map(([json]) => JSON.parse(json));
const bind = (source = {}) => message({ type: 'camera-bound', ...identity, ...source });
const metadata = (id = 1) => ({ type: 'frame', frame_id: id, size: picture.byteLength,
  delivery_token: sent().at(-1).delivery_token, provenance: { ...identity, capture_id: 'capture-' + id,
    capture_age_ms: 30, encoded_width: 640, encoded_height: 360 } });

beforeEach(() => {
  jest.useFakeTimers();
  now = 100;
  let byte = 0;
  Object.defineProperty(window, 'crypto', { configurable: true, value: { getRandomValues: bytes => bytes.fill(++byte) } });
  jest.spyOn(performance, 'now').mockImplementation(() => now);
  jest.spyOn(window, 'location', 'get').mockReturnValue(new URL('https://station.example:5030'));
  socket = { close: jest.fn(), send: jest.fn() };
  window.WebSocket = jest.fn(() => socket);
  bitmap = { width: 640, height: 360, close: jest.fn() };
  window.createImageBitmap = jest.fn().mockResolvedValue(bitmap);
  context = { drawImage: jest.fn(), clearRect: jest.fn() };
  canvas = { getContext: () => context, width: 0, height: 0 };
  report = jest.fn();
  reportSource = jest.fn();
  stop = startCameraPreview('7', canvas, report, reportSource);
});
afterEach(() => {
  stop?.();
  Object.defineProperty(window, 'crypto', { configurable: true, value: original.crypto });
  window.createImageBitmap = original.bitmap;
  window.WebSocket = original.socket;
  jest.restoreAllMocks();
  jest.useRealTimers();
});

test.each(Object.keys(identity))('closes before decoding a mismatched %s', key => {
  bind();
  const header = metadata();
  header.provenance[key] = '50792614-2892-4c33-9286-f16ed4c167ad';
  message(header);
  expect(socket.close).toHaveBeenCalledTimes(1);
  expect(window.createImageBitmap).not.toHaveBeenCalled();
});

test('no verified frame times out and releases the socket', () => {
  jest.advanceTimersByTime(10000);
  expect(socket.close).toHaveBeenCalledTimes(1);
  expect(report).toHaveBeenLastCalledWith('unavailable');
});

test.each([[{ source_kind: 'recording' }, 'recording'], [{}, null], [{ source_kind: 'other' }, null]])(
  'labels a drawn JPEG only from the reviewed binding %j', async (source, expected) => {
    bind(source);
    expect(reportSource.mock.calls).toEqual([[null]]);
    message({ ...metadata(), source_kind: 'recording' });
    await message(picture);
    expect(reportSource).toHaveBeenLastCalledWith(expected);
    expect(report).toHaveBeenLastCalledWith('drawn', 'JPEG');
    jest.advanceTimersByTime(1000);
    expect(reportSource).toHaveBeenLastCalledWith(null);
  },
);

test('logout or aircraft switch invalidates an unfinished decode and releases its bitmap', async () => {
  bind();
  message(metadata());
  const pending = message(picture);
  stop();
  await pending;
  expect(bitmap.close).toHaveBeenCalledTimes(1);
  expect(context.drawImage).not.toHaveBeenCalled();
  expect(socket.send).toHaveBeenCalledTimes(1);
});

test('uses exact station WSS and acknowledges the rendered frame with the next challenge', async () => {
  expect(window.WebSocket).toHaveBeenCalledWith('wss://station.example:5030/ws/camera/7');
  expect(socket.binaryType).toBe('arraybuffer');
  expect(socket.send).not.toHaveBeenCalled();
  bind();
  expect(sent()).toEqual([{ type: 'stream_capabilities', delivery_token: '01'.repeat(16) }]);
  now += 250;
  message(metadata(81));
  const pending = message(picture);
  expect(socket.send).toHaveBeenCalledTimes(1);
  now += 28;
  await pending;
  expect(context.drawImage).toHaveBeenCalledWith(bitmap, 0, 0);
  expect(canvas).toMatchObject({ width: 640, height: 360 });
  expect(bitmap.close).toHaveBeenCalledTimes(1);
  expect(sent()[1]).toEqual({ type: 'frame_ack', frame_id: 81, dropped_frames: 0,
    presentation_delay_ms: 28, presentation_status: 'drawn', delivery_token: '02'.repeat(16) });
  expect(report).toHaveBeenLastCalledWith('drawn', 'JPEG');
  jest.advanceTimersByTime(691);
  expect(context.clearRect).not.toHaveBeenCalled();
  jest.advanceTimersByTime(1);
  expect(context.clearRect).toHaveBeenCalledWith(0, 0, 640, 360);
  expect(report).toHaveBeenLastCalledWith('waiting');
});

test('charges the challenge transit and actual decode time before displaying', async () => {
  bind();
  message(metadata());
  now += 940;
  const pending = message(picture);
  now += 31;
  await pending;
  expect(context.drawImage).not.toHaveBeenCalled();
  expect(sent()[1]).toMatchObject({ frame_id: 1, presentation_status: 'superseded', dropped_frames: 1 });
  message(metadata(2));
  now += 999;
  await message(picture);
  expect(window.createImageBitmap).toHaveBeenCalledTimes(1);
  expect(sent()[2]).toMatchObject({ frame_id: 2, presentation_status: 'superseded', dropped_frames: 1 });
});

test('reports broken JPEG and unexpected decoded dimensions without drawing', async () => {
  bind();
  window.createImageBitmap.mockRejectedValueOnce(new Error('decode error'));
  message(metadata());
  await message(picture);
  bitmap.width += 1;
  message(metadata(2));
  await message(picture);
  expect(context.drawImage).not.toHaveBeenCalled();
  expect(sent().slice(1)).toMatchObject([1, 2].map(frame_id => ({
    frame_id, presentation_status: 'decode_failed', dropped_frames: 1,
  })));
});

test.each([
  data => { data.delivery_token = '00'.repeat(16); },
  data => { data.size = 4194305; },
  data => { data.provenance.encoded_width = 100000; },
  data => { data.provenance.capture_age_ms = -1; },
  data => { data.frame_id = 1.5; },
])('closes on invalid metadata without acknowledging or decoding', mutate => {
  bind();
  const data = metadata();
  mutate(data);
  message(data);
  expect(socket.close).toHaveBeenCalledTimes(1);
  expect(socket.send).toHaveBeenCalledTimes(1);
  expect(window.createImageBitmap).not.toHaveBeenCalled();
});

test.each(['duplicate metadata', 'binary first', 'bad JPEG', 'wrong length', 'unknown binding', 'missing binary'])(
  'rejects incomplete or reordered data · %s', fault => {
    if (fault === 'unknown binding') message({ type: 'camera-bound', ...identity, source_epoch: null });
    else {
      bind();
      if (fault !== 'binary first') message(metadata());
      if (fault === 'duplicate metadata') message(metadata(2));
      if (fault === 'binary first') message(picture);
      if (fault === 'bad JPEG') message(new ArrayBuffer(4));
      if (fault === 'wrong length') message(new ArrayBuffer(8));
      if (fault === 'missing binary') jest.advanceTimersByTime(5000);
    }
    expect(socket.close).toHaveBeenCalledTimes(1);
    expect(window.createImageBitmap).not.toHaveBeenCalled();
  });

test.each(['delivery_token', 'capture_id', 'frame_id'])('rejects repeated %s and clears visible pixels', async field => {
  bind();
  const first = metadata();
  message(first);
  await message(picture);
  const next = metadata(2);
  if (field === 'capture_id') next.provenance.capture_id = first.provenance.capture_id;
  else next[field] = first[field];
  message(next);
  expect(context.clearRect).toHaveBeenCalledWith(0, 0, 640, 360);
  expect(socket.close).toHaveBeenCalledTimes(1);
  expect(report).toHaveBeenLastCalledWith('unavailable');
});

test('a hidden page closes immediately and late data cannot revive the camera', async () => {
  bind();
  message(metadata());
  await message(picture);
  jest.spyOn(document, 'hidden', 'get').mockReturnValue(true);
  document.dispatchEvent(new Event('visibilitychange'));
  message(metadata(2));
  await message(picture);
  expect(socket.close).toHaveBeenCalledTimes(1);
  expect(context.clearRect).toHaveBeenCalled();
  expect(context.drawImage).toHaveBeenCalledTimes(1);
  expect(report).toHaveBeenLastCalledWith('paused');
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
