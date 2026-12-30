import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import SwarmOperations from './SwarmOperations';
import { fetchGcsResource, postGcsResource } from '../services/gcsApiService';
import { submitCommandWithLifecycleFeedback, trackCommandReceipt } from '../utilities/commandLifecycleFeedback';
let mockAirspace = {};
jest.mock('./ui/Px4ArmingStatus', () => ({
  ...jest.requireActual('./ui/Px4ArmingStatus'),
  usePx4Fleet: () => ({ rows: Object.fromEntries(['1','2','3'].map(id => [id, {
    telemetry_available: true, is_armed: false, landed_state: 1, heartbeat_age_ms: 0, landed_state_age_ms: 0,
    ...mockAirspace[id],
  }])), now: Date.now(), refresh: () => {} }),
}));
jest.mock('../services/gcsApiService',()=>({fetchGcsResource:jest.fn(),postGcsResource:jest.fn()}));
jest.mock('../contexts/AuthContext',()=>({useAuth:()=>({loading:false,user:{username:'operator'}})}));
jest.mock('../utilities/commandLifecycleFeedback',()=>({submitCommandWithLifecycleFeedback:jest.fn(),trackCommandReceipt:jest.fn()}));
const mockMonitors=[];
jest.mock('../contexts/CommandActivityContext',()=>({useCommandActivity:()=>({commandMonitors:mockMonitors,commandLifecycleCallbacks:{}})}));
jest.mock('./SequentialReturnControl', () => ({ targetIds, buttonLabel, disabled, toolbarTarget }) => toolbarTarget
  ? require('react-dom').createPortal(<button disabled={disabled} data-targets={targetIds.join(',')}>{buttonLabel}</button>, toolbarTarget)
  : null);
const members=['1','2','3'].map(hw_id=>({hw_id,follow:hw_id==='1'?'0':'1',available:true,armed:true,landed_state:2,landed_state_age_ms:0,frame:'body'}));
const ready=id=>({hw_id:id,status:'ready',valid_for_ms:10000,scoped_start_supported:true});
let referenceBlocked;
let targetUnknown;
let runtimeNodes;
let previewMembers;
beforeEach(()=>{
  jest.clearAllMocks();sessionStorage.clear();mockMonitors.length=0;referenceBlocked=false;targetUnknown=false;
  runtimeNodes = {};
  previewMembers = members;
  submitCommandWithLifecycleFeedback.mockResolvedValue({command_id:'retry'});
  fetchGcsResource.mockImplementation((_path,options)=>{
    if (_path === '/api/v1/commands/lookup') return Promise.resolve({ data: { command_id: 'recovered' } });
    if (_path.startsWith('/api/v1/commands/takeoff-readiness')) return Promise.resolve({data:{valid_for_ms:10000,
      targets:['1','2','3'].map(hw_id=>({hw_id,status:'ready',coordinated_takeoff_supported:true}))}});
    const targets=options?.params?.getAll?.('target_hw_ids') || ['1','2','3'];
    const references=targets.includes('1')?[]:['1'];
    return Promise.resolve({data:{runtime_mode:'SITL',revision:'same',clusters:[{cluster_id:'1',members:previewMembers}],
      start_admissions:Object.fromEntries(targets.map(id=>[id, id==='1' && mockMonitors.length
        ? {...ready(id),status:'blocked',message:'Another action is active'}
        : targetUnknown ? {...ready(id),status:'unknown',message:'Checking aircraft'} : ready(id)])),
      runtime_nodes: runtimeNodes, reference_hw_ids:references,reference_admissions:{'1':referenceBlocked
        ? {...ready('1'),status:'blocked',message:'PX4 RTL active'}:ready('1')}}});
  });
});

