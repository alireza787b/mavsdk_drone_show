import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';

import TrajectoryLibraryDialog from './TrajectoryLibraryDialog';

describe('TrajectoryLibraryDialog', () => {
  it('saves the current planner trajectory with the edited name', () => {
    const onSave = jest.fn();

    const { container } = render(
      <TrajectoryLibraryDialog
        mode="save"
        isOpen
        onClose={jest.fn()}
        onSave={onSave}
        initialName="ridge-pass"
        currentWaypointCount={4}
      />
    );

    expect(document.body).toContainElement(screen.getByRole('dialog'));
    expect(container).not.toContainElement(screen.getByRole('dialog'));
    expect(screen.getByText(/4 waypoints/)).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText(/enter trajectory name/i), {
      target: { value: 'coastal-search-alpha' },
    });
    fireEvent.click(screen.getByRole('button', { name: /save trajectory/i }));

    expect(onSave).toHaveBeenCalledWith('coastal-search-alpha');
  });

  it('blocks saving a blank trajectory name and trims surrounding whitespace before submit', () => {
    const onSave = jest.fn();

    render(
      <TrajectoryLibraryDialog
        mode="save"
        isOpen
        onClose={jest.fn()}
        onSave={onSave}
        initialName="   "
        currentWaypointCount={2}
      />
    );

    expect(screen.getByRole('button', { name: /save trajectory/i })).toBeDisabled();

    fireEvent.change(screen.getByPlaceholderText(/enter trajectory name/i), {
      target: { value: '  coastal-guard-alpha  ' },
    });
    fireEvent.click(screen.getByRole('button', { name: /save trajectory/i }));

    expect(onSave).toHaveBeenCalledWith('coastal-guard-alpha');
  });

  it('shows saved trajectory metadata, prioritizes manual saves, and loads the selected route', () => {
    const onLoad = jest.fn();

    render(
      <TrajectoryLibraryDialog
        mode="load"
        isOpen
        onClose={jest.fn()}
        onLoad={onLoad}
        trajectories={[
          {
            id: 'autosave-1',
            name: '_autosave_2026-03-28',
            waypoints: [{}, {}],
            metadata: {
              isAutoSave: true,
              modifiedAt: 100,
              stats: {
                totalDistance: 400,
                totalTime: 40,
                routeMotionTime: 32,
                maxSpeed: 6.2,
              },
            },
          },
          {
            id: 'manual-1',
            name: 'coastal-sweep',
            waypoints: [{}, {}, {}],
            metadata: {
              modifiedAt: 200,
              stats: {
                totalDistance: 1425,
                totalTime: 186,
                routeMotionTime: 174,
                maxSpeed: 14.6,
              },
            },
          },
        ]}
      />
    );

    expect(screen.getByText('coastal-sweep')).toBeInTheDocument();
    expect(screen.getByText(/Mission 3m 6s • Motion 2m 54s/i)).toBeInTheDocument();
    expect(screen.getByText('1.43 km', { exact: false })).toBeInTheDocument();
    expect(screen.getByText(/max 14\.6 m\/s/i)).toBeInTheDocument();
    expect(screen.getByText('Autosave')).toBeInTheDocument();

    fireEvent.click(screen.getAllByRole('button', { name: /^load$/i })[0]);

    expect(onLoad).toHaveBeenCalledWith('manual-1');
  });
  it('distinguishes existing same-name project routes and opens the selected identity', () => {
    const onLoad = jest.fn();
    const ids = ['7789997b-af07-4d19-ba91-9c5206acde33', '482cf109-f6ae-4805-afe2-6b2072bc5346'];
    render(<TrajectoryLibraryDialog mode="load" isOpen source="project" onClose={jest.fn()} onLoad={onLoad}
      showSourceChoice projectId="example-project-id" projectRoutes={ids.map(resource_id => ({ name: 'Survey', revision: 1, waypoint_count: 2, resource_id }))} />);
    expect(screen.getByRole('option', { name: 'Current project' })).toBeInTheDocument();
    expect(screen.getByText('Route ID · 7789997b')).toBeInTheDocument();
    expect(screen.getByText('Route ID · 482cf109')).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: 'Load' })[1]);
    expect(onLoad).toHaveBeenCalledWith(ids[1]);
  });

  it('warns when saving would update an existing named trajectory', () => {
    render(
      <TrajectoryLibraryDialog
        mode="save"
        isOpen
        onClose={jest.fn()}
        onSave={jest.fn()}
        initialName="coastal-guard-alpha"
        trajectories={[
          {
            id: 'saved-1',
            name: 'coastal-guard-alpha',
            waypoints: [{}, {}],
            metadata: {
              modifiedAt: Date.UTC(2026, 2, 28, 12, 0, 0),
            },
          },
        ]}
        currentWaypointCount={2}
      />
    );

    expect(screen.getByText(/updates the existing saved route/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /update trajectory/i })).toBeInTheDocument();
  });

});
