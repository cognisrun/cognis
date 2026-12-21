import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { PackageConfigurationDetail } from '$lib/types/api';
import { fixture } from '$lib/packages.fixtures';
import AppsView from './AppsView.svelte';

// The full icon pack is not under test; a missing icon falls back to the bundled one.
vi.mock('$lib/projects/icon-catalog', () => ({ projectIconCatalog: [] }));
const { configurations, configuration, detail, projectList } = vi.hoisted(() => ({ configurations: vi.fn(), configuration: vi.fn(), detail: vi.fn(), projectList: vi.fn() }));
vi.mock('$lib/api/client', () => ({ api: { packages: { configurations, configuration, detail }, projects: { list: projectList } } }));

const journal = (id: string, title: string): PackageConfigurationDetail => ({ ...fixture((all) => all.configuration), id, title });

describe('library apps tab', () => {
  beforeEach(() => {
    configurations.mockReset(); configuration.mockReset(); detail.mockReset(); projectList.mockReset();
    projectList.mockResolvedValue([{ project_id: 'proj_a', name: 'Marketing' }]);
    detail.mockResolvedValue(fixture((all) => all.package));
  });

  it('lists configurations with their documents only, titled and linked to the Library', async () => {
    const [summary] = fixture((all) => all.configurations);
    configurations.mockResolvedValue([{ ...summary, id: 'pcfg_1' }, { ...summary, id: 'pcfg_2' }, { ...summary, id: 'pcfg_3', status: 'removed' }]);
    configuration.mockImplementation(async (id: string) => journal(id, id === 'pcfg_1' ? 'Home journal' : 'Work journal'));
    render(AppsView);
    const home = await screen.findByRole('region', { name: 'Home journal' });
    const documents = fixture((all) => all.configuration).resources.filter((item) => ['rich_document', 'duckdb_artifact'].includes(item.kind));
    expect(within(home).getAllByTestId('app-document')).toHaveLength(documents.length);
    const dashboard = documents.find((item) => item.key === 'dashboard')!;
    expect(within(home).getByRole('link', { name: 'Journal' })).toHaveAttribute('href', `/library/deliverable/${dashboard.resource_id}`);
    expect(within(home).getByRole('link', { name: 'Journal data' })).toHaveAttribute('href', expect.stringMatching(/^\/library\/artifact\/art_/));
    expect(within(home).queryByText('Handler')).not.toBeInTheDocument();
    expect(within(home).getByRole('link', { name: /Open app/ })).toHaveAttribute('href', `/d/${dashboard.resource_id}?from=apps`);
    expect(screen.getByRole('region', { name: 'Work journal' })).toBeInTheDocument();
    expect(configuration).not.toHaveBeenCalledWith('pcfg_3');
    expect(detail).toHaveBeenCalledTimes(1);
  });

  it('keeps the document list when the package titles cannot be loaded', async () => {
    const [summary] = fixture((all) => all.configurations);
    configurations.mockResolvedValue([summary]);
    configuration.mockResolvedValue(journal(summary.id, 'Home journal'));
    detail.mockRejectedValue(new Error('offline'));
    render(AppsView);
    const home = await screen.findByRole('region', { name: 'Home journal' });
    expect(within(home).getAllByTestId('app-document').length).toBeGreaterThan(0);
  });

  it('points to the catalog when there are no apps', async () => {
    configurations.mockResolvedValue([]);
    render(AppsView);
    expect(await screen.findByRole('link', { name: 'Browse the Store' })).toHaveAttribute('href', '/store');
  });

  it('offers a retry after a failed load', async () => {
    configurations.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce([]);
    render(AppsView);
    expect(await screen.findByRole('alert')).toHaveTextContent('Apps could not be loaded');
    await fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('link', { name: 'Browse the Store' })).toBeInTheDocument();
  });

  it('marks an app of a project with the project’s name, and leaves a personal one without a chip', async () => {
    const [summary] = fixture((all) => all.configurations);
    configurations.mockResolvedValue([{ ...summary, id: 'pcfg_1' }, { ...summary, id: 'pcfg_2' }]);
    configuration.mockImplementation(async (id: string) => ({ ...journal(id, id === 'pcfg_1' ? 'Team journal' : 'Home journal'), project_id: id === 'pcfg_1' ? 'proj_a' : null }));
    render(AppsView);
    const team = await screen.findByRole('region', { name: 'Team journal' });
    expect(await within(team).findByTestId('app-project')).toHaveTextContent('Marketing');
    expect(within(screen.getByRole('region', { name: 'Home journal' })).queryByTestId('app-project')).not.toBeInTheDocument();
  });
});