test('an accepted reduced Takeoff becomes the same To for the subsequent Start and survives remount',async()=>{
  previewMembers = members.map(m => ({ ...m, armed: false, landed_state: 1 }));
  submitCommandWithLifecycleFeedback.mockResolvedValueOnce({command_id:'retry', accepted_for_tracking:true});
  const { unmount } = render(<SwarmOperations/>);
  await waitFor(()=>expect(screen.getByRole('button',{name:'Choose command aircraft'})).toHaveAttribute('data-recipient-count','3'), { timeout: 3000 });
  fireEvent.click(screen.getByRole('button',{name:'Takeoff'}));
  fireEvent.click(within(screen.getByRole('dialog',{name:'Takeoff'})).getByRole('checkbox',{name:/Include H3/}));
  await waitFor(()=>expect(screen.getByRole('button',{name:/^Arm & take off/})).toBeEnabled());
  fireEvent.click(screen.getByRole('button',{name:/^Arm & take off/}));
  await waitFor(()=>expect(screen.getByRole('button',{name:'Choose command aircraft'})).toHaveAttribute('data-recipient-count','2'));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].target_drone_ids).toEqual(['1','2']);
  act(() => submitCommandWithLifecycleFeedback.mock.calls[0][1].onTrackingComplete({isTerminal:true, outcome:'completed'}, {}));
  previewMembers = members.map(m => m.hw_id === '3' ? { ...m, armed: false, landed_state: 1 } : m);
  unmount();render(<SwarmOperations/>);
  await waitFor(()=>expect(screen.getByRole('button',{name:'Choose command aircraft'})).toHaveAttribute('data-recipient-count','2'));
  fireEvent.click(screen.getByRole('button',{name:'Start Swarm'}));
  expect(screen.getByText('2/3 aircraft')).toBeInTheDocument();
  await waitFor(()=>expect(screen.getByRole('button',{name:'Confirm Start Swarm'})).toBeEnabled());
  fireEvent.click(screen.getByRole('button',{name:'Confirm Start Swarm'}));
  await waitFor(()=>expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(2));
  expect(submitCommandWithLifecycleFeedback.mock.calls[1][0].target_drone_ids).toEqual(['1','2']);
});

test('cancelling a reduced Takeoff does not change the mission To',async()=>{
  previewMembers = members.map(m => ({ ...m, armed: false, landed_state: 1 }));
  await mount();fireEvent.click(screen.getByRole('button',{name:'Takeoff'}));
  const dialog=within(screen.getByRole('dialog',{name:'Takeoff'}));
  fireEvent.click(dialog.getByRole('checkbox',{name:/Include H3/}));
  fireEvent.click(dialog.getByRole('button',{name:'Cancel'}));
  expect(screen.getByRole('button',{name:'Choose command aircraft'})).toHaveAttribute('data-recipient-count','3');
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});
async function mount(){render(<SwarmOperations/>);await waitFor(()=>expect(screen.getByRole('button',{name:'Choose command aircraft'})).toHaveAttribute('data-recipient-count','3'), { timeout: 3000 });}
function choose(ids){
  fireEvent.click(screen.getByRole('button',{name:'Choose command aircraft'}));
  const picker=within(screen.getByRole('dialog',{name:'Command aircraft'}));
  fireEvent.click(picker.getByRole('button',{name:'Clear command aircraft'}));
  ids.forEach(id=>fireEvent.click(picker.getByRole('checkbox',{name:`Include H${id}`})));
  fireEvent.click(picker.getByRole('button',{name:`Use ${ids.length} aircraft`}));
}
test('one follower can be retried while its existing leader remains untouched',async()=>{
  mockMonitors.push({commandId:'original-leader',missionType:2,targetDrones:['1'],updatedAtMs:Date.now(),
    swarmRuntime:{state:'active',active_hw_ids:['1']}});
  await mount();choose(['2']);
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button',{name:'Start Swarm'}));
  await waitFor(()=>expect(screen.getByRole('button',{name:'Confirm Start Swarm'})).toBeEnabled());
  expect(screen.getByText('Leader reference: H1')).toBeInTheDocument();
  expect(screen.getByRole('button',{name:'Choose command aircraft'})).toBeDisabled();
  fireEvent.click(screen.getByRole('button',{name:'Confirm Start Swarm'}));
  await waitFor(()=>expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toMatchObject({target_drone_ids:['2'],smart_swarm_start:{target_hw_ids:['2']}});
  expect(mockMonitors[0].commandId).toBe('original-leader');
  expect(members.map(m=>m.follow)).toEqual(['0','1','1']);
});
test('an intentional healthy subset is not restricted to the availability preset',async()=>{
  await mount();choose(['1','2']);
  fireEvent.click(screen.getByRole('button',{name:'Start Swarm'}));
  await waitFor(()=>expect(screen.getByRole('button',{name:'Confirm Start Swarm'})).toBeEnabled());
  fireEvent.click(screen.getByRole('button',{name:'Confirm Start Swarm'}));
  await waitFor(()=>expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].target_drone_ids).toEqual(['1','2']);
});
test('a recovering reference blocks the selected Start without commanding it',async()=>{
  referenceBlocked=true;await mount();choose(['2']);
  fireEvent.click(screen.getByRole('button',{name:'Start Swarm'}));
  submitCommandWithLifecycleFeedback.mockRejectedValueOnce({ response: { status: 409, data: { detail: {
    message: 'Leader reference 1: PX4 RTL active',
  } } } });
  fireEvent.click(screen.getByRole('button',{name:'Confirm Start Swarm'}));
  await screen.findByText('Leader reference 1: PX4 RTL active');
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].target_drone_ids).toEqual(['2']);
});
test('empty To stays explicit for Return too; Hold all keeps its named full-cluster scope',async()=>{
  await mount();choose([]);
  expect(screen.getByRole('button',{name:'Select aircraft'})).toBeEnabled();
  expect(screen.getByRole('button',{name:'RTL'})).toBeDisabled();
  expect(screen.queryByRole('button',{name:'Sequential RTL'})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  expect(screen.getByRole('button',{name:'Sequential RTL'})).toHaveAttribute('data-targets','');
  expect(screen.getByRole('button',{name:'Sequential RTL'})).toBeDisabled();
  expect(screen.queryByRole('button',{name:'Swarm Return'})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button',{name:'Hold all'}));
  await waitFor(()=>expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].target_drone_ids).toEqual(['1','2','3']);
});

test('a selected follower cannot silently add its leader and ordinary recovery remains available', async () => {
  postGcsResource.mockRejectedValueOnce({ response: { status: 409, data: { detail: 'Select the complete formation.' } } });
  await mount();
  choose(['2']);
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  expect(screen.queryByRole('button', { name: 'Swarm Return' })).not.toBeInTheDocument();
  expect(postGcsResource).not.toHaveBeenCalled();
  expect(screen.getByRole('button', { name: 'Sequential RTL' })).toHaveAttribute('data-targets', '2');
  fireEvent.click(screen.getByRole('button', { name: 'RTL' }));
  expect(within(screen.getByRole('dialog')).getByText('PX4 return destinations')).toBeVisible();
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Confirm Immediate RTL' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toMatchObject({
    mission_type: 104, target_drone_ids: ['2'],
  }));
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  fireEvent.click(screen.getByRole('button', { name: 'Hold all' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback.mock.calls[1][0].target_drone_ids).toEqual(['1', '2', '3']));
});

