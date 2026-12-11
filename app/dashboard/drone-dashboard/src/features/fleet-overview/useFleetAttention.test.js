import { buildFleetViewModel } from './fleetViewModel';
import { act, renderHook } from '@testing-library/react';
import useFleetAttention, { fleetAttentionSnapshot } from './useFleetAttention';

const NOW = 1780000000000;
const link = { key: 'telemetry', tone: 'warning', label: 'Telemetry unavailable' };
const critical = { key: 'battery', tone: 'danger', label: 'Battery: Critical' };
const model = (issues = [], current = !issues.includes(link)) => ({ aircraft: [{ id:'1', current, issues, attention:!!issues.length }], summary:{ current:current?1:0 }, byId:new Map() });
const resources = (nowMs=NOW,error=null) => ({ nowMs, telemetry:{response:{},error},config:{response:{},error:null} });
const step = (previous, issues, elapsed=0, error=null) => fleetAttentionSnapshot(previous?.state,model(issues),resources(NOW+elapsed,error));

test('one missed poll has no warning episode, but never changes raw state or age',()=>{
  const initial=step(null,[]);
  const missed=step(initial,[link],1000);
  expect(missed.model.aircraft[0]).toMatchObject({ current:false,linkAttention:'pending',issues:[],rawIssues:[link] });
  expect(step(missed,[],2000).model.aircraft[0]).toMatchObject({ current:true,linkAttention:'clear',issues:[] });
});

test('normal heartbeat-boundary jitter gets a neutral cue, not a new warning or a false Fresh label',()=>{
  const input=model();input.aircraft[0].availability={stale:true,label:'Stale'};
  const first=fleetAttentionSnapshot(null,input,resources());
  expect(first.model.aircraft[0]).toMatchObject({current:true,availability:{label:'Stale'},linkAttention:'pending',issues:[]});
  input.aircraft[0].availability={stale:false,label:'Fresh'};
  expect(fleetAttentionSnapshot(first.state,input,resources(NOW+1000)).model.aircraft[0])
    .toMatchObject({linkAttention:'clear',issues:[]});
});
test('sustained loss promotes at3s; recovery requires2s and a flap retains the same episode',()=>{
  const first=step(null,[link]);
  expect(step(first,[link],2999).model.aircraft[0].attention).toBe(false);
  const active=step(first,[link],3000);
  expect(active.model.aircraft[0].issues).toEqual([link]);
  const recovering=step(active,[],4000);
  expect(recovering.model.aircraft[0]).toMatchObject({ current:true,linkAttention:'recovering',issues:[{key:'telemetry',label:'Link recovering'}] });
  expect(step(recovering,[link],5000).model.aircraft[0].linkAttention).toBe('active');
  expect(step(recovering,[],6000).model.aircraft[0].attention).toBe(false);
});
test('urgent battery/PX4 and already-offline evidence are never delayed',()=>{
  expect(step(null,[link,critical]).model.aircraft[0].issues).toEqual([critical]);
  expect(step(null,[{...link,tone:'danger',label:'Offline'}]).model.aircraft[0].attention).toBe(true);
});
test('GCS source is quiet for short failures, unavailable initial load is immediate; config error is separate',()=>{
  const first=step(null,[],0,new Error('network'));
  expect(first.telemetry.active).toBe(false);
  const active=step(first,[],3000,new Error('network'));
  expect(active.telemetry.active).toBe(true);
  expect(step(active,[],4000).telemetry.phase).toBe('recovering');
  const input=resources();input.telemetry={response:null,error:new Error('initial load')};
  expect(fleetAttentionSnapshot(null,model(),input).telemetry.active).toBe(true);
  const config=resources();config.config.error=new Error('config');
  expect(fleetAttentionSnapshot(null,model(),config).telemetry.active).toBe(false);
});
test('history is bounded by current identities, raw objects are immutable, and clock rollback resets pending state',()=>{
  const input=model([link]);const first=fleetAttentionSnapshot(null,input,resources());
  expect(input.aircraft[0].issues).toEqual([link]);expect(input.aircraft[0]).not.toHaveProperty('rawIssues');
  expect(fleetAttentionSnapshot(first.state,{...model(),aircraft:[]},resources(NOW+1000)).state.links.size).toBe(0);
  expect(step(first,[link],-1000).model.aircraft[0].linkAttention).toBe('pending');
});

test('a lone failed low-rate configuration refresh does not become a lasting outage',()=>{
  const input=resources();input.config={response:{},error:new Error('config'),consecutiveFailures:1};
  const first=fleetAttentionSnapshot(null,model(),input);
  const later=fleetAttentionSnapshot(first.state,model(),{...input,nowMs:NOW+20000});
  expect(later.config.active).toBe(false);
  input.config.consecutiveFailures=2;
  expect(fleetAttentionSnapshot(later.state,model(),{...input,nowMs:NOW+30000}).config.active).toBe(true);
});
test('provider rerenders with equivalent resource wrappers cannot restart the presentation clock or loop',()=>{
  const input=model([link]);
  const view=renderHook(({now})=>useFleetAttention(input,resources(now)),{initialProps:{now:NOW}});
  const original=view.result.current;
  act(()=>view.rerender({now:NOW}));
  // Response identity may vary, but no state update is scheduled by the hook.
  expect(view.result.current.state.links.get('1').since).toBe(original.state.links.get('1').since);
  act(()=>view.rerender({now:NOW+3000}));expect(view.result.current.model.aircraft[0].attention).toBe(true);
});

