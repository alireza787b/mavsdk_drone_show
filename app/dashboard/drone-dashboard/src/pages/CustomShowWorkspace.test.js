import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import CustomShowWorkspace from './CustomShowWorkspace';
import useGcsResourcePolling from '../hooks/useGcsResourcePolling';
import { importCustomShowResponse, postGcsResource } from '../services/gcsApiService';
jest.mock('../hooks/useGcsResourcePolling');
jest.mock('../contexts/ThemeContext', () => ({ useTheme: () => ({ theme: 'dark' }) }));
jest.mock('../components/CustomShowOperate', () => () => <input aria-label="Persistent operation state" defaultValue="Reviewed targets" />);
jest.mock('../services/gcsApiService', () => ({ ...jest.requireActual('../services/gcsApiService'), importCustomShowResponse: jest.fn(), postGcsResource: jest.fn() }));
const metadata = { source: 'station', exists: true, filename: 'active.csv', sha256: 'test-revision', row_count: 120,
  duration_sec: 70, elapsed_duration_sec: 70, path_count: 1, max_altitude: 8, preview_exists: true, preview_themes: { light: true, dark: true } };
const mount = route => render(<MemoryRouter initialEntries={[route || '/custom-show']}><CustomShowWorkspace runtimeMode="sitl" /></MemoryRouter>);
beforeEach(() => { jest.clearAllMocks(); useGcsResourcePolling.mockReturnValue({ data: metadata }); });
test('setup uses the actual dark variant and tabs retain operation state', () => {
  mount();
  fireEvent.change(screen.getByLabelText('Persistent operation state'), { target: { value: 'Deliberate selection' } });
  fireEvent.click(screen.getByRole('tab', { name: 'Design / Setup' }));
  expect(screen.getByRole('img')).toHaveAttribute('src', expect.stringContaining('theme=dark'));
  expect(screen.getByText('1:10')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('tab', { name: 'Operate' }));
  expect(screen.getByLabelText('Persistent operation state')).toHaveValue('Deliberate selection');
});
test('invalid replacement clears the prior pending file, and loading never launches', async () => {
  mount('/custom-show?tab=setup');
  const input = screen.getByLabelText('CSV file');
  fireEvent.change(input, { target: { files: [new File(['csv'], 'valid.csv')] } });
  expect(screen.getByRole('button', { name: 'Validate & load' })).toBeEnabled();
  fireEvent.change(input, { target: { files: [new File(['wrong'], 'wrong.zip')] } });
  expect(screen.queryByRole('button', { name: 'Validate & load' })).not.toBeInTheDocument();
  expect(screen.getByText('Choose a CSV file.')).toBeVisible();
  importCustomShowResponse.mockResolvedValue({ data: { success: true, warnings: ['Source replaced'] } });
  fireEvent.change(input, { target: { files: [new File(['csv'], 'valid.csv')] } });
  fireEvent.click(screen.getByRole('button', { name: 'Validate & load' }));
  await waitFor(() => expect(importCustomShowResponse).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(screen.getByText(/Imported to station.*Source replaced/)).toBeVisible());
  expect(postGcsResource).not.toHaveBeenCalled();
});
test('legacy light-only preview offers explicit refresh, not a white fallback', async () => {
  useGcsResourcePolling.mockReturnValue({ data: { ...metadata, preview_themes: { light: true, dark: false } } });
  postGcsResource.mockResolvedValue({ data: { success: true } });
  mount('/custom-show?tab=setup');
  expect(screen.queryByRole('img')).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Refresh preview' }));
  await waitFor(() => expect(postGcsResource).toHaveBeenCalledTimes(1));
  expect(importCustomShowResponse).not.toHaveBeenCalled();
});
test('a project replacement pins the download, preview and save to the reviewed path', async () => {
  const project = { ...metadata, source: 'project', project_id: 'project-a', workspace_generation: 7,
    show_revision: 2, filename: 'Circle.csv' };
  useGcsResourcePolling.mockImplementation(route => ({ data: route.includes('?view=design') ? project : metadata }));
  mount('/custom-show?tab=setup');
  expect(screen.getByRole('heading', { name: 'Circle.csv' })).toBeVisible();
  for (const url of [screen.getByRole('img').src, screen.getByRole('link', { name: 'Download CSV' }).href]) {
    expect(new URL(url).searchParams.get('project_id')).toBe('project-a');
    expect(new URL(url).searchParams.get('show_revision')).toBe('2');
  }
  fireEvent.change(screen.getByLabelText('CSV file'), { target: { files: [new File(['csv'], 'Curve.csv')] } });
  importCustomShowResponse.mockResolvedValue({ data: { success: true, project_id: 'other-project',
    workspace_generation: 7, show_revision: 3, operational_adoption: false } });
  fireEvent.click(screen.getByRole('button', { name: 'Replace path' }));
  expect(await screen.findByText(/Save unconfirmed/)).toBeVisible();
  const [body, options] = importCustomShowResponse.mock.calls[0];
  expect(Object.fromEntries(['project_id', 'expected_workspace_generation', 'expected_revision'].map(k => [k, body.get(k)])))
    .toEqual({ project_id: 'project-a', expected_workspace_generation: '7', expected_revision: '2' });
  expect(options.params.view).toBe('design');
});
test('empty project design does not display the installed CSV or offer it for download', () => {
  useGcsResourcePolling.mockImplementation(route => ({ data: route.includes('?view=design')
    ? { source: 'project', project_id: 'project-a', workspace_generation: 2, exists: false } : metadata }));
  mount('/custom-show?tab=setup');
  expect(screen.getByText('Import a custom path')).toBeVisible();
  expect(screen.queryByRole('link', { name: 'Download CSV' })).toBeNull();
  expect(screen.queryByRole('img')).toBeNull();
  fireEvent.click(screen.getByRole('tab', { name: 'Operate' }));
  expect(screen.getByText('Path preview')).toBeVisible();
});
test('retrying a project preview reads the project without regenerating an installed image', async () => {
  useGcsResourcePolling.mockReturnValue({ data: { ...metadata, source: 'project', project_id: 'p',
    workspace_generation: 1, show_revision: 1 } });
  mount('/custom-show?tab=setup');
  fireEvent.error(screen.getByRole('img'));
  fireEvent.click(screen.getByRole('button', { name: 'Refresh preview' }));
  expect(await screen.findByRole('img')).toBeVisible();
  expect(postGcsResource).not.toHaveBeenCalled();
});