test.each([1,100])('%i aircraft default to the whole formation with recovery below the roster',async count=>{
  const roster=Array.from({length:count},(_,i)=>({...members[0],hw_id:String(i+1),follow:i?'1':'0'}));
  fetchGcsResource.mockResolvedValue({data:{runtime_mode:'SITL',revision:'same',clusters:[{cluster_id:'1',members:roster}]}});
  render(<SwarmOperations/>);
  await waitFor(()=>expect(screen.getByRole('button',{name:'Choose command aircraft'})).toHaveAttribute('data-recipient-count',String(count)), { timeout: 3000 });
  expect(screen.queryByRole('combobox',{name:'Swarm formation'})).not.toBeInTheDocument();
  const diagram=screen.getByRole('list',{name:'Cluster aircraft'});
  expect(within(diagram).getAllByRole('button', { name: /^H[0-9]/ })).toHaveLength(count);
  expect(within(diagram).getAllByRole('button', { name: /^Actions for H/ })).toHaveLength(count);
  expect(screen.getByRole('button',{name:'Hold all'}).compareDocumentPosition(diagram)&Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy();
});

test('a deliberate cluster change selects only that cluster, not the entire fleet',async()=>{
  fetchGcsResource.mockResolvedValue({data:{runtime_mode:'SITL',revision:'same',clusters:[
    {cluster_id:'1',members}, {cluster_id:'4',members:[{...members[0],hw_id:'4'}]},
  ]}});
  await mount();choose(['2']);
  fireEvent.change(screen.getByRole('combobox',{name:'Swarm formation'}),{target:{value:'4'}});
  await waitFor(()=>expect(screen.getByRole('button',{name:'Choose command aircraft'})).toHaveAttribute('data-recipient-count','1'));
  expect(screen.getByRole('button',{name:'Choose command aircraft'})).toHaveAttribute('title','Command recipients: H4');
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});


test('cached readiness requires no extra acknowledgement for the exact Start scope', async () => {
  targetUnknown = true;
  await mount();
  fireEvent.click(screen.getByRole('button', { name: 'Start Swarm' }));
  const confirm = await screen.findByRole('button', { name: 'Confirm Start Swarm' });
  expect(screen.queryByRole('checkbox', { name: /Continue with unverified/ })).toBeNull();
  expect(confirm).toBeEnabled();
  fireEvent.click(confirm);
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledWith(
    expect.objectContaining({ smart_swarm_start: expect.objectContaining({
      target_hw_ids: ['1', '2', '3'], accept_swarm_readiness_advisories: true,
    }) }), expect.anything(),
  ));
});

function setRejoinEvidence() {
  const report = (phase, received_at_ms) => ({ phase, received_at_ms });
  const now = Date.now();
  runtimeNodes = {
    '1': { has_session: true, command_id: 'original', stale: true, report: report('active', now - 20000) },
    '2': { has_session: true, command_id: 'original', stale: true, review_required: true,
      report: { ...report('review_required', now - 20000), detail: 'Automatic recovery window ended' } },
    '3': { has_session: true, command_id: 'other', report: report('tracking', now) },
  };
}

