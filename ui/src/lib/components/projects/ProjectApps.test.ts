import { render, screen, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ProjectApps from './ProjectApps.svelte';

vi.mock('$lib/projects/icon-catalog', () => ({ projectIconCatalog: [] }));
const { catalog } = vi.hoisted(() => ({ catalog: vi.fn() }));
vi.mock('$lib/api/client', () => ({ api: { store: { catalog } } }));

const app = (id: string, title: string, health: 'ok' | 'warning' | 'error', entry: string | null = null) => ({
  configuration_id: id, package_id: 'cognis.journal', title, health_status: health,
  icon_url: '/api/v1/store/packages/cognis.journal/versions/1.0.0/media/media/icon.svg',
  entry: entry ? { kind: 'deliverable' as const, id: entry, title: null } : null,
});

describe('project apps section', () => {
  beforeEach(() => { catalog.mockReset(); catalog.mockResolvedValue({ listings: [], categories: [], featured: null }); });

  it('shows a tile for each app with its health and store icon, launching the entry document or the app page', () => {
    render(ProjectApps, { projectId: 'proj_a', apps: [app('pcfg_1', 'Team Journal', 'error'), app('pcfg_2', 'Launch Journal', 'ok', 'dlv_entry2')], canSetUp: true });
    const list = screen.getByRole('list', { name: 'Apps in this project' });
    const tiles = within(list).getAllByTestId('project-app');
    expect(tiles).toHaveLength(2);
    // The health is written out as well as shown, so it never depends on colour; a healthy app adds no line.
    expect(tiles[0]).toHaveTextContent(/^\s*Team Journal\s+\S+ Error\s*$/);
    expect(tiles[1]).toHaveTextContent(/^\s*Launch Journal\s*$/);
    expect(tiles[0]).toHaveAttribute('href', '/apps/pcfg_1');
    expect(tiles[1]).toHaveAttribute('href', '/d/dlv_entry2?from=apps');
    expect(tiles[1].querySelector('img')).toHaveAttribute('src', '/api/v1/store/packages/cognis.journal/versions/1.0.0/media/media/icon.svg');
    expect(within(tiles[0]).getByRole('img', { name: 'Health: Error' })).toBeInTheDocument();
    expect(within(tiles[1]).getByRole('img', { name: 'Health: Healthy' })).toBeInTheDocument();
  });

  it('opens the Store for this project from Set up an app in this project', () => {
    render(ProjectApps, { projectId: 'proj_a', apps: [], canSetUp: true });
    expect(screen.getByRole('link', { name: 'Set up an app in this project' })).toHaveAttribute('href', '/store?project=proj_a');
    expect(screen.getByText('No apps are set up in this project yet.')).toBeInTheDocument();
  });

  it('offers no setup to people who may only read the project', () => {
    render(ProjectApps, { projectId: 'proj_a', apps: [app('pcfg_1', 'Team Journal', 'ok')], canSetUp: false });
    expect(screen.queryByRole('link', { name: 'Set up an app in this project' })).not.toBeInTheDocument();
    expect(screen.getByTestId('project-app')).toBeInTheDocument();
  });
});
