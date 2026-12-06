import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

import PrecisionMoveDialog from './PrecisionMoveDialog';
import { getPrecisionMovePolicyResponse } from '../services/gcsApiService';

jest.mock('../services/gcsApiService', () => ({
  ...jest.requireActual('../services/gcsApiService'),
  getPrecisionMovePolicyResponse: jest.fn(),
}));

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
    expect(screen.getByRole('button', { name: 'Close confirmation dialog' })).toHaveFocus();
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
