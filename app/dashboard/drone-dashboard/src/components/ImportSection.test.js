import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { importShowResponse } from '../services/gcsApiService';
import ImportSection from './ImportSection';

jest.mock('../services/gcsApiService', () => ({ importShowResponse: jest.fn() }));
const project = { source: 'project', project_id: 'station-a', workspace_generation: 4, show_revision: null, package: { available: false } };
const choose = () => fireEvent.change(screen.getByLabelText('Skybrush show ZIP'), {
  target: { files: [new File(['archive'], 'Campus.zip', { type: 'application/zip' })] },
});

test('a project save carries the reviewed versions and requires the project receipt', async () => {
  const refresh = jest.fn();
  importShowResponse.mockResolvedValue({ data: { success: true, project_id: 'station-a',
    workspace_generation: 4, show_revision: 1, operational_adoption: false, warnings: [] } });
  render(<ImportSection workspace={project} onRefresh={refresh} />);
  choose();
  fireEvent.click(screen.getByRole('button', { name: 'Save show' }));
  expect(await screen.findByText('Saved to project.')).toBeVisible();
  const [body] = importShowResponse.mock.calls[0];
  expect(body.get('expected_revision')).toBe('0');
  expect(body.get('expected_workspace_generation')).toBe('4');
  expect(body.get('project_id')).toBe('station-a');
  expect(refresh).toHaveBeenCalledTimes(1);
});

test('a changed project or uncertain response requires a new selection', async () => {
  const refresh = jest.fn();
  const view = render(<ImportSection workspace={project} onRefresh={refresh} />);
  choose();
  view.rerender(<ImportSection workspace={{ ...project, workspace_generation: 5 }} onRefresh={refresh} />);
  expect(screen.getByRole('button', { name: 'Save show' })).toBeDisabled();
  choose();
  importShowResponse.mockRejectedValue({ response: { status: 503 } });
  fireEvent.click(screen.getByRole('button', { name: 'Save show' }));
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  expect(screen.queryByRole('button', { name: 'Save show' })).toBeNull();
  expect(screen.getByText(/Save unconfirmed/)).toBeVisible();
});
