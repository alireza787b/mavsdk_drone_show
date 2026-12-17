import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

import PrecisionMoveDialog from './PrecisionMoveDialog';
import { getFleetNodeEnvResponse, getPrecisionMovePolicyResponse } from '../services/gcsApiService';

jest.mock('../services/gcsApiService', () => ({
  ...jest.requireActual('../services/gcsApiService'),
  getPrecisionMovePolicyResponse: jest.fn(),
  getFleetNodeEnvResponse: jest.fn(),
}));

function nativePolicy(hwId = '7', overrides = {}) {
  const values = {
        MDS_PRECISION_MOVE_DEFAULT_SPEED_MPS: '1.5',
        MDS_PRECISION_MOVE_DEFAULT_POSITION_TOLERANCE_M: '0.2',
        MDS_PRECISION_MOVE_DEFAULT_YAW_TOLERANCE_DEG: '6',
        MDS_PRECISION_MOVE_DEFAULT_SETTLE_TIME_SEC: '1.2',
        MDS_PRECISION_MOVE_DEFAULT_TIMEOUT_SEC: '40',
        MDS_PRECISION_MOVE_MAX_TRANSLATION_M: '120',
        MDS_PRECISION_MOVE_MAX_SPEED_MPS: '6',
        MDS_PRECISION_MOVE_MAX_VERTICAL_SPEED_MPS: '1.5',
        MDS_PRECISION_MOVE_MAX_ACCELERATION_MPS2: '2',
        MDS_PRECISION_MOVE_MAX_JERK_MPS3: '4',
        MDS_PRECISION_MOVE_SETTLE_SPEED_MPS: '0.1',
        MDS_PRECISION_MOVE_POSITION_GAIN: '0.5',
        MDS_PRECISION_MOVE_VELOCITY_DAMPING_GAIN: '0.35',
        MDS_PRECISION_MOVE_MIN_POSITION_TOLERANCE_M: '0.05',
        MDS_PRECISION_MOVE_MAX_TIMEOUT_SEC: '180',
        MDS_PRECISION_MOVE_MIN_AIRBORNE_ALTITUDE_M: '0.4',
        MDS_PRECISION_MOVE_CONTROL_RATE_HZ: '10',
      };
  return { hw_id: hwId, revision: 'native-settings-r1', values: Object.entries({ ...values, ...overrides })
    .map(([name, value]) => ({ name, effective_value: value, effective_source: 'running_companion',
      value_type: 'float', ...(name.endsWith('VELOCITY_DAMPING_GAIN') ? { minimum: 0 } : name.endsWith('CONTROL_RATE_HZ') ? { minimum: 2 } : { exclusive_minimum: 0 }) })) };
}

