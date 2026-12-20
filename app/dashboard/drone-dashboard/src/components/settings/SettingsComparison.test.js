import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import SettingsComparison from './SettingsComparison';
import { getFleetNodeEnvResponse, getModeSettingsPreset, getSettingsUpgrade } from '../../services/gcsApiService';
import { listFleetCandidates } from '../../services/fleetEnrollmentApiService';
jest.mock('../../services/gcsApiService', () => ({ getFleetNodeEnvResponse:jest.fn(), getModeSettingsPreset:jest.fn(), getSettingsUpgrade:jest.fn() }));
jest.mock('../../services/fleetEnrollmentApiService', () => ({ listFleetCandidates:jest.fn() }));
const field = {name:'TEST', title:'Example field', value_type:'integer', scope:'node', default:4};
const candidates = [1,2].map(n => ({hw_id:n,node_uuid:`node-${n}`,candidate_id:`sitl:node-${n}`,hostname:`fixture-${n}`,runtime_mode:'sitl',registration_state:'accepted'}));
async function open() {
  render(<SettingsComparison registry={[field]}/>);
  const summary=screen.getByText('Compare settings'); summary.parentElement.open=true; fireEvent(summary.parentElement,new Event('toggle'));
  return screen.findByRole('button',{name:'Compare settings'});
}
beforeEach(() => jest.clearAllMocks());
test('reads both mode presets without switching, refuses a missing comparison side, and discards a late read on source change', async () => {
  const action=await open();
  getModeSettingsPreset.mockImplementation(async mode => ({data:{project_id:mode,project_name:mode,settings:[field],profile:{scope:'node',entries:{TEST:mode === 'real' ? '1':'2'}}}}));
  fireEvent.click(action);
  expect(await screen.findByText('Example field · Changed')).toBeInTheDocument();
  expect(getModeSettingsPreset.mock.calls.map(call=>call[0])).toEqual(['real','sitl']);
  getModeSettingsPreset.mockResolvedValue({data:null}); fireEvent.click(action);
  expect(await screen.findByRole('alert')).toHaveTextContent('unavailable');
  let done; getModeSettingsPreset.mockImplementation(()=>new Promise(resolve=>{done=resolve})); fireEvent.click(action);
  fireEvent.change(screen.getByLabelText('Compare'),{target:{value:'upgrade'}}); done({data:null});
  await waitFor(()=>expect(screen.queryByRole('alert')).toBeNull());
});
test('compares two accepted aircraft by full identity, rejecting a different UUID at the selected hardware slot', async () => {
  listFleetCandidates.mockResolvedValue({data:{candidates}}); const action=await open();
  fireEvent.change(screen.getByLabelText('Compare'),{target:{value:'aircraft'}});
  await screen.findAllByText('H1 · fixture-1');
  for(const [i,name] of ['First aircraft','Second aircraft'].entries()) fireEvent.change(screen.getByLabelText(name),{target:{value:candidates[i].candidate_id}});
  getFleetNodeEnvResponse.mockImplementation(async n=>({data:{hw_id:n,node_uuid:`node-${n}`,revision:'r',summary:{runtime_mode:'sitl'},values:[{...field,value:n,value_present:true}]}}));
  fireEvent.click(action);expect(await screen.findByText('Example field · Changed')).toBeInTheDocument();
  getFleetNodeEnvResponse.mockImplementation(async n=>({data:{hw_id:n,node_uuid:'wrong',revision:'r',summary:{runtime_mode:'sitl'},values:[]}}));
  fireEvent.click(action);expect(await screen.findByRole('alert')).toHaveTextContent('identity');expect(screen.queryByText('Example field · Changed')).toBeNull();
});
test('shows unavailable historical defaults on a station without a verified reference',async()=>{
  const action=await open(); fireEvent.change(screen.getByLabelText('Compare'),{target:{value:'upgrade'}});
  getSettingsUpgrade.mockResolvedValue({data:{current:null,rows:[]}}); fireEvent.click(action);
  expect(await screen.findByRole('alert')).toHaveTextContent('Verified software defaults unavailable');
});
