import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import TrajectoryToolbar from './TrajectoryToolbar';

const renderToolbar = (overrides = {}) => {
  const props = {
    isAddingWaypoint: false,
    onToggleAddWaypoint: jest.fn(),
    onClearTrajectory: jest.fn(),
    onExportTrajectory: jest.fn(),
    showTerrain: false,
    onToggleTerrain: jest.fn(),
    sceneMode: '2D',
    onSceneModeChange: jest.fn(),
    waypointCount: 3,
    canUndo: false,
    canRedo: false,
    onUndo: jest.fn(),
    onRedo: jest.fn(),
    onSave: jest.fn(),
    onLoad: jest.fn(),
    onSendToSwarm: jest.fn(),
    canSendToSwarm: false,
    missionReadiness: {
      posture: {
        tone: 'success',
        label: 'Ready to process',
        summary: 'This path is ready to assign to a leader cluster.',
        transferLabel: 'Assign to Cluster',
      },
    },
    saveStatus: { dirty: false, autoSaveTime: null, persistedAt: Date.now() },
    trajectoryName: 'mission-pass',
    ...overrides,
  };

  return {
    ...render(<TrajectoryToolbar {...props} />),
    props,
  };
};

describe('TrajectoryToolbar', () => {
  it('keeps every compact toolbar control named when its visible label is hidden', () => {
    renderToolbar({
      missionReadiness: { posture: { transferLabel: 'Assign for Review' } },
    });
    // jsdom does not apply the toolbar's responsive media queries.
    const compactStyles = document.createElement('style');
    compactStyles.textContent = '.trajectory-toolbar .btn-text, .trajectory-toolbar .view-mode-label { display: none; }';
    document.head.appendChild(compactStyles);
    try {
      ['Add Waypoint', 'Undo', 'Redo', 'Save draft', 'Library', 'Import', 'Export',
        'Assign for Review', 'Clear', 'Terrain', 'Show planner shortcuts'].forEach(name => {
        expect(screen.getByRole('button', { name })).toBeInTheDocument();
      });
      expect(screen.getByRole('combobox', { name: 'View' })).toBeInTheDocument();
    } finally {
      compactStyles.remove();
    }
  });

  it('shows disabled cluster-assignment action when no mission handoff is allowed', () => {
    renderToolbar({ canSendToSwarm: false });

    expect(screen.getByRole('button', { name: /assign to cluster/i })).toBeDisabled();
  });

  it('calls send callback when enabled', async () => {
    const { props } = renderToolbar({ canSendToSwarm: true });

    fireEvent.click(screen.getByRole('button', { name: /assign to cluster/i }));

    expect(props.onSendToSwarm).toHaveBeenCalledTimes(1);
  });

  it('surfaces handoff posture and uses the readiness-specific transfer label', () => {
    renderToolbar({
      canSendToSwarm: true,
      missionReadiness: {
        posture: {
          tone: 'warning',
          label: 'Review required',
          summary: 'Operator review is still required before processing and mission launch.',
          transferLabel: 'Assign for Review',
        },
      },
    });

    expect(screen.getByText('Handoff')).toBeInTheDocument();
    expect(screen.getByText('Review required')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /assign for review/i })).toBeInTheDocument();
  });

  it('shows shortcuts in an inline popover instead of a blocking alert', () => {
    renderToolbar();

    fireEvent.click(screen.getByRole('button', { name: /show planner shortcuts/i }));

    expect(screen.getByRole('dialog', { name: /planner shortcuts/i })).toBeInTheDocument();
    expect(screen.getByText(/toggle add waypoint mode/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /close planner shortcuts/i }));

    expect(screen.queryByRole('dialog', { name: /planner shortcuts/i })).not.toBeInTheDocument();
  });

  it('replaces dead terrain/view controls with a 2D fallback note when advanced map controls are unavailable', () => {
    renderToolbar({ terrainControlsAvailable: false });

    expect(screen.queryByRole('button', { name: /terrain/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
    expect(screen.getByText('2D fallback')).toBeInTheDocument();
  });
  it('shows autosaved draft status without pretending the working copy is fully saved', () => {
    renderToolbar({
      saveStatus: {
        dirty: true,
        autoSaveTime: Date.now() - 15_000,
        persistedAt: null,
      },
    });

    expect(screen.getByText(/draft auto-saved/i)).toBeInTheDocument();
    const draftStatus = screen.getByText((_, node) => node.dataset.help?.startsWith('Working draft auto-saved at'));
    expect(draftStatus).toHaveClass('status-unsaved');
  });

});
