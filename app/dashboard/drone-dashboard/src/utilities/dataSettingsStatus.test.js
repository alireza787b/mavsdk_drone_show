import { classifyDataSettings } from './dataSettingsStatus';

const heartbeat = { online: true, presence: { heartbeat_recent: true },
  data_settings: { state: 'current', detail: 'Assigned content is active.', can_resync: true } };

test('only the station summary can confirm current data', () => {
  expect(classifyDataSettings(heartbeat, true)).toMatchObject({ state: 'current', label: 'Synced', tone: 'good' });
  expect(classifyDataSettings({ native_lifecycle: { state: 'active', desired: { digest: 'same' },
    running: { digest: 'same' } } }, true)).toMatchObject({ state: 'unknown', tone: 'muted' });
});

test('offline cached green is muted while explicit resync eligibility survives', () => {
  expect(classifyDataSettings(heartbeat, false)).toMatchObject({ state: 'last_seen', tone: 'muted', can_resync: true });
  expect(classifyDataSettings({ ...heartbeat, presence: { heartbeat_recent: false } }, true))
    .toMatchObject({ state: 'last_seen', tone: 'muted' });
});

test('a failed or expired feed cannot preserve a green summary', () => {
  expect(classifyDataSettings(heartbeat, true, false)).toMatchObject({ state: 'unknown', tone: 'muted' });
});

test('a station edit remains Pending despite old aircraft evidence', () => {
  expect(classifyDataSettings({ ...heartbeat, data_settings: { state: 'pending', detail: 'New assignment' },
    native_lifecycle: { state: 'active' } }, true)).toMatchObject({ state: 'pending', tone: 'warning' });
});
