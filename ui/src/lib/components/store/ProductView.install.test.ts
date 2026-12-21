import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fixture, packagesSource } from '$lib/packages.fixtures';
import { storeFixtures } from '$lib/store.fixtures';
import ProductView from './ProductView.svelte';

const { productOf, journal, storeCatalog } = storeFixtures(packagesSource());

vi.mock('$lib/projects/icon-catalog', () => ({ projectIconCatalog: [] }));
const { product, catalog, detail, configuration, goto, addToast } = vi.hoisted(() => ({
  product: vi.fn(), catalog: vi.fn(), detail: vi.fn(), configuration: vi.fn(), goto: vi.fn(), addToast: vi.fn(),
}));
vi.mock('$app/navigation', () => ({ goto }));
vi.mock('$lib/stores/toasts', () => ({ addToast }));
vi.mock('$lib/stores/auth', () => ({ auth: { subscribe: (run: (value: unknown) => void) => { run({ user: { email: 'owner@example.com', role: 'user' } }); return () => {}; } } }));
// The review itself is covered by PlanFlow and PlanReview: this page only reacts to an apply result.
vi.mock('$lib/components/packages/PlanFlow.svelte', async () => ({ default: (await import('./PlanFlow.test-fixture.svelte')).default }));
vi.mock('$lib/api/client', () => ({
  api: { store: { product, catalog }, packages: { detail, configuration }, projects: { detail: vi.fn(), list: vi.fn().mockResolvedValue([]) }, agents: { listAll: vi.fn().mockResolvedValue([]) } },
}));

const applyAndWait = async (name: 'done' | 'failed') => {
  render(ProductView, { packageId: journal.package_id });
  await fireEvent.click(await screen.findByRole('button', { name: 'Set up' }));
  await fireEvent.click(await screen.findByRole('button', { name: `Apply ${name}` }));
};

describe('installing an app from the Store', () => {
  beforeEach(() => {
    Element.prototype.animate = vi.fn(() => ({ cancel() {}, finish() {}, onfinish: null, finished: Promise.resolve() })) as unknown as typeof Element.prototype.animate;
    for (const mock of [product, catalog, detail, configuration, goto, addToast]) mock.mockReset();
    goto.mockResolvedValue(undefined);
    catalog.mockResolvedValue(storeCatalog());
    detail.mockResolvedValue(fixture((all) => all.package));
    product.mockResolvedValue(productOf(journal, []));
  });

  it('opens the dashboard the setup created, replacing the Store page, and says the app is ready', async () => {
    const created = fixture((all) => all.configuration);
    configuration.mockResolvedValue(created);
    await applyAndWait('done');
    await waitFor(() => expect(addToast).toHaveBeenCalledWith(`${created.title} is ready`, 'success'));
    expect(configuration).toHaveBeenCalledWith(fixture((all) => all.apply.done.configuration_id));
    expect(goto).toHaveBeenCalledExactlyOnceWith(`/d/${created.entry!.id}?from=apps`, { replaceState: true });
  });

  it('opens the app page when the app has no dashboard', async () => {
    const created = { ...fixture((all) => all.configuration), entry: null };
    configuration.mockResolvedValue(created);
    await applyAndWait('done');
    await waitFor(() => expect(goto).toHaveBeenCalledExactlyOnceWith(`/apps/${created.id}`, { replaceState: true }));
  });

  it('stays on the page when the apply failed', async () => {
    await applyAndWait('failed');
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(configuration).not.toHaveBeenCalled();
    expect(goto).not.toHaveBeenCalled();
    expect(addToast).not.toHaveBeenCalled();
  });

  it('stays on the page when the new app cannot be read, instead of going somewhere unknown', async () => {
    configuration.mockRejectedValue(new Error('offline'));
    await applyAndWait('done');
    await waitFor(() => expect(configuration).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(goto).not.toHaveBeenCalled();
    expect(addToast).not.toHaveBeenCalled();
  });
});
