import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import AircraftRecoveryDialog from './AircraftRecoveryDialog';
import AircraftConfigurationStatus from './AircraftConfigurationStatus';
import {
  confirmAircraftConfigurationRecovery, getEnrollmentDecision, readAircraftConfigurationRecovery,
} from '../../services/fleetEnrollmentApiService';

jest.mock('../../services/fleetEnrollmentApiService');
jest.mock('../../utilities/browserUuid', () => ({ browserUuid: () => '11111111-2222-4333-8444-555555555555' }));

const review = { candidate_id: 'node-21', node_uuid: 'uuid-21', hw_id: '21', runtime_mode: 'real',
  review: 'a'.repeat(64), project_id: 'fixture-project', workspace_generation: 2, machine_token_id: 'tok_aaaaaaaaaaaaaaaa' };
const receipt = {
  ...review, intent_id: '22222222-2222-4222-8222-222222222222', deployment_id: 'station',
  revision: 3, digest: 'b'.repeat(64), request_id: '11111111-2222-4333-8444-555555555555',
};
const props = { candidateId: review.candidate_id, nodeUuid: review.node_uuid, hwId: review.hw_id,
  runtimeMode: review.runtime_mode, operatorId: 'admin', onClose: jest.fn(), onSaved: jest.fn() };
const requestId = '11111111-2222-4333-8444-555555555555';
const click = name => fireEvent.click(screen.getByRole('button', { name }));
beforeEach(() => {
  jest.resetAllMocks();
  sessionStorage.clear();
  readAircraftConfigurationRecovery.mockResolvedValue({ data: review });
});

test('an uncertain recovery is checked after remount with the same revision and UUID', async () => {
  confirmAircraftConfigurationRecovery.mockRejectedValueOnce(new Error('Lost reply')).mockResolvedValueOnce({ data: receipt });
  const first = render(<AircraftRecoveryDialog {...props} />);
  await screen.findByText('fixture-project');
  click('Confirm recovery');
  await screen.findByText(/Recovery unconfirmed/);
  const original = confirmAircraftConfigurationRecovery.mock.calls[0];
  expect(original.slice(0, 3)).toEqual([review.candidate_id, review.review, { request_id: requestId }]);
  first.unmount();

  getEnrollmentDecision.mockResolvedValueOnce({ data: { request_id: requestId, candidate_id: review.candidate_id, action: 'recover' } });
  render(<AircraftRecoveryDialog {...props} />);
  fireEvent.click(await screen.findByRole('button', { name: 'Check recovery' }));
  expect(await screen.findByText('Recovery reviewed · Revision 3')).toBeVisible();
  expect(getEnrollmentDecision).toHaveBeenCalledWith(review.candidate_id, requestId, expect.any(AbortSignal));
  expect(confirmAircraftConfigurationRecovery.mock.calls[1].slice(0, 3)).toEqual(original.slice(0, 3));
  expect(screen.queryByRole('button', { name: 'Copy repair command' })).not.toBeInTheDocument();
});

test('credential review takes a record ID and offers a repair command only from scoped recovery evidence', async () => {
  const credential = 'tok_bbbbbbbbbbbbbbbb';
  confirmAircraftConfigurationRecovery.mockResolvedValueOnce({ data: { ...receipt, machine_token_id: credential } });
  render(<AircraftRecoveryDialog {...props} allowCredentialChange repairEvidence={{ ...review, delivery_state: 'review_required' }} />);
  await screen.findByText('fixture-project');
  fireEvent.click(screen.getByText('Replace machine credential'));
  const input = screen.getByRole('textbox', { name: 'New token record ID' });
  fireEvent.change(input, { target: { value: 'not-a-token-record-id' } });
  expect(screen.getByRole('button', { name: 'Confirm recovery' })).toBeDisabled();
  fireEvent.change(input, { target: { value: credential } });
  click('Confirm recovery');
  expect(await screen.findByRole('button', { name: 'Copy repair command' })).toBeVisible();
  expect(screen.getByText(/render_companion_service.py repair-configuration/)).toHaveTextContent(receipt.intent_id);
  expect(confirmAircraftConfigurationRecovery).toHaveBeenCalledWith(review.candidate_id, review.review,
    { request_id: requestId, machine_token_id: credential }, expect.any(AbortSignal));
});

test('reports separate observed versions and requires the same scope before labelling old content equivalent', () => {
  const version = { digest: 'b'.repeat(64), scope: { deployment_id: 'station', project_id: 'project', incarnation: 'fixture' } };
  const evidence = {
    state: 'active', scope: version.scope,
    desired: { ...version, revision: 4 }, selected: { ...version, revision: 4 },
    running: { ...version, revision: 3, boot_id: 'boot' },
  };
  const { rerender } = render(<AircraftConfigurationStatus evidence={evidence} current />);
  expect(screen.getByText('Equivalent')).toBeVisible();
  expect(within(screen.getByText('Configuration').closest('details')).getByText('Revision 3')).toBeInTheDocument();
  rerender(<AircraftConfigurationStatus evidence={{ ...evidence, running: { ...evidence.running, scope: { ...version.scope, project_id: 'old' } } }} current />);
  expect(screen.queryByText('Equivalent')).not.toBeInTheDocument();
  rerender(<AircraftConfigurationStatus evidence={evidence} current={false} />);
  expect(screen.getByText('Last observed')).toBeVisible();
  rerender(<AircraftConfigurationStatus evidence={null} current />);
  expect(screen.getAllByText('Unknown')).toHaveLength(4);
});
