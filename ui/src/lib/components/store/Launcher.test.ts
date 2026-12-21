import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fixture, packagesSource } from '$lib/packages.fixtures';
import { storeFixtures } from '$lib/store.fixtures';
import Launcher from './Launcher.svelte';

const { followupSummary, storeCatalog } = storeFixtures(packagesSource());

vi.mock('$lib/projects/icon-catalog', () => ({ projectIconCatalog: [] }));
const { configurations, projects, catalog } = vi.hoisted(() => ({ configurations: vi.fn(), projects: vi.fn(), catalog: vi.fn() }));
vi.mock('$lib/api/client', () => ({ api: { packages: { configurations }, projects: { list: projects }, store: { catalog } } }));

const healthy = () => ({ ...fixture((all) => all.configurations)[0], id: 'pcfg_home', title: 'Home journal' });

describe('launcher', () => {
  beforeEach(() => {
    configurations.mockReset(); projects.mockReset(); catalog.mockReset();
    catalog.mockResolvedValue(storeCatalog());
  });

  it('puts an Update badge on an app whose package has a newer version, leading to its update in the Store', async () => {
    const value = storeCatalog();
    value.listings[0] = { ...value.listings[0], update_available: true, latest_version: '9.0.0' };
    catalog.mockResolvedValue(value);
    configurations.mockResolvedValue([healthy(), { ...healthy(), id: 'pcfg_other', package_id: 'local.other', title: 'Other' }]);
    render(Launcher);
    const update = await screen.findByTestId('app-tile-update');
    expect(screen.getAllByTestId('app-tile-update')).toHaveLength(1);
    expect(update).toHaveAccessibleName('Update Home journal');
    expect(update).toHaveAttribute('href', `/store/${value.listings[0].package_id}`);
  });

  it('still launches every app when the Store cannot be read', async () => {
    catalog.mockRejectedValue(new Error('offline'));
    configurations.mockResolvedValue([{ ...healthy(), entry: null }]);
    render(Launcher);
    expect(await screen.findByTestId('app-tile')).toHaveAttribute('href', '/apps/pcfg_home');
    expect(screen.queryByTestId('app-tile-update')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('shows needs-attention apps first with their health dot, and links each tile to its app', async () => {
    configurations.mockResolvedValue([healthy(), followupSummary]);
    render(Launcher);
    const tiles = await screen.findAllByTestId('app-tile');
    expect(tiles.map((tile) => tile.textContent?.includes('Follow-up Journal'))).toEqual([true, false]);
    expect(tiles[0]).toHaveAttribute('href', `/apps/${followupSummary.id}`);
    expect(within(tiles[0]).getByRole('img', { name: 'Health: Error' })).toBeInTheDocument();
    expect(within(tiles[1]).getByRole('img', { name: 'Health: Healthy' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Store' })).toHaveAttribute('href', '/store');
  });

  it('launches an app with an entry document in its viewer and shows the release icon', async () => {
    configurations.mockResolvedValue([{ ...healthy(), entry: { kind: 'deliverable', id: 'dlv_journal', title: null }, icon_url: '/icons/journal.svg' }]);
    render(Launcher);
    const tile = await screen.findByTestId('app-tile');
    expect(tile).toHaveAttribute('href', '/d/dlv_journal?from=apps');
    expect(tile.querySelector('img')).toHaveAttribute('src', '/icons/journal.svg');
    await fireEvent.contextMenu(tile);
    const menu = screen.getByRole('menu', { name: 'Home journal options' });
    expect(within(menu).getByRole('menuitem', { name: 'Open' })).toHaveAttribute('href', '/d/dlv_journal?from=apps');
    expect(within(menu).getByRole('menuitem', { name: 'App details' })).toHaveAttribute('href', '/apps/pcfg_home');
  });

  it('keeps the glyph on the accent when the release has no icon', async () => {
    configurations.mockResolvedValue([{ ...healthy(), icon_url: null }]);
    render(Launcher);
    expect((await screen.findByTestId('app-tile')).querySelector('img')).toBeNull();
  });

  it('names the project of a project app', async () => {
    projects.mockResolvedValue([{ project_id: 'proj_1', name: 'Kitchen' }]);
    configurations.mockResolvedValue([{ ...healthy(), project_id: 'proj_1' }]);
    render(Launcher);
    expect(await screen.findByText('Kitchen')).toBeInTheDocument();
  });

  it('points to the Store when nothing is set up', async () => {
    configurations.mockResolvedValue([]);
    render(Launcher);
    expect(await screen.findByRole('link', { name: 'Browse the Store' })).toHaveAttribute('href', '/store');
  });
});
