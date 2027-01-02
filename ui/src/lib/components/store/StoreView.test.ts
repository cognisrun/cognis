import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { storeFixtures } from '$lib/store.fixtures';
import { packagesSource } from '$lib/packages.fixtures';
import StoreView from './StoreView.svelte';

const { storeCatalog, household, checklist, officialCatalog, unreachableCatalog, federatedCatalog, silentCatalog, showcase, followupSummary, personalSummary } = storeFixtures(packagesSource());

vi.mock('$lib/projects/icon-catalog', () => ({ projectIconCatalog: [] }));
const { catalog, projectDetail, remove, configurations, session } = vi.hoisted(() => ({
  catalog: vi.fn(), projectDetail: vi.fn(), remove: vi.fn(), configurations: vi.fn(), session: { role: 'user' },
}));
vi.mock('$lib/stores/auth', () => ({ auth: { subscribe: (run: (value: unknown) => void) => { run({ user: { email: 'owner@example.com', role: session.role } }); return () => {}; } } }));
vi.mock('$lib/api/client', () => {
  class ApiError extends Error {
    code: string; status: number; details: Record<string, unknown> | null;
    constructor(message: string, options: { code?: string; status: number; details?: Record<string, unknown> | null }) {
      super(message); this.code = options.code ?? 'request_error'; this.status = options.status; this.details = options.details ?? null;
    }
  }
  return { ApiError, api: { store: { catalog, remove }, projects: { detail: projectDetail }, packages: { configurations } } };
});
const { ApiError } = await import('$lib/api/client');

/** The catalog with Household Budget made available to Marketing and Design, and a plain app the person got. */
const withProjects = () => {
  const value = storeCatalog();
  const shared = { ...household, available_for: ['Marketing', 'Design'] };
  return { ...value, listings: [...value.listings.filter((item) => item.package_id !== household.package_id), shared, checklist] };
};

/** Cognis Store with apps that have art: Car service book and Coffee brewer lead the hero. */
const withShowcase = () => {
  const value = officialCatalog();
  const art = showcase();
  return { ...value, listings: [...value.listings, ...art], heroes: ['acme.car-service-book', 'acme.coffee-brewer', ...value.heroes], new_on_store: [...art.map((item) => item.package_id), ...value.new_on_store] };
};

const headings = () => screen.getAllByTestId('store-row').map((row) => within(row).getByRole('heading').textContent);