test('brief telemetry gaps retain card presentation while raw state and new native conditions remain inspectable', () => {
  const normal = step(null, []);
  const missing = step(normal, [link, critical], 1000);
  const item = missing.model.aircraft[0];
  expect(item.current).toBe(false);
  expect(item.presentation.current).toBe(false);
  expect(item.presentation.issues).toEqual([critical]);
  expect(step(missing, [link], 4000).model.aircraft[0].presentation).toBeNull();
});


test('brief loss does not flicker the visible airborne count while raw aircraft state remains unknown', () => {
  const live = model(); live.aircraft[0].flightState = 'Airborne';
  const first = fleetAttentionSnapshot(null, live, resources());
  const lost = model([link], false); lost.aircraft[0].flightState = 'Unknown';
  const brief = fleetAttentionSnapshot(first.state, lost, resources(NOW + 1000));
  expect(brief.model.summary.airborne).toBe(1);
  expect(brief.model.aircraft[0].flightState).toBe('Unknown');
  const sustained = fleetAttentionSnapshot(brief.state, lost, resources(NOW + 4000));
  expect(sustained.model.summary.airborne).toBe(0);
});

const measuredModel = (extra = {}, now = NOW) => buildFleetViewModel([{
  hw_id:'1', ip:'192.0.2.1', update_time:now/1000, telemetry_available:true,
  heartbeat_last_seen:now, is_armed:true, landed_state:2, flight_mode:0x03040000,
  gps_fix_type:6, gps_raw_timestamp_ms:now, satellites_visible:18,
  battery_remaining_percent:80, battery_voltage:16, position_alt:120.1,
  global_position_timestamp_ms:now, global_position_valid:true, ...extra,
}], {nowMs:now});
const measuredStep = (previous, extra = {}, elapsed = 0) => fleetAttentionSnapshot(
  previous?.state, measuredModel(extra,NOW+elapsed), resources(NOW+elapsed));

test('brief missing source reports retain dated measurements and expire without renewing the sample', () => {
  const normal=measuredStep(null);
  const absent={gps_raw_timestamp_ms:0, gps_fix_type:null, position_alt:null};
  const brief=measuredStep(normal,absent,1000);
  const item=brief.model.aircraft[0];
  expect(item.gps.label).toBe('Unknown');
  expect(item.presentation.gps).toMatchObject({label:'RTK fixed',current:false,stale:true});
  expect(item.presentation.altitude).toMatchObject({value:120.1,current:false,stale:true});
  expect(measuredStep(brief,absent,3000).model.aircraft[0].presentation).toBeNull();
  expect(measuredStep(brief,{},2000).model.aircraft[0].presentation).toBeNull();
});

test('observed GNSS loss, a native PX4 denial and an unknown flight state are presented immediately', () => {
  const normal = measuredStep(null);
  const updated = measuredStep(normal, {
    gps_fix_type: 0, is_armed: false, landed_state: null,
    px4_arming_report: {
      source: 'px4_events', custom_mode: 0x03040000, mode: 'Hold', can_arm: false,
      expires_at_gcs_ms: NOW + 2500, revision: 'a'.repeat(24),
    },
  }, 1000).model;
  const [aircraft] = updated.aircraft;
  expect(aircraft.gps.label).toBe('No GPS');
  expect(aircraft.flightState).toBe('Unknown');
  expect(aircraft.preflight).toMatchObject({ label: 'PX4 cannot arm', mode: 'Hold' });
  expect(aircraft.attention).toBe(true);
  expect(updated.summary.attention).toBe(1);
  expect(aircraft.presentation).toBeNull();
});

test('a retained aircraft view labels cached measurements while keeping the observed runtime and arming', () => {
  const normal=measuredStep(null);
  const brief=measuredStep(normal,{telemetry_available:false},1000).model.aircraft[0];
  expect(brief.presentation.current).toBe(false);
  expect(brief.presentation.gps.stale).toBe(true);
  expect(brief.presentation.armed).toBeNull();
  expect(brief.presentation.runtime).toBe(brief.runtime);
  expect(brief.presentation.availability).toBe(brief.availability);
});

test('replacement source and backwards clock cannot inherit another observation cache', () => {
  const normal=measuredStep(null);
  const missing={telemetry_available:false,ip:'192.0.2.2'};
  expect(measuredStep(normal,missing,1000).model.aircraft[0].presentation).toBeNull();
  expect(measuredStep(normal,{telemetry_available:false},-1).model.aircraft[0].presentation).toBeNull();
});

test('measurement expiry cannot resurrect a live value inside the longer link-attention window', () => {
  const normal=measuredStep(null);
  const absent={telemetry_available:false,gps_raw_timestamp_ms:0,gps_fix_type:null,
    position_alt:null,battery_voltage:0,battery_remaining_percent:null};
  const brief=measuredStep(normal,absent,1000);
  expect(brief.model.aircraft[0].presentation.altitude.trustedForMap).toBe(false);
  const expired=measuredStep(brief,absent,3100).model.aircraft[0];
  expect(expired.linkAttention).toBe('pending');
  expect(expired.presentation.altitude.value).toBeNull();
  expect(expired.presentation.gps.label).toBe('Unknown');
  expect(expired.presentation.battery.available).toBe(false);
  expect(expired.presentation.readiness.status).toBe('unknown');
});

test('a presentation tick cannot renew the source sample used for brief retention', () => {
  const normal=measuredStep(null);
  const unchanged={gps_raw_timestamp_ms:NOW,global_position_timestamp_ms:NOW};
  const ticked=measuredStep(normal,unchanged,5000);
  const absent={gps_raw_timestamp_ms:0,gps_fix_type:null,position_alt:null};
  const missing=measuredStep(ticked,absent,6000).model.aircraft[0];
  expect(missing.presentation).toBeNull();
  expect(missing.gps.label).toBe('Unknown');
});
