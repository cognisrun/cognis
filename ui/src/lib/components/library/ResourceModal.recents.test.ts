import { cleanup, render, screen, waitFor } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ item: vi.fn() }));
vi.mock('$lib/api/client', () => {
  class ApiError extends Error { code = 'request_error'; }
  return { ApiError, api: { library: { item: mocks.item } } };
});
vi.mock('$lib/stores/auth', async () => {
  const { readable } = await import('svelte/store');
  const state = { status: 'authenticated', user: { email: 'alice@example.com', role: 'user' } };
  return { auth: { ...readable(state), getSnapshot: () => state } };
});
vi.mock('./ResourceReader.svelte', async () => ({ default: (await import('./ResourceReader.test-fixture.svelte')).default }));

const { default: ResourceModal } = await import('./ResourceModal.svelte');
const { recentItems } = await import('$lib/dashboard/recent-items');

const DOC = `dlv_${'a'.repeat(32)}`;
const libraryItem = (id: string, title: string) => ({
  id, kind: 'deliverable', title, format: 'rich', revision: 1, updated_at: '2026-12-25T10:00:00Z', created_at: '2026-12-25T09:00:00Z',
});

beforeEach(() => { window.localStorage.clear(); mocks.item.mockReset(); });
afterEach(cleanup);

describe('the document modal (Library, dashboard, project)', () => {
  it('remembers a document once it has opened, and not one that could not be read', async () => {
    mocks.item.mockRejectedValueOnce(new Error('gone'));
    render(ResourceModal, { kind: 'deliverable', ref: `dlv_${'b'.repeat(32)}`, onClose: vi.fn() });
    expect(await screen.findByRole('alert')).toHaveTextContent('gone');
    expect(get(recentItems)).toEqual([]);

    cleanup();
    mocks.item.mockResolvedValueOnce(libraryItem(DOC, 'Release plan'));
    render(ResourceModal, { kind: 'deliverable', ref: DOC, onClose: vi.fn() });
    expect(await screen.findByTestId('reader-fixture')).toHaveTextContent('Release plan');

    await waitFor(() => expect(get(recentItems).map((entry) => entry.href)).toEqual([`/d/${DOC}`]));
    expect(JSON.parse(window.localStorage.getItem('cognis.dashboard.recent.v1:alice@example.com')!)).toHaveLength(1);
  });
});