describe('store', () => {
  beforeEach(() => {
    Element.prototype.animate = vi.fn(() => ({ cancel() {}, finish() {}, onfinish: null, finished: Promise.resolve() })) as unknown as typeof Element.prototype.animate;
    catalog.mockReset(); remove.mockReset(); configurations.mockReset();
    session.role = 'user';
    catalog.mockResolvedValue(storeCatalog());
    configurations.mockResolvedValue([]);
  });

  it('opens on Discover with the rows that have items and puts what comes with Cognis in its own strip', async () => {
    render(StoreView, { onSelect: vi.fn() });
    await screen.findByTestId('store-panel-discover');
    expect(headings()).toEqual(['Shared in this Cognis']);
    // No store apps to feature: no hero, and the bundled apps never take its place.
    expect(screen.queryByTestId('store-hero')).not.toBeInTheDocument();
    const bundled = screen.getByTestId('store-comes-with-cognis');
    expect(within(bundled).getAllByTestId('comes-with-cognis-item').map((item) => item.textContent)).toEqual([
      expect.stringContaining('Journal'), expect.stringContaining('Reading Log'),
    ]);
    expect(screen.getAllByTestId('listing-card')).toHaveLength(1);
  });

  it('lists integrations in their own section: Connect until the person has one, then what it is', async () => {
    const value = storeCatalog();
    const [journal] = value.listings;
    const integration = (package_id: string, name: string) => ({ ...journal, package_id, name, kind: 'integration' as const, configuration_count: 0 });
    value.listings = [...value.listings, integration('cognis.github', 'GitHub'), integration('cognis.telegram', 'Telegram')];
    catalog.mockResolvedValue(value);
    configurations.mockResolvedValue([{ ...personalSummary, id: 'pcfg_gh', title: 'GitHub', package_id: 'cognis.github', entry: null }]);
    render(StoreView, { onSelect: vi.fn() });
    const section = await screen.findByTestId('store-integrations');
    const items = within(section).getAllByTestId('integration-item');
    expect(items.map((item) => item.textContent)).toEqual([expect.stringContaining('GitHub'), expect.stringContaining('Telegram')]);
    await vi.waitFor(() => expect(items[0]).toHaveTextContent('Connected'));
    expect(within(items[0]).getByRole('link', { name: 'Open GitHub' })).toHaveAttribute('href', '/apps/pcfg_gh');
    expect(within(items[1]).getByRole('link', { name: 'Connect Telegram' })).toHaveAttribute('href', '/store/cognis.telegram');
    expect(within(screen.getByTestId('store-comes-with-cognis')).queryByText('GitHub')).not.toBeInTheDocument();
  });

  it('switches between Discover and Yours with the segmented control', async () => {
    const onSelect = vi.fn();
    render(StoreView, { onSelect });
    await screen.findByTestId('store-panel-discover');
    const group = screen.getByRole('radiogroup', { name: 'Store sections' });
    expect(within(group).getByRole('radio', { name: 'Discover' })).toBeChecked();
    await fireEvent.click(within(group).getByRole('radio', { name: 'Yours' }));
    expect(onSelect).toHaveBeenCalledWith('installed', null);
  });

  it('shows the person’s apps first, with an Update badge on one whose package has a newer version', async () => {
    const value = withShowcase();
    value.listings = value.listings.map((item) => (item.package_id === 'acme.notes' ? { ...item, installed_version: '1.0.0', update_available: true } : item));
    catalog.mockResolvedValue(value);
    configurations.mockResolvedValue([
      { ...personalSummary, id: 'pcfg_notes', title: 'Quick notes', package_id: 'acme.notes', entry: null },
      { ...followupSummary, title: 'Follow-ups' },
    ]);
    render(StoreView, { onSelect: vi.fn() });
    const row = await screen.findByTestId('store-your-apps');
    // Attention first, as in the launcher.
    expect(within(row).getAllByTestId('app-tile').map((tile) => tile.textContent)).toEqual([
      expect.stringContaining('Follow-ups'), expect.stringContaining('Quick notes'),
    ]);
    const updates = within(row).getAllByTestId('app-tile-update');
    expect(updates).toHaveLength(1);
    expect(updates[0]).toHaveAccessibleName('Update Quick notes');
    expect(updates[0]).toHaveAttribute('href', '/store/acme.notes');
    expect(within(row).getByRole('link', { name: 'Manage' })).toHaveAttribute('href', '/apps');
  });

  it('offers a viewer no update, neither on an app tile nor in Yours', async () => {
    session.role = 'viewer';
    const value = withShowcase();
    value.listings = value.listings.map((item) => (item.package_id === 'acme.notes' ? { ...item, installed_version: '1.0.0', update_available: true } : item));
    catalog.mockResolvedValue(value);
    configurations.mockResolvedValue([{ ...personalSummary, id: 'pcfg_notes', title: 'Quick notes', package_id: 'acme.notes', entry: null }]);
    const { rerender } = render(StoreView, { onSelect: vi.fn() });
    const row = await screen.findByTestId('store-your-apps');
    expect(within(row).getByTestId('app-tile')).toHaveTextContent('Quick notes');
    expect(within(row).queryByTestId('app-tile-update')).not.toBeInTheDocument();
    await rerender({ tab: 'installed', onSelect: vi.fn() });
    expect((await screen.findAllByTestId('installed-row')).some((item) => item.textContent?.includes('Notes'))).toBe(true);
    expect(screen.queryByText(/^Update to/)).not.toBeInTheDocument();
  });

  it('rotates the store’s heroes and gives each card the button its state needs', async () => {
    catalog.mockResolvedValue(withShowcase());
    configurations.mockResolvedValue([]);
    render(StoreView, { onSelect: vi.fn() });
    const hero = await screen.findByTestId('store-hero');
    expect(hero).toHaveAttribute('data-package', 'acme.car-service-book');
    expect(within(screen.getByTestId('store-hero-carousel')).getAllByRole('tab').map((tab) => tab.textContent?.trim()))
      .toEqual(['Car service book', 'Coffee brewer', 'Ledger', 'Notes']);
    const store = screen.getAllByTestId('store-row')[0];
    expect(within(store).getByRole('heading')).toHaveTextContent('New on Cognis Store');
    const cards = within(store).getAllByTestId('listing-card').map((card) => card.closest('.store-card')!);
    const actions = cards.map((card) => within(card as HTMLElement).queryByTestId('listing-action')?.textContent ?? null);
    expect(actions).toEqual(['Get', 'Get', 'Get', 'Requires Cognis 99.0.0', 'Get']);
    // A banner card crops the banner; a listing without one shows its icon on the art colour.
    expect((cards[0] as HTMLElement).querySelector('[data-testid="listing-banner"] img')).toHaveAttribute('src', '/api/v1/store/media/store/acme.car-service-book/1.0.0/banner.webp');
    expect((cards[2] as HTMLElement).querySelector('[data-testid="listing-banner"] img[src$="banner.webp"]')).toBeNull();
  });

  it('lists what was made available to the person’s projects in its own section, once, naming the projects', async () => {
    catalog.mockResolvedValue(withProjects());
    render(StoreView, { onSelect: vi.fn() });
    await screen.findByTestId('store-panel-discover');
    const rows = screen.getAllByTestId('store-row');
    expect(headings()).toEqual(['For your projects', 'Shared in this Cognis']);
    const forProjects = within(rows[0]).getByTestId('listing-card');
    expect(forProjects).toHaveTextContent('Household Budget');
    expect(within(rows[0]).getByTestId('listing-available-for')).toHaveTextContent('For Marketing, Design');
    // Not again under Shared in this Cognis.
    expect(within(rows[1]).getAllByTestId('listing-card')).toHaveLength(1);
    expect(rows[1]).not.toHaveTextContent('Household Budget');
  });

  it('lets the person remove an app they got, after asking, and says it is gone', async () => {
    catalog.mockResolvedValue(withProjects());
    remove.mockResolvedValue(undefined);
    render(StoreView, { tab: 'installed', onSelect: vi.fn() });
    const rows = await screen.findAllByTestId('installed-row');
    // Included apps cannot be removed here.
    expect(within(rows[0]).queryByRole('button', { name: /^Remove/ })).not.toBeInTheDocument();
    expect(within(rows[1]).getByText('1.0.0')).toBeInTheDocument();
    await fireEvent.click(within(rows[1]).getByRole('button', { name: 'Remove Notes' }));
    const sheet = screen.getByRole('dialog', { name: 'Remove the app' });
    expect(remove).not.toHaveBeenCalled();
    catalog.mockResolvedValue({ ...withProjects(), listings: withProjects().listings.filter((item) => item.package_id !== checklist.package_id) });
    await fireEvent.click(within(sheet).getByRole('button', { name: 'Remove' }));
    expect(remove).toHaveBeenCalledExactlyOnceWith(checklist.package_id, { audience: { type: 'user' } });
    expect(await screen.findByTestId('store-notice')).toHaveTextContent('Notes is removed for you.');
    expect(screen.getAllByTestId('installed-row')).toHaveLength(1);
  });

  it('says what still uses an app when it cannot be removed', async () => {
    catalog.mockResolvedValue(withProjects());
    remove.mockRejectedValue(new ApiError('1 setup(s) still use this app.', { code: 'in_use', status: 409, details: { configurations: 1 } }));
    render(StoreView, { tab: 'installed', onSelect: vi.fn() });
    const rows = await screen.findAllByTestId('installed-row');
    await fireEvent.click(within(rows[1]).getByRole('button', { name: 'Remove Notes' }));
    await fireEvent.click(within(screen.getByRole('dialog', { name: 'Remove the app' })).getByRole('button', { name: 'Remove' }));
    expect(await within(screen.getByRole('dialog', { name: 'Remove the app' })).findByRole('alert')).toHaveTextContent('1 setup still uses this app. Remove it first.');
  });

  it('replaces the tab content with matching results while a query is set', async () => {
    catalog.mockResolvedValue(withShowcase());
    render(StoreView, { onSelect: vi.fn() });
    await screen.findByTestId('store-hero');
    await fireEvent.input(screen.getByLabelText('Search the store'), { target: { value: 'garage' } });
    expect(screen.getByText(/Nothing matches/)).toBeInTheDocument();
    await fireEvent.input(screen.getByLabelText('Search the store'), { target: { value: 'coffee' } });
    const results = screen.getByRole('list', { name: 'Search results' });
    expect(within(results).getAllByTestId('listing-card')).toHaveLength(1);
    expect(within(results).getByTestId('listing-card')).toHaveAttribute('href', '/store/acme.coffee-brewer');
    expect(screen.queryByTestId('store-hero')).not.toBeInTheDocument();
  });

  it('lists the installed packages with version, source and health, and a category with its items', async () => {
    const { rerender } = render(StoreView, { tab: 'installed', onSelect: vi.fn() });
    const row = await screen.findByTestId('installed-row');
    expect(row).toHaveTextContent('Journal');
    expect(row).toHaveTextContent('1.4.4');
    expect(row).toHaveTextContent('Included with Cognis');
    expect(row).toHaveTextContent('2 apps · Error');
    expect(screen.queryByText(/^Update to/)).not.toBeInTheDocument();
    await rerender({ tab: 'categories', category: 'money', onSelect: vi.fn() });
    expect(within(screen.getByRole('list', { name: 'Money' })).getAllByTestId('listing-card')).toHaveLength(1);
  });

  it('offers a retry when the catalog cannot be loaded', async () => {
    catalog.mockRejectedValueOnce(new Error('offline'));
    render(StoreView, { onSelect: vi.fn() });
    expect(await screen.findByRole('alert')).toHaveTextContent('The store could not be loaded');
    await fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByTestId('store-panel-discover')).toBeInTheDocument();
  });

  it('carries the project of a setup started from it to every app it opens, and leaves out the person’s own apps', async () => {
    catalog.mockResolvedValue(withShowcase());
    projectDetail.mockResolvedValue({ project_id: 'proj_a', name: 'Marketing' });
    const { rerender } = render(StoreView, { projectId: 'proj_a', onSelect: vi.fn() });
    expect(await screen.findByTestId('store-project')).toHaveTextContent('Setting up an app in Marketing.');
    expect(screen.getByRole('link', { name: 'Back to the project' })).toHaveAttribute('href', '/projects/proj_a?tab=apps');
    expect(screen.getByTestId('store-hero-details')).toHaveAttribute('href', '/store/acme.car-service-book?project=proj_a');
    for (const card of screen.getAllByTestId('listing-card')) expect(card.getAttribute('href')).toMatch(/\?project=proj_a$/);
    expect(screen.queryByTestId('store-your-apps')).not.toBeInTheDocument();
    expect(configurations).not.toHaveBeenCalled();
    await rerender({ tab: 'installed', projectId: 'proj_a', onSelect: vi.fn() });
    const journalRow = (await screen.findAllByTestId('installed-row')).find((row) => row.textContent?.includes('Journal'))!;
    expect(within(journalRow).getByRole('link', { name: /Journal/ })).toHaveAttribute('href', '/store/cognis.journal?project=proj_a');
  });

  it('shows the store’s New on Cognis Store row first with source and verified publisher', async () => {
    catalog.mockResolvedValue(officialCatalog());
    render(StoreView, { onSelect: vi.fn() });
    const hero = await screen.findByTestId('store-hero');
    expect(hero).toHaveTextContent('Ledger');
    const rows = screen.getAllByTestId('store-row');
    expect(headings()).toEqual(['New on Cognis Store']);
    // Newest first, as the server lists them.
    expect(within(rows[0]).getAllByTestId('listing-card').map((card) => card.textContent)).toEqual(['Ledger', 'Notes']);
    expect(within(rows[0]).getAllByLabelText('Verified publisher')).toHaveLength(2);
    expect(screen.getByTestId('store-comes-with-cognis')).toHaveTextContent('Journal');
    expect(screen.queryByTestId('store-unreachable')).not.toBeInTheDocument();
  });

  it('says once, quietly, that the store cannot be reached and still lists the rest', async () => {
    catalog.mockResolvedValue(unreachableCatalog());
    render(StoreView, { onSelect: vi.fn() });
    expect(await screen.findByTestId('store-unreachable')).toHaveTextContent("Cognis Store isn't reachable right now");
    expect(screen.getAllByTestId('store-unreachable')).toHaveLength(1);
    expect(screen.queryByTestId('store-hero')).not.toBeInTheDocument();
    expect(screen.getByTestId('store-comes-with-cognis')).toHaveTextContent('Journal');
  });

  it('shows nothing about the store when it is off', async () => {
    catalog.mockResolvedValue({ ...unreachableCatalog(), store_status: 'disabled' });
    render(StoreView, { onSelect: vi.fn() });
    await screen.findByTestId('store-comes-with-cognis');
    expect(screen.queryByTestId('store-unreachable')).not.toBeInTheDocument();
    expect(screen.queryByText(/Cognis Store/)).not.toBeInTheDocument();
  });

  it('says what a later Cognis brings of an included app instead of offering an update', async () => {
    catalog.mockResolvedValue(officialCatalog());
    render(StoreView, { tab: 'installed', onSelect: vi.fn() });
    const installed = await screen.findByRole('list', { name: 'Installed' });
    expect(within(installed).getByText('Comes with Cognis 99.0.0')).toBeVisible();
    expect(screen.queryByText(/^Update to/)).not.toBeInTheDocument();
  });

  it('shows what trusted instances offer in a section of its own, with who made it', async () => {
    catalog.mockResolvedValue(federatedCatalog());
    render(StoreView, { onSelect: vi.fn() });
    const section = within(await screen.findByTestId('store-instances'));
    expect(section.getByRole('heading')).toHaveTextContent('From other Cognis instances');
    expect(section.getByText(/Cognis Store has not reviewed them\./)).toBeVisible();
    expect(section.queryByTestId('store-instances-silent')).not.toBeInTheDocument();
    const cards = section.getAllByRole('listitem');
    expect(cards).toHaveLength(2);
    expect(section.getAllByTestId('remote-publisher').map((item) => item.textContent)).toEqual([
      'Alice @alice@a.example.org', 'Alice @alice@a.example.org',
    ]);
    // The person has the other one already.
    expect(section.getAllByTestId('listing-action').map((item) => item.textContent)).toEqual(['Get']);
    // Pictures come through this Cognis.
    for (const image of document.querySelectorAll('img')) expect(image.getAttribute('src')).toMatch(/^\/api\//);
    // They never lead the page.
    expect(screen.queryByTestId('store-hero')).not.toBeInTheDocument();
  });

  it('says which instance does not answer and offers nothing to get from it', async () => {
    catalog.mockResolvedValue(silentCatalog());
    render(StoreView, { onSelect: vi.fn() });
    expect(await screen.findByTestId('store-instances-silent')).toHaveTextContent('a.example.org isn’t answering right now. You see what was offered before.');
    const section = within(screen.getByTestId('store-instances'));
    expect(section.queryByText('Get')).not.toBeInTheDocument();
    expect(section.getByText('Not reachable')).toHaveAttribute('aria-disabled', 'true');
  });

  it('has no such section without trusted instances', async () => {
    render(StoreView, { onSelect: vi.fn() });
    await screen.findByTestId('store-panel-discover');
    expect(screen.queryByTestId('store-instances')).not.toBeInTheDocument();
  });

  it('keeps an app that its instance no longer offers under Yours only', async () => {
    const value = federatedCatalog();
    value.instances = [];
    value.listings = value.listings.filter((item) => item.source !== 'federated' || item.installed_version)
      .map((item) => (item.remote ? { ...item, remote: { ...item.remote, offered: false } } : item));
    catalog.mockResolvedValue(value);
    const { rerender } = render(StoreView, { onSelect: vi.fn() });
    await screen.findByTestId('store-panel-discover');
    expect(screen.queryByTestId('store-instances')).not.toBeInTheDocument();
    await rerender({ tab: 'installed', onSelect: vi.fn() });
    expect(within(screen.getByRole('list', { name: 'Installed' })).getByText('Another Cognis')).toBeVisible();
  });

  it('looks again while an instance is being asked', async () => {
    vi.useFakeTimers();
    try {
      // A copy that is no longer fresh is shown at once, and the instance turns out to be gone.
      const old = { ...federatedCatalog(), instances: [{ instance: 'a.example.org', status: 'ok' as const, asking: true }] };
      catalog.mockResolvedValueOnce(old).mockResolvedValueOnce({ ...old }).mockResolvedValueOnce(silentCatalog());
      render(StoreView, { onSelect: vi.fn() });
      await vi.advanceTimersByTimeAsync(2900);
      expect(catalog).toHaveBeenCalledTimes(1);
      expect(screen.queryByTestId('store-instances-silent')).not.toBeInTheDocument();
      await vi.advanceTimersByTimeAsync(3200);
      expect(catalog).toHaveBeenCalledTimes(3);
      expect(screen.getByTestId('store-instances-silent')).toBeInTheDocument();
      await vi.advanceTimersByTimeAsync(60_000);
      expect(catalog).toHaveBeenCalledTimes(3);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps the page when a look in the background fails', async () => {
    vi.useFakeTimers();
    try {
      const loading = { ...storeCatalog(), instances: [{ instance: 'a.example.org', status: 'loading' as const, asking: true }] };
      catalog.mockResolvedValueOnce(loading).mockRejectedValue(new Error('offline'));
      render(StoreView, { onSelect: vi.fn() });
      // It tries again, but not for ever.
      await vi.advanceTimersByTimeAsync(120_000);
      expect(catalog).toHaveBeenCalledTimes(11);
      expect(screen.getByTestId('store-panel-discover')).toBeInTheDocument();
      expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('has no project banner and plain links when the store is opened on its own', async () => {
    catalog.mockResolvedValue(withShowcase());
    render(StoreView, { onSelect: vi.fn() });
    await screen.findByTestId('store-hero');
    expect(screen.queryByTestId('store-project')).not.toBeInTheDocument();
    expect(screen.getByTestId('store-hero-details')).toHaveAttribute('href', '/store/acme.car-service-book');
  });

  it('says when the project is gone', async () => {
    projectDetail.mockRejectedValue(new Error('gone'));
    render(StoreView, { projectId: 'proj_a', onSelect: vi.fn() });
    expect(await screen.findByTestId('store-project')).toHaveTextContent('This project is no longer available to you.');
  });
});
