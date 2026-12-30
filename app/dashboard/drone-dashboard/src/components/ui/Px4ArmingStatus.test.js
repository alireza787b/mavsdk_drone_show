import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { Px4ArmingDetails } from './Px4ArmingStatus';
import { fetchGcsResource } from '../../services/gcsApiService';

jest.mock('../../services/gcsApiService', () => ({ fetchGcsResource: jest.fn() }));

test('an unavailable report retains expanded historical reasons without refetching on recovery', async () => {
  const verdict = { label: 'PX4 cannot arm', mode: 'Hold', revision: 'source-revision' };
  fetchGcsResource.mockResolvedValue({ data: {
    revision: verdict.revision,
    mode_problems: [{ message: 'No valid position estimate', description: 'Details from PX4' }],
  } });
  const { rerender } = render(<Px4ArmingDetails hwId="3" verdict={verdict} />);
  fireEvent.click(await screen.findByText('No valid position estimate'));
  expect(screen.getByText('Details from PX4')).toBeVisible();

  rerender(<Px4ArmingDetails hwId="3" verdict={null} />);
  expect(screen.getByText('PX4 report unavailable')).toBeVisible();
  expect(screen.getByText('Last reported · Hold')).toBeVisible();
  expect(screen.getByText('Details from PX4')).toBeVisible();

  rerender(<Px4ArmingDetails hwId="3" verdict={verdict} />);
  expect(screen.getByText('PX4 cannot arm · Hold')).toBeVisible();
  expect(screen.getByText('Details from PX4')).toBeVisible();
  expect(screen.queryByText('Last reported · Hold')).not.toBeInTheDocument();
  expect(fetchGcsResource).toHaveBeenCalledTimes(1);
  rerender(<Px4ArmingDetails hwId="2" verdict={null} />);
  expect(screen.queryByText('No valid position estimate')).not.toBeInTheDocument();
});

test('unavailable cached reasons can be retried without losing the current verdict', async () => {
  const verdict = { can_arm: false, label: 'PX4 cannot arm', mode: 'Hold', revision: 'source-revision' };
  const refresh = jest.fn();
  fetchGcsResource.mockRejectedValueOnce(new Error('Timeout')).mockResolvedValueOnce({ data: {
    revision: verdict.revision,
    mode_problems: [{ message: 'No valid position estimate' }],
  } });
  render(<Px4ArmingDetails hwId="3" verdict={verdict} refresh={refresh} />);
  expect(screen.getByText('Loading PX4 reasons…')).toBeVisible();
  expect(await screen.findByText('PX4 reasons unavailable')).toBeVisible();
  expect(screen.getByText('PX4 cannot arm · Hold')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Recheck PX4 report' }));
  expect(refresh).toHaveBeenCalledTimes(1);
  expect(await screen.findByText('No valid position estimate')).toBeVisible();
  expect(screen.queryByText('PX4 reasons unavailable')).not.toBeInTheDocument();
});

test('one automatic retry reads reasons again even if the report revision is unchanged', async () => {
  const verdict = { label: 'PX4 can arm', mode: 'Hold', revision: 'same' };
  const refresh = jest.fn();
  fetchGcsResource.mockClear().mockRejectedValueOnce(new Error('Timeout'))
    .mockResolvedValueOnce({ data: { revision: 'same', mode_problems: [] } });
  render(<Px4ArmingDetails hwId="3" verdict={verdict} refresh={refresh} />);
  expect(await screen.findByText('No reported issues', {}, { timeout: 3500 })).toBeVisible();
  expect(refresh).toHaveBeenCalledTimes(1);
  expect(fetchGcsResource).toHaveBeenCalledTimes(2);
});


test('reasons from an earlier controller boot cannot appear as the current report', async () => {
  const verdict = { label: 'PX4 cannot arm', mode: 'Hold', revision: 'same' };
  fetchGcsResource.mockReset().mockResolvedValueOnce({ data: {
    revision: 'same', mode_problems: [{ message: 'Old boot reason' }],
  } }).mockImplementationOnce(() => new Promise(() => {}));
  const { rerender } = render(<Px4ArmingDetails hwId="3" verdict={verdict} observation={{ node_boot_status: { boot_id: 'a' } }} />);
  expect(await screen.findByText('Old boot reason')).toBeVisible();
  rerender(<Px4ArmingDetails hwId="3" verdict={verdict} observation={{ node_boot_status: { boot_id: 'b' } }} />);
  expect(screen.queryByText('Old boot reason')).not.toBeInTheDocument();
  expect(screen.getByText('Loading PX4 reasons…')).toBeVisible();
});

test('PX4 can allow arming and still report a link advisory', async () => {
  const verdict = { label: 'PX4 can arm', can_arm: true, mode: 'Hold', revision: 'link' };
  fetchGcsResource.mockResolvedValue({ data: {
    revision: 'link', mode_problems: [{ message: 'No connection to the ground control station' }],
  } });
  render(<Px4ArmingDetails hwId="3" verdict={verdict} />);
  expect(await screen.findByText('PX4 advisories · arming allowed')).toBeVisible();
  expect(screen.getByText('No connection to the ground control station')).toBeVisible();
});
