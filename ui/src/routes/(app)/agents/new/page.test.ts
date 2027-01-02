import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { api } from '$lib/api/client';
import { fixture } from '$lib/packages.fixtures';
import type { PackageDetail, PackageSummary } from '$lib/types/api';
import NewAgent from './+page.svelte';

const navigation = vi.hoisted(() => ({ beforeNavigate: vi.fn(), goto: vi.fn() }));
const url = vi.hoisted(() => ({ current: new URL('http://cognis.test/agents/new') }));
vi.mock('$app/navigation', () => navigation);
vi.mock('$app/state', () => ({ page: { get url() { return url.current; } } }));
vi.mock('$lib/stores/toasts', () => ({ addToast: vi.fn() }));

function summary(id: string, name: string, template: boolean): PackageSummary {
  return { ...fixture((all) => all.catalog[0]), id, name, summary: `${name} summary`, template };
}

function detail(id: string, name: string): PackageDetail {
  return { ...fixture((all) => all.package), id, name, summary: `${name} summary`, template: true };
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.restoreAllMocks();
  url.current = new URL('http://cognis.test/agents/new');
  vi.spyOn(api.packages, 'list').mockResolvedValue([
    summary('cognis.assistant', 'Assistant', true),
    summary('cognis.journal', 'Journal', false),
    summary('cognis.coding-agent', 'Coding agent', true),
  ]);
  vi.spyOn(api.packages, 'detail').mockImplementation(async (id) =>
    detail(id, id === 'cognis.assistant' ? 'Assistant' : 'Coding agent'));
});

describe('new agent', () => {
  it('offers only agent templates and opens the chosen one for setup', async () => {
    render(NewAgent);
    const list = await screen.findByTestId('agent-templates');
    expect(within(list).getAllByRole('heading').map((heading) => heading.textContent)).toEqual(['Assistant', 'Coding agent']);
    await fireEvent.click(within(list).getAllByRole('button', { name: 'Set up' })[1]);
    expect(await screen.findByTestId('plan-flow')).toHaveAttribute('data-kind', 'setup');
    expect(api.packages.detail).toHaveBeenCalledWith('cognis.coding-agent');
    expect(screen.getByRole('heading', { name: 'Coding agent' })).toBeVisible();
  });

  it('opens the template an older link names', async () => {
    url.current = new URL('http://cognis.test/agents/new?template=cognis.assistant');
    render(NewAgent);
    expect(await screen.findByTestId('plan-flow')).toBeVisible();
    expect(api.packages.detail).toHaveBeenCalledWith('cognis.assistant');
  });
});