test('Rejoin reviews only selected followers that require it and preserves the other selections', async () => {
  setRejoinEvidence();
  await mount();
  expect(screen.getByRole('button', { name: 'H2' })).toHaveAccessibleDescription(expect.stringContaining('Rejoin required'));
  expect(screen.getByRole('button', { name: 'H1' })).toHaveAccessibleDescription(expect.stringContaining('Unconfirmed'));
  choose(['3']);
  expect(screen.queryByRole('button', { name: 'Rejoin' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Start Swarm' })).not.toBeInTheDocument();
  const otherActions = screen.getByRole('button', { name: 'Other actions' });
  fireEvent.click(otherActions);
  expect(screen.getByRole('button', { name: 'Start Swarm' })).toBeVisible();
  fireEvent.click(otherActions);
  choose(['2', '3']);
  fireEvent.click(screen.getByRole('button', { name: 'Rejoin' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Rejoin' }));
  expect(dialog.getByText('Rejoin · H2')).toBeVisible();
  expect(dialog.getByText('Automatic recovery window ended')).toBeVisible();
  expect(dialog.getByText('Unchanged · H3')).toBeVisible();
  expect(dialog.getByText(/Leader reference · H1/)).toBeVisible();
  expect(dialog.queryByText(/Already following|Will rejoin/)).toBeNull();
  expect(dialog.queryByText('HEIGHT', { exact: true })).not.toBeInTheDocument();
  expect(dialog.queryByText('Spacing')).not.toBeInTheDocument();
  const confirm = dialog.getByRole('button', { name: 'Confirm Rejoin' });
  await waitFor(() => expect(confirm).toBeEnabled());
  fireEvent.click(confirm);
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toMatchObject({
    mission_type: 2, target_drone_ids: ['2'], smart_swarm_start: { target_hw_ids: ['2'] },
  });
  expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toHaveAttribute('data-recipient-count', '2');
});

test('confirmed grounded aircraft show Takeoff in place of Rejoin', async () => {
  setRejoinEvidence();
  previewMembers = members.map(member => ({ ...member, landed_state: 1, landed_state_age_ms: 0 }));
  await mount();
  expect(screen.queryByRole('button', { name: 'Rejoin' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Takeoff' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Hold all' })).toBeEnabled();
});

test('Rejoin stays available through leader telemetry loss and leaves the rail when the leader lands', async () => {
  jest.useFakeTimers();
  try {
    setRejoinEvidence();
    previewMembers = members.map(member => ({ ...member, landed_state_age_ms: 0 }));
    await mount();
    choose(['2']);
    expect(screen.getByRole('button', { name: 'Rejoin' })).toBeEnabled();
    expect(screen.queryByRole('button', { name: 'Takeoff' })).not.toBeInTheDocument();
    previewMembers = previewMembers.map(member => ({ ...member, available: false }));
    await act(async () => { jest.advanceTimersByTime(16000); });
    expect(screen.getByRole('button', { name: 'Rejoin' })).toBeEnabled();
    expect(screen.queryByRole('button', { name: 'Takeoff' })).not.toBeInTheDocument();
    previewMembers = previewMembers.map(member => member.hw_id === '1'
      ? { ...member, available: true, landed_state: 1, armed: false } : member);
    await act(async () => { jest.advanceTimersByTime(2000); });
    expect(screen.queryByRole('button', { name: 'Rejoin' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start Swarm' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Hold all' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toHaveAttribute('data-recipient-count', '1');
  } finally { jest.useRealTimers(); }
});

test('an unconfirmed Rejoin recovers the original receipt across remount without sending again', async () => {
  setRejoinEvidence();
  const view = render(<SwarmOperations />);
  fireEvent.click(await screen.findByRole('button', { name: 'Rejoin' }));
  const confirm = screen.getByRole('button', { name: 'Confirm Rejoin' });
  await waitFor(() => expect(confirm).toBeEnabled());
  submitCommandWithLifecycleFeedback.mockRejectedValueOnce(Object.assign(new Error('Network Error'), { request: {} }));
  fireEvent.click(confirm);
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Rejoin status unconfirmed'));
  const original = submitCommandWithLifecycleFeedback.mock.calls[0][0];
  view.unmount();
  runtimeNodes = {};
  await mount();
  fireEvent.click(screen.getByRole('button', { name: 'Check Rejoin command' }));
  fireEvent.click(screen.getByRole('button', { name: 'Check command' }));
  await waitFor(() => expect(trackCommandReceipt).toHaveBeenCalledWith(original,
    expect.objectContaining({ command_id: 'recovered' }), expect.anything()));
  expect(fetchGcsResource).toHaveBeenCalledWith('/api/v1/commands/lookup', {
    params: { idempotency_key: original.smart_swarm_start.idempotency_key },
  });
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
});

test('Rejoin reviews current readiness and checks ownership again before sending', async () => {
  setRejoinEvidence();
  targetUnknown = true;
  await mount();
  fireEvent.click(screen.getByRole('button', { name: 'Rejoin' }));
  const confirm = screen.getByRole('button', { name: 'Confirm Rejoin' });
  expect(confirm).toBeEnabled();

  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  targetUnknown = false;
  fireEvent.click(screen.getByRole('button', { name: 'Rejoin' }));
  const ready = screen.getByRole('button', { name: 'Confirm Rejoin' });
  await waitFor(() => expect(ready).toBeEnabled());
  runtimeNodes = { ...runtimeNodes, '2': { ...runtimeNodes['2'], command_id: 'newer' } };
  fireEvent.click(ready);
  expect(await screen.findByRole('alert')).toHaveTextContent('Rejoin targets changed');
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});


test('Rejoin native checks never bypass its command ownership check', async () => {
  setRejoinEvidence();
  targetUnknown = true;
  await mount();
  choose(['2']);
  fireEvent.click(screen.getByRole('button', { name: 'Rejoin' }));
  const confirm = await screen.findByRole('button', { name: 'Confirm Rejoin' });
  expect(confirm).toBeEnabled();
  runtimeNodes = { ...runtimeNodes, '2': { ...runtimeNodes['2'], command_id: 'newer-override' } };
  fireEvent.click(confirm);
  expect(await screen.findByRole('alert')).toHaveTextContent('Rejoin targets changed');
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('a failed managed route remains explicit without silently substituting native RTL', async () => {
  postGcsResource.mockRejectedValueOnce({ response: { status: 409, data: { detail: 'Leader home unavailable.' } } });
  runtimeNodes = { '1': { has_session: true, command_id: 'leader', report: { phase: 'active', received_at_ms: Date.now() } } };
  await mount(); choose(['1', '2']);
  fireEvent.click(screen.getByRole('button', { name: 'Swarm Return' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Leader home unavailable.');
  expect(screen.getByRole('button', { name: 'Retry preview' })).toBeEnabled();
  expect(screen.queryByRole('checkbox', { name: 'Return without formation' })).not.toBeInTheDocument();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('released failures get follower-only retry on the existing leader', async () => {
  previewMembers = members.map(member => ({ ...member, landed_state_age_ms: 1 }));
  runtimeNodes = Object.fromEntries(members.map(({ hw_id }) => [hw_id, {
    command_id: 'first', has_session: true, retry_available: hw_id !== '1',
    report: { phase: hw_id === '1' ? 'active' : 'stopped', received_at_ms: Date.now() },
  }]));
  await mount();
  fireEvent.click(await screen.findByRole('button', { name: 'Rejoin' }));
  fireEvent.click(screen.getByRole('button', { name: 'Confirm Rejoin' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  const command = submitCommandWithLifecycleFeedback.mock.calls[0][0];
  expect(command.target_drone_ids).toEqual(['2', '3']);
  expect(command.smart_swarm_start.target_hw_ids).toEqual(['2', '3']);
});

test('the previous flight does not turn a verified new launch into an unconfirmed Swarm', async () => {
  runtimeNodes = Object.fromEntries(members.map(m => [m.hw_id, {
    command_id: 'takeoff', has_session: true, stale: true, report: null,
  }]));
  previewMembers = members.map(m => ({ ...m, smart_swarm_active: false, last_control_command_id: 'takeoff' }));
  await mount();
  expect(screen.getByRole('button', { name: 'H2' })).toHaveAccessibleDescription(expect.stringContaining('Airborne'));
  expect(screen.queryByText('Unconfirmed')).toBeNull();
  expect(screen.getByRole('button', { name: 'Start Swarm' })).toBeVisible();
});

test('after solo Jog, airborne aircraft with Swarm off offer Start, not formation Return', async () => {
  previewMembers = members.map(m => ({ ...m, smart_swarm_active: false, flight_mode: 0x03040000 }));
  await mount();
  expect(screen.getByText('3 airborne · Swarm off')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Start Swarm' })).toHaveClass('operator-button--primary');
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  expect(screen.queryByRole('button', { name: 'Swarm Return' })).toBeNull();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('the final landing handoff shows one phase while native reports catch up', async () => {
  previewMembers = members.map(m => ({ ...m, landed_state: 4, relative_altitude_m: 0.01 }));
  render(<SwarmOperations />);
  await waitFor(() => expect(screen.getAllByRole('status').some(element => element.textContent === 'Landing')).toBe(true));
  expect(screen.queryByText(/\d+\/3 (engaged|airborne)/)).toBeNull();
  expect(screen.queryByText(/Landing · .* airborne/)).toBeNull();
  expect(screen.getByRole('button', { name: 'Hold all' })).toBeVisible();
});

test('a delayed active flag during acquisition cannot contradict the reporting leader and followers', async () => {
  previewMembers = members.map(m => ({ ...m, smart_swarm_active: false }));
  runtimeNodes = Object.fromEntries(members.map(({ hw_id }) => [hw_id, {
    has_session: true, command_id: 'formation', stale: false,
    report: { phase: hw_id === '1' ? 'active' : 'acquiring', received_at_ms: Date.now() },
  }]));
  await mount();
  expect(screen.getByText('Joining formation')).toBeVisible();
  expect(screen.queryByText(/Swarm off/)).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Start Swarm' })).not.toBeInTheDocument();
});

test('one recovering follower keeps Return primary for the active formation', async () => {
  runtimeNodes = Object.fromEntries(members.map(({ hw_id }) => [hw_id, {
    has_session: true, command_id: 'formation', stale: false,
    report: { phase: hw_id === '2' ? 'acquiring' : 'active', received_at_ms: Date.now() },
  }]));
  await mount();
  expect(screen.getByRole('button', { name: 'Swarm Return' })).toHaveClass('operator-button--primary');
  expect(screen.getByRole('button', { name: 'H2' })).toHaveAccessibleDescription(expect.stringContaining('Joining'));
  expect(screen.queryByRole('button', { name: 'Rejoin' })).toBeNull();
});

test('RTL retains the reduced launch roster while the Takeoff receipt is pending', async () => {
  previewMembers = members.map(m => ({ ...m, armed: false, landed_state: 1 }));
  let receipt;
  submitCommandWithLifecycleFeedback.mockImplementationOnce(() => new Promise(resolve => { receipt = resolve; }));
  await mount();
  fireEvent.click(screen.getByRole('button', { name: 'Takeoff' }));
  fireEvent.click(screen.getByRole('checkbox', { name: /Include H2/ }));
  const launch = screen.getByRole('button', { name: /^Arm & take off/ });
  await waitFor(() => expect(launch).toBeEnabled());
  fireEvent.click(launch);
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toHaveAttribute('data-recipient-count', '2');
  fireEvent.click(screen.getByRole('button', { name: 'RTL' }));
  expect(screen.getByText('2/3 aircraft')).toBeInTheDocument();
  submitCommandWithLifecycleFeedback.mockRejectedValueOnce(new Error('Override unavailable'));
  fireEvent.click(screen.getByRole('button', { name: 'Confirm Immediate RTL' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(2));
  expect(submitCommandWithLifecycleFeedback.mock.calls[1][0].target_drone_ids).toEqual(['1', '3']);
  await act(async () => receipt({ command_id: 'accepted', accepted_for_tracking: true }));
  expect(screen.getByRole('region', { name: 'Takeoff progress' })).toBeInTheDocument();
});

test.each([2, 3])('More reviews the remaining grounded aircraft separately with %i in To', async count => {
  previewMembers = members.map(m => m.hw_id === '3' ? { ...m, armed: false, landed_state: 1 } : m);
  await mount();
  if (count === 2) choose(['1', '2']);
  fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  fireEvent.click(screen.getByRole('button', { name: /Takeoff remaining · H3/ }));
  const review = within(screen.getByRole('dialog', { name: 'Takeoff' }));
  expect(review.getByRole('checkbox', { name: /Include H3/ })).toBeChecked();
  expect(review.queryByRole('checkbox', { name: /Include H1/ })).toBeNull();
  fireEvent.click(review.getByRole('button', { name: 'Cancel' }));
  expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toHaveAttribute('data-recipient-count', String(count));
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('an accepted follower opening its controller cannot be offered a second Start or Rejoin', async () => {
  runtimeNodes = Object.fromEntries(members.map(({ hw_id }) => [hw_id, {
    has_session: true, command_id: 'formation', stale: false,
    starting: hw_id === '2', report: hw_id === '2' ? null : { phase: 'active', received_at_ms: Date.now() },
  }]));
  previewMembers = members.map(m => ({ ...m, smart_swarm_active: m.hw_id !== '2', last_control_command_id: 'formation' }));
  await mount();
  expect(screen.getByRole('button', { name: 'Swarm Return' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'H2' })).toHaveAccessibleDescription(expect.stringContaining('Joining'));
  expect(screen.queryByText('Independent')).toBeNull();
  expect(screen.queryByRole('button', { name: /^(Rejoin|Start Swarm)$/ })).toBeNull();
});

test('one altitude column switches datum without changing the command selection or substituting missing data', async () => {
  previewMembers = members.map(m => ({ ...m, relative_altitude_m: 7, position_alt: m.hw_id === '2' ? null : 161.74 }));
  await mount();
  const rel = screen.getByRole('button', { name: /REL · Show altitude/ });
  expect(screen.getAllByLabelText('Relative altitude')[0]).toHaveTextContent('7.0 m');
  fireEvent.click(rel);
  expect(screen.getAllByLabelText('MSL altitude')[0]).toHaveTextContent('161.7 m');
  expect(screen.getAllByLabelText('MSL altitude')[1]).toHaveTextContent('—');
  expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toHaveAttribute('data-recipient-count', '3');
  fireEvent.click(screen.getByRole('button', { name: /MSL · Show height/ }));
  expect(screen.getAllByLabelText('Relative altitude')[1]).toHaveTextContent('7.0 m');
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('opening aircraft flight controls only inspects the requested aircraft', async () => {
  const consume = jest.fn();
  render(<SwarmOperations aircraftIntent={{ action: 'inspect', id: '2' }} onAircraftIntentConsumed={consume} />);
  await waitFor(() => expect(consume).toHaveBeenCalledTimes(1));
  expect(screen.getByRole('button', { name: 'H2' })).toHaveAttribute('aria-pressed', 'true');
  expect(screen.getByRole('button', { name: 'Choose command aircraft' })).toHaveAttribute('data-recipient-count', '3');
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('accepted Start replaces the older Swarm off preview immediately, without a second submission', async () => {
  previewMembers = members.map(m => ({ ...m, smart_swarm_active: false, flight_mode: 0x03040000 }));
  submitCommandWithLifecycleFeedback.mockResolvedValueOnce({ command_id: 'accepted', accepted_for_tracking: true });
  await mount();
  fireEvent.click(screen.getByRole('button', { name: 'Start Swarm' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Confirm Start Swarm' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(screen.getByText('Joining formation')).toBeVisible();
  expect(screen.queryByText(/Swarm off/)).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Start Swarm' })).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Hold all' })).toBeVisible();
  await screen.findByRole('button', { name: 'Start Swarm' }, { timeout: 4000 });
  expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1);
});

test.each([{ targetDrones: ['3'] }, { targetDrones: ['1', '2', '3'] }])(
  'a delayed outsider in a starting session cannot hide Return for the active pair ($targetDrones)', async ({ targetDrones }) => {
    previewMembers = members.map(m => m.hw_id === '3' ? { ...m, available: false } : m);
    runtimeNodes = Object.fromEntries(members.map(({ hw_id }) => [hw_id, {
      command_id: targetDrones.includes(hw_id) ? 'starting' : 'active-pair',
      has_session: true, stale: hw_id === '3',
      report: hw_id === '3' ? null : { phase: hw_id === '1' ? 'active' : 'tracking', received_at_ms: Date.now() },
    }]));
    mockMonitors.push({ commandId: 'starting', missionType: 2, targetDrones,
      updatedAtMs: Date.now(), swarmRuntime: { state: 'starting', active_hw_ids: [] } });
    await mount();
    choose(['1', '2']);
    expect(screen.getByRole('button', { name: 'Swarm Return' })).toBeEnabled();
    expect(screen.queryByText('Joining formation')).not.toBeInTheDocument();
    expect(screen.getByText('In formation')).toBeVisible();
  });

test.each([
  ['Start Swarm', 'Confirm Start Swarm', 2],
  ['Hold selection', 'Confirm Hold selection', 102],
  ['Land here', 'Confirm Land here', 101],
  ['RTL', 'Confirm Immediate RTL', 104],
])('%s keeps the reviewed pair when a third aircraft is starting separately', async (action, confirm, mission) => {
  previewMembers = members.map(m => m.hw_id === '3' ? { ...m, available: false } : m);
  mockMonitors.push({ commandId: 'separate-start', missionType: 2, targetDrones: ['3'], updatedAtMs: Date.now(),
    swarmRuntime: { state: 'starting', active_hw_ids: [] } });
  await mount();
  choose(['1', '2']);
  expect(screen.getByRole('button', { name: 'Start Swarm' })).toBeEnabled();
  if (mission === 102) fireEvent.click(screen.getByRole('button', { name: 'Other actions' }));
  fireEvent.click(screen.getByRole('button', { name: action }));
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: confirm }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0]).toMatchObject({
    mission_type: mission, target_drone_ids: ['1', '2'],
  });
});

test('Other actions opens beside its trigger and closes without sending a command', async () => {
  await mount();
  const button = screen.getByRole('button', { name: 'Other actions' });
  fireEvent.click(button);
  const panel = screen.getByRole('group', { name: 'Other actions' });
  expect(button).toHaveAttribute('aria-controls', panel.id);
  expect(within(panel).getByRole('link', { name: 'Globe' })).toBeVisible();
  fireEvent.keyDown(document, { key: 'Escape' });
  expect(button).toHaveFocus();
  expect(panel).not.toBeInTheDocument();
  fireEvent.click(button);
  fireEvent.click(document.body);
  expect(button).toHaveAttribute('aria-expanded', 'false');
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('Return stays primary beside a reviewed Rejoin for the interrupted follower only', async () => {
  setRejoinEvidence();
  runtimeNodes['1'] = { has_session: true, command_id: 'original', report: { phase: 'active', received_at_ms: Date.now() } };
  await mount();
  expect(screen.getByRole('button', { name: 'Swarm Return' })).toHaveClass('operator-button--primary');
  const rejoin = screen.getByRole('button', { name: 'Rejoin' });
  expect(rejoin).toHaveClass('operator-button--ghost');
  fireEvent.click(rejoin);
  expect(await screen.findByText('Rejoin · H2')).toBeVisible();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test.each([true, false])('failed handoff explains unavailable Rejoin, stale report %s', async stale => {
  previewMembers = members.map(m => ({ ...m, last_control_command_id: 'flight', smart_swarm_active: m.hw_id !== '3' }));
  runtimeNodes = Object.fromEntries(members.map(({ hw_id }) => [hw_id, {
    command_id: 'flight', has_session: true, stale: hw_id === '3' && stale,
    report: { phase: hw_id === '3' ? 'failed' : 'active', received_at_ms: Date.now() },
  }]));
  await mount();
  expect(screen.getByRole('button', { name: 'Swarm Return' })).toBeEnabled();
  const status = screen.getByRole('button', { name: 'Rejoin status' });
  expect(status).toHaveAttribute('data-rejoin-attention', 'true');
  fireEvent.click(status);
  expect(await screen.findByRole('dialog', { name: 'Rejoin status' })).toHaveTextContent('H3 · Check mode');
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  const follower = screen.getByRole('button', { name: 'H3' });
  expect(follower).toHaveAccessibleDescription(expect.stringContaining('Check mode'));
  fireEvent.click(follower);
  expect(await screen.findByText(/Rejoin unavailable/)).toBeVisible();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

test('Rejoin stays in place and explains a healthy formation without sending Start', async () => {
  runtimeNodes = Object.fromEntries(members.map(({ hw_id }) => [hw_id, {
    command_id: 'flight', has_session: true, report: { phase: 'active', received_at_ms: Date.now() },
  }]));
  await mount();
  const status = screen.getByRole('button', { name: 'Rejoin status' });
  expect(status).toHaveAttribute('data-rejoin-attention', 'false');
  fireEvent.click(status);
  expect(await screen.findByRole('dialog', { name: 'Rejoin status' })).toHaveTextContent('All selected followers are following');
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
});

function stoppedInHold() {
  previewMembers = members.map(m => ({ ...m, last_control_command_id: 'flight', smart_swarm_active: m.hw_id !== '3',
    flight_mode: m.hw_id === '3' ? 0x03040000 : 196608 }));
  runtimeNodes = Object.fromEntries(members.map(({ hw_id, follow }) => [hw_id, {
    command_id: 'flight', has_session: true, stale: hw_id === '3',
    report: { phase: hw_id === '3' ? 'failed' : 'active', revision: 'same', follow,
      role: hw_id === '1' ? 'leader' : 'follower', received_at_ms: Date.now() },
  }]));
}

test('live Hold after a failed handoff offers an explicit new Start for H3 alone', async () => {
  stoppedInHold();
  await mount();
  expect(screen.getByRole('button', { name: 'Swarm Return' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Rejoin' }));
  expect(screen.getByText('Rejoin · H3')).toBeVisible();
  expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  fireEvent.click(await screen.findByRole('button', { name: 'Confirm Rejoin' }));
  await waitFor(() => expect(submitCommandWithLifecycleFeedback).toHaveBeenCalledTimes(1));
  expect(submitCommandWithLifecycleFeedback.mock.calls[0][0].target_drone_ids).toEqual(['3']);
});

test.each([{ flight_mode: 0x05040000 }, { available: false }, { smart_swarm_active: true },
  { last_control_command_id: 'newer' }, { landed_state_age_ms: 99999 }])(
  'a change during Rejoin review cancels a late Hold retry %j', async change => {
    stoppedInHold();
    await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Rejoin' }));
    const confirm = await screen.findByRole('button', { name: 'Confirm Rejoin' });
    previewMembers = previewMembers.map(m => m.hw_id === '3' ? { ...m, ...change } : m);
    fireEvent.click(confirm);
    expect(await screen.findByRole('alert')).toHaveTextContent('Rejoin targets changed');
    expect(submitCommandWithLifecycleFeedback).not.toHaveBeenCalled();
  });
