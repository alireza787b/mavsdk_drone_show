/* Served real dashboard, synthetic aircraft. Every API/WS is intercepted;
 * managed Return writes are inspected, never sent to any GCS/aircraft. */
const fs = require('fs');
const path = require('path');
const assert = require('assert/strict');
const { chromium } = require(process.env.MDS_PLAYWRIGHT_MODULE || 'playwright');
const base = process.env.MDS_OVERVIEW_URL || 'http://127.0.0.1:3038';
const output = process.env.MDS_OVERVIEW_OUTPUT || 'output/playwright/return-recovery';
const revision = 'a'.repeat(64);
async function main() {
  fs.mkdirSync(output, { recursive: true });
  const browser = await chromium.launch({ headless: true, executablePath: process.env.MDS_CHROMIUM_PATH,
    args: ['--no-sandbox', '--disable-dev-shm-usage'] });
  const results = [];
  try {
    for (const width of [1440, 390]) for (const scenario of ['capture', 'advisory', 'single', 'valid', 'uncertain']) {
      const context = await browser.newContext({ viewport: { width, height: 960 }, hasTouch: width < 500 });
      const page = await context.newPage();
      const writes = [], errors = [], lookups = [];
      const selected = scenario === 'single' ? ['1'] : ['1', '2'];
      const assignments = ['1', '2', '3', '4'].map(hw_id => ({ hw_id, follow: hw_id === '1' ? '0' : '1',
        ...(hw_id === '4' ? { extension: { zero: 0, enabled: false } } : {}),
        frame: hw_id === '1' ? 'ned' : 'body', offset_x: hw_id === '1' ? 0 : -5, offset_y: hw_id === '1' ? 0 : hw_id === '3' ? 5 : -5, offset_z: 0 }));
      const members = assignments.map(row => ({ ...row, pos_id: row.hw_id, callsign: `AIRCRAFT-${row.hw_id}`,
        available: ['1', '2'].includes(row.hw_id),
        ...(['1', '2', '3'].includes(row.hw_id) ? { armed: scenario !== 'capture', landed_state: scenario === 'capture' ? 1 : 2, flight_mode: 393216 } : {}),
        ...(['1', '2'].includes(row.hw_id) ? { landed_state_age_ms: 100 } : {}),
        ...(row.hw_id === '3' ? { telemetry_stale: true } : {}),
      }));
      let command;
      let allowLookup = false;
      const plan = () => ({ plan_id: 'synthetic-plan', revision, cluster_id: '1', leader_hw_id: '1',
        target_drone_ids: selected, destination: 'formation_at_leader_launch',
        leader_destination: { latitude: 47, longitude: 8, source: 'launch_reference' },
        phases: ['returning', 'landing'], omitted_follower_ids: ['3'],
        advisories: scenario === 'advisory' || scenario === 'uncertain'
          ? [{ code: 'follower_data', message: 'H2 telemetry delayed.', hw_ids: ['2'] }] : [] });
      const receipt = () => ({ ...plan(), return_id: 'fixture-swarm-return', state: 'returning',
        idempotency_key: command?.idempotency_key, aircraft_states: { '1': 'returning', '2': 'following' },
        landed_hw_ids: [] });
      page.on('pageerror', error => errors.push(error.message));
      await page.routeWebSocket('**/*', socket => socket.close());
      await page.route('**/*', async route => {
        const request = route.request(), url = new URL(request.url()), method = request.method();
        const reply = (json, status = 200) => route.fulfill({ status, json, headers: {
          'access-control-allow-origin': base, 'access-control-allow-credentials': 'true',
          'access-control-allow-methods': 'GET,POST,OPTIONS', 'access-control-allow-headers': 'Content-Type',
          'etag': '"fixture-project"', 'access-control-expose-headers': 'etag',
        } });
        if (method === 'OPTIONS') return reply({});
        if (!['GET', 'HEAD'].includes(method)) {
          const body = request.postDataJSON(); writes.push({ path: url.pathname, body });
          if (url.pathname === '/api/v1/config/swarm/capture-preview') {
            assert.deepEqual(body.target_hw_ids, selected);
            return reply({ capture_id: 'fixture-ground-capture', captured_at_ms: Date.now(), revision,
              saved: false, commands_sent: false, flight_state: 'grounded', recommended_height_mode: 'level',
              current_heights_available: false, current_heights_reason: 'Current heights require settled airborne aircraft.',
              captured_hw_ids: selected, reference_hw_ids: [], unchanged_hw_ids: ['3', '4'],
              reference: { latitude: 47, longitude: 8, altitude_msl_m: 400 },
              observations: Object.fromEntries(selected.map((id, i) => [id, {
                north_m: i * 6, east_m: i * 2, planned_up_m: 0, current_up_m: 0, heading_deg: 90,
              }])), assignments: body.assignments });
          }
          if (url.pathname === '/api/v1/swarm/runtime/swarm-return/preview') return scenario === 'single'
            ? reply({ detail: 'Select the leader and its returning followers in To' }, 409) : reply(plan());
          if (url.pathname === '/api/v1/swarm/runtime/swarm-return') {
            command = body;
            if (scenario === 'uncertain') return route.abort('failed');
            return reply(receipt());
          }
          return reply({ detail: 'Read-only fixture: unexpected mutation rejected' }, 409);
        }
        if (!url.pathname.startsWith('/api/')) {
          if (url.origin === base) return route.continue();
          return route.abort();
        }
        if (url.pathname.includes('/auth')) return reply({ dashboard_auth_enabled: false, api_auth_enabled: false, authenticated: true });
        if (url.pathname === '/api/v1/system/projects/current') return reply({ project: { project_id: 'fixture' } });
        if (url.pathname === '/api/v1/system/projects/fixture/configuration') return reply({
          metadata: { project_id: 'fixture', desired_revision: 1, desired_digest: revision }, operational_adoption: false,
          configuration: { payload: { schema_version: 1, data: { fleet: members.map(row => ({ hw_id: row.hw_id, pos_id: row.pos_id, callsign: row.callsign })), swarm: assignments, origin: null } } },
        });
        if (url.pathname === '/api/v1/config/fleet') return reply(members);
        if (url.pathname === '/api/v1/config/swarm') return reply({ version: 1, revision, assignments });
        if (url.pathname === '/api/v1/swarm/runtime/preview') return reply({ runtime_mode: 'SITL', revision,
          observed_at_ms: Date.now(), clusters: [{ cluster_id: '1', members }], runtime_nodes: {} });
        if (url.pathname === '/api/v1/swarm/runtime/swarm-return') {
          if (!command) return reply(null);
          const key = url.searchParams.get('idempotency_key');
          if (key) lookups.push(key);
          return allowLookup ? reply(receipt()) : reply({ detail: 'Receipt unavailable' }, 404);
        }
        if (url.pathname === '/api/v1/swarm/runtime/swarm-return/fixture-swarm-return') return reply(receipt());
        if (url.pathname.includes('/commands/active') || url.pathname.includes('/commands/recent')) return reply({ commands: [] });
        if (url.pathname.includes('/runtime-status')) return reply({ mode: 'sitl', configured_mode: 'sitl', restart_required: false });
        if (url.pathname.includes('/health')) return reply({ status: 'healthy' });
        if (url.pathname.includes('git')) return reply({ needs_sync_count: 0, git_status: {} });
        if (url.pathname.includes('/swarm-return') || url.pathname.includes('/sequential-return')) return reply(null);
        return reply({ detail: 'Read fixture unavailable' }, 503);
      });
      await page.addInitScript(() => localStorage.setItem('drone-dashboard-theme', 'dark'));
      await page.goto(`${base}/swarm-design`);
      const chooser = page.getByRole('button', { name: 'Choose command aircraft', exact: true });
      await page.waitForFunction(() => document.querySelector('[data-recipient-count]')?.dataset.recipientCount === '4');
      await chooser.click();
      const picker = page.getByRole('dialog', { name: 'Command aircraft', exact: true });
      await picker.getByRole('button', { name: 'Clear command aircraft' }).click();
      for (const id of selected) await picker.getByRole('checkbox', { name: `Include AIRCRAFT-${id} (H${id})` }).check();
      await picker.getByRole('button', { name: `Use ${selected.length} aircraft` }).click();
      if (scenario === 'capture') {
        await page.getByRole('link', { name: 'Capture positions', exact: true }).click();
        const capture = page.getByRole('dialog', { name: 'Capture current spacing', exact: true });
        const use = capture.getByRole('button', { name: 'Use capture', exact: true });
        await use.waitFor(); await page.waitForFunction(() => Array.from(document.querySelectorAll('button')).some(button => button.textContent === 'Use capture' && !button.disabled));
        assert(await capture.getByRole('radio', { name: 'Same height', exact: true }).isChecked());
        const unchanged = capture.getByRole('button', { name: 'AIRCRAFT-3, AIRCRAFT-4 unchanged', exact: true });
        await unchanged.click();
        assert((await capture.getByRole('tooltip').innerText()).includes('AIRCRAFT-4 unchanged'));
        await page.screenshot({ path: path.join(output, `01-${width}-capture-unchanged.png`), fullPage: true });
        await unchanged.click();
        await page.screenshot({ path: path.join(output, `02-${width}-capture-review.png`), fullPage: true });
        await use.click();
        await capture.waitFor({ state: 'hidden' });
        const stored = await page.evaluate(() => Object.keys(localStorage).map(key => {
          try { return JSON.parse(localStorage.getItem(key)); } catch (_) { return null; }
        }).find(value => value?.capture?.captureId === 'fixture-ground-capture'));
        assert.deepEqual(stored.capture.hwIds, selected);
        assert.deepEqual(stored.assignments.find(row => row.hw_id === '1'), assignments[0], 'Root frame remains ned while captured followers use body');
        for (const id of ['3', '4']) {
          const original = assignments.find(row => row.hw_id === id);
          assert.deepEqual(stored.assignments.find(row => row.hw_id === id), original, 'Unselected row preserved including custom fields');
        }
        assert.equal(writes.length, 1, 'Capture review is readonly; Use edits only browser draft');
        assert.equal(writes[0].path, '/api/v1/config/swarm/capture-preview');
        assert.deepEqual(errors, []);
        await page.screenshot({ path: path.join(output, `03-${width}-capture-draft.png`), fullPage: true });
        results.push({ width, scenario, selected, stale_hw_ids: ['3'], absent_hw_ids: ['4'], preserved_hw_ids: ['3','4'], writes, lookups, errors });
        await context.close(); continue;
      }
      const rowStatus = id => page.getByRole('button', { name: `Drone ${id} · AIRCRAFT-${id}`, exact: true }).locator('.swarm-diagram__state');
      const unchangedStatuses = await Promise.all(['3', '4'].map(id => rowStatus(id).innerText()));
      const overflow = page.getByRole('button', { name: 'Other actions', exact: true });
      if (await overflow.count()) await overflow.click();
      await page.getByRole('button', { name: 'Swarm Return', exact: true }).click();
      const dialog = page.getByRole('dialog', { name: 'Swarm Return', exact: true });
      if (scenario === 'single') {
        await dialog.getByText('Select the leader and its returning followers in To', { exact: true }).waitFor();
        assert(await dialog.getByRole('button', { name: 'Start Swarm Return', exact: true }).isDisabled());
        assert.equal(await dialog.getByRole('checkbox').count(), 0, 'No invented plan or action substitution');
        await page.screenshot({ path: path.join(output, `01-${width}-single-unavailable.png`), fullPage: true });
        await dialog.getByRole('button', { name: 'Close', exact: true }).click();
        const immediate = page.getByRole('button', { name: 'Immediate RTL', exact: true });
        assert(await immediate.isEnabled(), 'Existing independent native recovery remains available');
        await immediate.click();
        await page.getByRole('button', { name: 'Confirm Immediate RTL', exact: true }).waitFor();
        await page.screenshot({ path: path.join(output, `02-${width}-single-immediate-review.png`), fullPage: true });
        assert.equal(writes.length, 1, 'Review only; no actuation');
        assert.equal(writes[0].path, '/api/v1/swarm/runtime/swarm-return/preview');
        assert.deepEqual(errors, []);
        results.push({ width, scenario, selected, accepted: false, stale_hw_ids: ['3'], absent_hw_ids: ['4'], writes, lookups, errors });
        await context.close(); continue;
      }
      await dialog.getByText('Leader home', { exact: true }).waitFor();
      await dialog.getByText('Land in formation', { exact: true }).waitFor();
      assert.equal(await dialog.getByText('Original launch spots', { exact: true }).count(), 0);
      assert.equal(await dialog.getByRole('checkbox', { name: 'Return without formation' }).count(), 0);
      await dialog.getByRole('button', { name: 'Unselected followers' }).click();
      assert((await dialog.getByRole('tooltip').innerText()).includes('H3'));
      await dialog.getByRole('button', { name: 'Unselected followers' }).click();
      const prefix = `${width}-${scenario}`;
      await page.screenshot({ path: path.join(output, `01-${prefix}-review.png`), fullPage: true });
      const start = dialog.getByRole('button', { name: 'Start Swarm Return', exact: true });
      if (scenario === 'advisory' || scenario === 'uncertain') {
        assert(await start.isDisabled(), 'Advisory confirmation is explicit');
        const option = dialog.getByRole('checkbox', { name: 'Continue with advisories' });
        await option.check();
        const layout = await option.evaluate(input => { const style = getComputedStyle(input.parentElement); return [style.display, style.flexDirection]; });
        assert.deepEqual(layout, ['flex', 'row'], 'Advisory checkbox stays one touch-friendly row');
      }
      assert(await start.isEnabled());
      const bounds = await dialog.boundingBox();
      assert(bounds.x >= 0 && bounds.x + bounds.width <= width + 1, 'Dialog fits viewport');
      await page.screenshot({ path: path.join(output, `02-${prefix}-confirmed.png`), fullPage: true });
      await start.click();
      await page.waitForFunction(() => !document.querySelector('[role=dialog]'));
      if (scenario === 'uncertain') {
        await page.getByText(/Swarm Return unconfirmed/).waitFor();
        allowLookup = true;
        await page.getByRole('button', { name: 'Check return receipt', exact: true }).click();
      }
      await page.getByRole('list', { name: 'Return phases' }).getByText('Going home', { exact: true }).waitFor();
      await page.waitForFunction(() => Array.from(document.querySelectorAll('.swarm-diagram__node')).some(row => row.getAttribute('aria-label') === 'Drone 1 · AIRCRAFT-1' && row.querySelector('.swarm-diagram__state')?.textContent.includes('Returning')));
      assert((await rowStatus('1').innerText()).includes('Returning'));
      assert((await rowStatus('2').innerText()).includes('Following'));
      assert.deepEqual(await Promise.all(['3', '4'].map(id => rowStatus(id).innerText())), unchangedStatuses, 'Unselected aircraft keep their independent status');
      await page.screenshot({ path: path.join(output, `03-${prefix}-requested.png`), fullPage: true });
      const managedWrites = writes.filter(row => row.path === '/api/v1/swarm/runtime/swarm-return');
      assert.equal(managedWrites.length, 1, 'Exactly one managed Return POST');
      assert.deepEqual(managedWrites[0].body.target_drone_ids, selected, 'Frozen To is the only command scope');
      assert(!writes.some(row => row.body?.mission_type === 104), 'No native RTL substitution');
      if (scenario === 'uncertain') assert(lookups.every(key => key === managedWrites[0].body.idempotency_key));
      assert.deepEqual(errors, [], 'No browser exceptions');
      results.push({ width, scenario, selected, stale_hw_ids: ['3'], absent_hw_ids: ['4'], writes, lookups, errors });
      await context.close();
    }
  } finally { await browser.close(); }
  fs.writeFileSync(path.join(output, 'summary.json'), JSON.stringify({ fixture: 'synthetic; all API writes intercepted', results }, null, 2));
  console.log(JSON.stringify({ passed: results.length, output }));
}
main().catch(error => { console.error(error); process.exitCode = 1; });
