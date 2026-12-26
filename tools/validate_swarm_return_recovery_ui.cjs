/* Served real dashboard, synthetic aircraft. Every API/WS is intercepted;
 * native Return writes are inspected, never sent to any GCS/aircraft. */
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
    for (const width of [1440, 390]) for (const scenario of ['stale', 'single', 'valid', 'uncertain']) {
      const context = await browser.newContext({ viewport: { width, height: 960 }, hasTouch: width < 500 });
      const page = await context.newPage();
      const writes = [], errors = [], lookups = [];
      const selected = scenario === 'single' ? ['1'] : ['1', '2'];
      const assignments = ['1', '2', '3'].map(hw_id => ({ hw_id, follow: hw_id === '1' ? '0' : '1',
        frame: 'body', offset_x: hw_id === '1' ? 0 : -5, offset_y: hw_id === '3' ? 5 : -5, offset_z: 0 }));
      const members = assignments.map(row => ({ ...row, callsign: `AIRCRAFT-${row.hw_id}`, available: true,
        armed: true, landed_state: 2, flight_mode: 393216, readiness_status: 'ready' }));
      let command;
      let allowLookup = false;
      const receipt = () => ({ accepted_for_tracking: true, command_id: 'fixture-native-return',
        idempotency_key: command?.idempotency_key, replayed: true, mission_type: 104, mission_name: 'RTL',
        target_drones: selected, tracking_url: '/api/v1/commands/fixture-native-return', message: 'Fixture receipt', timestamp: Date.now() });
      page.on('pageerror', error => errors.push(error.message));
      await page.routeWebSocket('**/*', socket => socket.close());
      await page.route('**/*', async route => {
        const request = route.request(), url = new URL(request.url()), method = request.method();
        const reply = (json, status = 200) => route.fulfill({ status, json, headers: {
          'access-control-allow-origin': base, 'access-control-allow-credentials': 'true',
          'access-control-allow-methods': 'GET,POST,OPTIONS', 'access-control-allow-headers': 'Content-Type',
        } });
        if (method === 'OPTIONS') return reply({});
        if (!['GET', 'HEAD'].includes(method)) {
          const body = request.postDataJSON(); writes.push({ path: url.pathname, body });
          if (url.pathname === '/api/v1/swarm/runtime/swarm-return/preview') {
            if (scenario !== 'valid') return reply({ detail: 'H3 position stale.' }, 409);
            return reply({ plan_id: 'synthetic-plan', revision, cluster_id: '1', leader_hw_id: '1',
              target_drone_ids: selected, destination: 'original_launch_spots', omitted_follower_ids: ['3'],
              pads: selected.map((hw_id, index) => ({ hw_id, flight_id: `flight-${hw_id}`, latitude: 47 + index * .0001,
                longitude: 8, altitude_msl_m: 400 })) });
          }
          if (body?.mission_type === 104 && url.pathname.includes('command')) {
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
        if (url.pathname === '/api/v1/config/fleet') return reply(members);
        if (url.pathname === '/api/v1/config/swarm') return reply({ version: 1, revision, assignments });
        if (url.pathname === '/api/v1/swarm/runtime/preview') return reply({ runtime_mode: 'SITL', revision,
          observed_at_ms: Date.now(), clusters: [{ cluster_id: '1', members }], runtime_nodes: {} });
        if (url.pathname === '/api/v1/commands/lookup') {
          lookups.push(url.searchParams.get('idempotency_key'));
          return allowLookup ? reply(receipt()) : reply({ detail: 'Receipt unavailable' }, 404);
        }
        if (url.pathname === '/api/v1/commands/fixture-native-return') return reply({ command_id: 'fixture-native-return',
          phase: 'terminal', outcome: 'completed', mission_type: 104, target_drones: selected });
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
      await page.waitForFunction(() => document.querySelector('[data-recipient-count]')?.dataset.recipientCount === '3');
      await chooser.click();
      const picker = page.getByRole('dialog', { name: 'Command aircraft', exact: true });
      await picker.getByRole('button', { name: 'Clear command aircraft' }).click();
      for (const id of selected) await picker.getByRole('checkbox', { name: `Include AIRCRAFT-${id} (H${id})` }).check();
      await picker.getByRole('button', { name: `Use ${selected.length} aircraft` }).click();
      const overflow = page.getByRole('button', { name: 'Other actions', exact: true });
      if (await overflow.count()) await overflow.click();
      await page.getByRole('button', { name: 'Swarm Return', exact: true }).click();
      const dialog = page.getByRole('dialog', { name: 'Swarm Return', exact: true });
      if (scenario === 'stale' || scenario === 'uncertain') await dialog.getByText('H3 position stale.', { exact: true }).waitFor();
      if (scenario === 'valid') {
        await dialog.getByText('Original launch spots', { exact: true }).waitFor();
        await dialog.getByRole('button', { name: 'Unselected followers' }).click();
        assert((await dialog.getByRole('tooltip').innerText()).includes('H3'));
        await dialog.getByRole('button', { name: 'Unselected followers' }).click();
      }
      const prefix = `${width}-${scenario}`;
      await page.screenshot({ path: path.join(output, `01-${prefix}-review.png`), fullPage: true });
      const option = dialog.getByRole('checkbox', { name: 'Return without formation' });
      if (scenario !== 'valid') assert(await dialog.getByRole('button', { name: `Return ${selected.length}`, exact: true }).isDisabled());
      await option.check();
      const optionLayout = await option.evaluate(input => { const style = getComputedStyle(input.parentElement); return [style.display, style.flexDirection]; });
      assert.deepEqual(optionLayout, ['flex', 'row'], 'Native checkbox and label remain one touch-friendly row');
      const start = dialog.getByRole('button', { name: `Return ${selected.length}`, exact: true });
      assert(await start.isEnabled());
      const bounds = await dialog.boundingBox();
      assert(bounds.x >= 0 && bounds.x + bounds.width <= width + 1, 'Dialog fits viewport');
      await page.screenshot({ path: path.join(output, `02-${prefix}-confirmed.png`), fullPage: true });
      await start.click();
      await page.waitForFunction(() => !document.querySelector('[role=dialog]'));
      if (scenario === 'uncertain') {
        await page.getByText('PX4 Return unconfirmed. Check receipt.', { exact: true }).waitFor();
        allowLookup = true;
        await page.getByRole('button', { name: 'Check return receipt', exact: true }).click();
      }
      await page.getByText(`PX4 Return requested · ${selected.map(id => `H${id}`).join(', ')}`, { exact: true }).waitFor();
      await page.screenshot({ path: path.join(output, `03-${prefix}-requested.png`), fullPage: true });
      const nativeWrites = writes.filter(row => row.body?.mission_type === 104);
      assert.equal(nativeWrites.length, 1, 'Exactly one native command POST');
      assert.deepEqual(nativeWrites[0].body.target_drone_ids, selected, 'Frozen To is the only command scope');
      assert(!writes.some(row => row.path === '/api/v1/swarm/runtime/swarm-return'), 'No formation actuation');
      if (scenario === 'single') assert.equal(writes.length, 1, 'Single Return does not fabricate a formation plan');
      if (scenario === 'uncertain') assert(lookups.every(key => key === nativeWrites[0].body.idempotency_key));
      assert.deepEqual(errors, [], 'No browser exceptions');
      results.push({ width, scenario, selected, writes, lookups, errors });
      await context.close();
    }
  } finally { await browser.close(); }
  fs.writeFileSync(path.join(output, 'summary.json'), JSON.stringify({ fixture: 'synthetic; all API writes intercepted', results }, null, 2));
  console.log(JSON.stringify({ passed: results.length, output }));
}
main().catch(error => { console.error(error); process.exitCode = 1; });