describe('PrecisionMoveDialog', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    getPrecisionMovePolicyResponse.mockResolvedValue({
      data: {
        action: 'precision_move',
        defaults: {
          speed_m_s: 1,
          position_tolerance_m: 0.15,
          yaw_tolerance_deg: 5,
          settle_time_sec: 1,
          timeout_sec: 30,
        },
        limits: {
          max_translation_m: 100,
          max_speed_m_s: 5,
          min_position_tolerance_m: 0.05,
          max_timeout_sec: 180,
          min_airborne_altitude_m: 0.3,
          control_rate_hz: 10,
        },
        execution: {
          supported_frames: ['body', 'ned'],
          supported_yaw_modes: ['hold_current', 'relative_delta', 'absolute_heading'],
          hold_mode: 'px4_hold',
          immediate_only: true,
          requires_airborne: true,
          requires_local_position: true,
        },
      },
    });
    getFleetNodeEnvResponse.mockResolvedValue({ data: { values: [] } });
  });

  function renderDialog(overrides = {}) {
    return render(
      <PrecisionMoveDialog
        isOpen
        targetLabel="2 selected drones"
        targetDescriptor="Selected drones: 1, 2"
        targetCount={2}
        liveMonitor={{
          commandLabel: 'Precision Move',
          isTerminal: false,
          acks: { accepted: 2, expected: 2 },
          progress: {
            label: 'Execution in progress',
            message: 'Move is active on 2 drone(s).',
            stage: 'executing',
            active: 2,
            completed: 0,
          },
        }}
        submitting={false}
        onClose={jest.fn()}
        onEditTargetScope={jest.fn()}
        onSubmit={jest.fn()}
        onSubmitHold={jest.fn()}
        {...overrides}
      />
    );
  }

  it('loads runtime defaults and exposes manual tuning when expanded', async () => {
    await act(async () => {
      renderDialog();
    });

    await waitFor(() => expect(getPrecisionMovePolicyResponse).toHaveBeenCalledTimes(1));
    expect(screen.getByRole('status', { name: 'Move status' })).toHaveTextContent('Execution in progress');
    expect(screen.getByDisplayValue('Aircraft-relative')).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Planned' })).toBeChecked();

    fireEvent.click(screen.getByText('Tuning'));
    expect(await screen.findByText('Default speed')).toBeVisible();

    fireEvent.click(screen.getByText(/manual values/i));

    expect(screen.getByLabelText(/forward \(\+\) \/ back \(-\)/i)).toBeInTheDocument();
  });

  it('uses verified aircraft policy values when the selected node reports them', async () => {
    getFleetNodeEnvResponse.mockResolvedValue({ data: nativePolicy() });
    await act(async () => { renderDialog({ targetHwId: '7' }); });
    await waitFor(() => expect(getFleetNodeEnvResponse).toHaveBeenCalledWith('7', expect.objectContaining({ signal: expect.anything() })));
    fireEvent.click(screen.getByText('Tuning'));
    expect(await screen.findByText('Default speed')).toBeVisible();
    expect(screen.getByText('1.5 m/s')).toBeVisible();
    expect(screen.getByText('120 m')).toBeVisible();
    expect(screen.getByText('Aircraft policy verified')).toBeVisible();
  });

  it.each([null, '', false, [], {}, 'NaN'])('does not certify an invalid native scalar %p', async raw => {
    getFleetNodeEnvResponse.mockResolvedValue({ data: nativePolicy('7', { MDS_PRECISION_MOVE_DEFAULT_SPEED_MPS: raw }) });
    await act(async () => { renderDialog({ targetHwId: '7' }); });
    fireEvent.click(screen.getByText('Tuning'));
    expect(screen.queryByText('Aircraft policy verified')).not.toBeInTheDocument();
    expect(screen.getByText('Aircraft policy is unavailable; showing station defaults.')).toBeVisible();
  });

  it('rejects a foreign or unverified receipt instead of relabelling it as the selected aircraft', async () => {
    getFleetNodeEnvResponse.mockResolvedValue({ data: nativePolicy('8') });
    await act(async () => { renderDialog({ targetHwId: '7' }); });
    fireEvent.click(screen.getByText('Tuning'));
    expect(screen.queryByText('Aircraft policy verified')).not.toBeInTheDocument();
    expect(screen.getByText('Aircraft policy is unavailable; showing station defaults.')).toBeVisible();
  });

  it.each(['missing_revision', 'missing_source', 'missing_value', 'old_endpoint', 'offline', 'inconsistent'])('keeps unavailable %s policy advisory and leaves commands usable', async scenario => {
    const receipt = nativePolicy();
    if (scenario === 'missing_revision') receipt.revision = null;
    if (scenario === 'missing_source') delete receipt.values[0].effective_source;
    if (scenario === 'missing_value') receipt.values.pop();
    if (scenario === 'inconsistent') receipt.values[0].effective_value = '20';
    if (scenario === 'offline') getFleetNodeEnvResponse.mockRejectedValue(new Error('offline'));
    else getFleetNodeEnvResponse.mockResolvedValue({ data: scenario === 'old_endpoint' ? {} : receipt });
    const onSubmit = jest.fn().mockResolvedValue(true);
    await act(async () => { renderDialog({ targetHwId: '7', onSubmit }); });
    fireEvent.click(screen.getByText('Tuning'));
    expect(screen.getByText('Aircraft policy is unavailable; showing station defaults.')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Dispatch Hold' })).toBeEnabled();
    fireEvent.click(screen.getByRole('button', { name: 'Forward 1 m' }));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Send move' })); });
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0][0].precision_move).not.toHaveProperty('timeout_sec');
  });

  it('accepts zero damping and preserves an explicit operator speed over a verified default', async () => {
    getFleetNodeEnvResponse.mockResolvedValue({ data: nativePolicy('7', { MDS_PRECISION_MOVE_VELOCITY_DAMPING_GAIN: '0' }) });
    const onSubmit = jest.fn().mockResolvedValue(true);
    await act(async () => { renderDialog({ targetHwId: '7', onSubmit }); });
    fireEvent.click(screen.getByText('Tuning'));
    expect(screen.getByText('Aircraft policy verified')).toBeVisible();
    fireEvent.change(screen.getByLabelText('Approach speed (m/s)'), { target: { value: '0.7' } });
    fireEvent.click(screen.getByRole('button', { name: 'Forward 1 m' }));
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Send move' })); });
    expect(onSubmit.mock.calls[0][0].precision_move).toMatchObject({ speed_m_s: 0.7, timeout_sec: 40 });
  });

  it('refreshes for target changes and ignores the earlier target response', async () => {
    let finishOld;
    getFleetNodeEnvResponse.mockImplementation(id => id === '7'
      ? new Promise(resolve => { finishOld = resolve; })
      : Promise.resolve({ data: nativePolicy('8', { MDS_PRECISION_MOVE_DEFAULT_SPEED_MPS: '2.5' }) }));
    let view;
    await act(async () => { view = renderDialog({ targetHwId: '7' }); });
    await act(async () => { view.rerender(<PrecisionMoveDialog isOpen targetHwId="8" targetLabel="Second"
      targetDescriptor="H8" targetCount={1} onClose={jest.fn()} onEditTargetScope={jest.fn()}
      onSubmit={jest.fn()} onSubmitHold={jest.fn()} />); });
    expect(getFleetNodeEnvResponse.mock.calls.some(args => args[0] === '8')).toBe(true);
    await act(async () => { finishOld({ data: nativePolicy('7') }); });
    fireEvent.click(screen.getByText('Tuning'));
    expect(screen.getByText('2.5 m/s')).toBeVisible();
    expect(screen.queryByText('1.5 m/s')).not.toBeInTheDocument();
  });

  it('sends the verified displayed defaults explicitly so tracking and native execution use the same timeout', async () => {
    const onSubmit = jest.fn();
    getFleetNodeEnvResponse.mockResolvedValue({ data: nativePolicy() });
    await act(async () => { renderDialog({ targetHwId: '7', liveMonitor: null, onSubmit }); });
    fireEvent.click(screen.getByRole('button', { name: 'Forward 1 m' }));
    fireEvent.click(screen.getByRole('button', { name: 'Send move' }));
    expect(onSubmit.mock.calls[0][0].precision_move).toMatchObject({ speed_m_s: 1.5,
      position_tolerance_m: 0.2, yaw_tolerance_deg: 6, settle_time_sec: 1.2, timeout_sec: 40 });
  });

  it('uses the displayed frame and steps while keeping staged and immediate movements separate', async () => {
    const onSubmit = jest.fn();
    await act(async () => { renderDialog({ liveMonitor: null, onSubmit }); });
    const send = () => screen.getByRole('button', { name: 'Send move' });
    expect(send()).toBeDisabled();
    fireEvent.change(screen.getByRole('combobox', { name: 'Reference frame' }), { target: { value: 'ned' } });
    fireEvent.change(screen.getByRole('combobox', { name: 'Move step' }), { target: { value: '2' } });
    const west = screen.getByRole('button', { name: 'West 2 m' });
    fireEvent.click(west);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByText('West 2 m', { selector: 'output' })).toBeVisible();
    fireEvent.click(screen.getByRole('radio', { name: 'Live Jog' }));
    expect(screen.getByText('Each tap sends one move.')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Dispatch Hold' }).closest('header')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Send move' })).not.toBeInTheDocument();
    fireEvent.pointerDown(west);
    expect(onSubmit).not.toHaveBeenCalled();
    fireEvent.click(west);
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit.mock.calls[0][0].precision_move).toMatchObject({
      frame: 'ned', translation_m: { north: 0, east: -2, up: 0 }, yaw: { mode: 'hold_current' },
    });
    fireEvent.click(screen.getByRole('radio', { name: 'Planned' }));
    expect(screen.getByText('West 2 m', { selector: 'output' })).toBeVisible();
    fireEvent.click(send());
    expect(onSubmit).toHaveBeenCalledTimes(2);
  });

  it('keeps focus in the modal and returns it to the invoker', async () => {
    function Host() {
      const [open, setOpen] = React.useState(false);
      return <><button type="button" onClick={() => setOpen(true)}>Open move</button>
        <PrecisionMoveDialog isOpen={open} targetLabel="Scout" targetDescriptor="H1" targetCount={1} scopeLocked
          onClose={() => setOpen(false)} onEditTargetScope={() => {}} onSubmit={jest.fn()} onSubmitHold={jest.fn()} />
      </>;
    }
    render(<Host />);
    const trigger = screen.getByRole('button', { name: 'Open move' });
    trigger.focus();
    fireEvent.click(trigger);
    const cancel = screen.getByRole('button', { name: 'Cancel' });
    expect(cancel).toHaveFocus();
    fireEvent.keyDown(cancel, { key: 'Tab' });
    expect(screen.getByRole('button', { name: 'Dispatch Hold' })).toHaveFocus();
    fireEvent.keyDown(document.activeElement, { key: 'Escape' });
    expect(trigger).toHaveFocus();
  });

  it('returns the operator to the shared scope editor when requested', async () => {
    const onEditTargetScope = jest.fn();
    await act(async () => {
      renderDialog({ onEditTargetScope });
    });
    await waitFor(() => expect(getPrecisionMovePolicyResponse).toHaveBeenCalled());

    fireEvent.click(screen.getByRole('button', { name: /edit scope/i }));

    expect(onEditTargetScope).toHaveBeenCalledTimes(1);
  });
});
