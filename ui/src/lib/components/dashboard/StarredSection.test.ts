import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { LibraryItem } from '$lib/library';
import type { PackageConfigurationSummary } from '$lib/types/api';
import StarredSection from './StarredSection.svelte';

const { list } = vi.hoisted(() => ({ list: vi.fn() }));
vi.mock('$lib/api/client', () => ({ api: { library: { list } }, asApiError: (e: unknown) => e }));

const item = (id: string, overrides: Partial<LibraryItem> = {}): LibraryItem => ({
  id, kind: 'deliverable', title: `Item ${id}`, format: 'markdown', updated_at: '2026-12-16T10:00:00Z', lineage_id: id,
  is_favorite: true, size_bytes: 10, ...overrides,
}) as LibraryItem;

beforeEach(() => list.mockReset());

describe('Starred', () => {
  it('is called Starred documents and shows each item with the Library\'s icon for its kind', async () => {
    list.mockResolvedValue({
      items: [item('doc-pdf', { kind: 'artifact', format: 'application/pdf', title: 'Contract' }), item('doc-md', { title: 'Notes' })],
      next_cursor: null,
    });
    render(StarredSection);

    await waitFor(() => expect(screen.getAllByTestId('dashboard-starred-item')).toHaveLength(2));
    expect(screen.getByRole('heading', { name: 'Starred documents' })).toBeInTheDocument();
    const [pdf] = screen.getAllByTestId('dashboard-starred-item');
    expect(within(pdf).getByTestId('resource-thumb')).toHaveAttribute('data-kind', 'pdf');
    expect(screen.queryByTestId('dashboard-starred-more')).not.toBeInTheDocument();
  });

  it('leaves out the documents of apps the Apps dock lists and fetches on to fill the list', async () => {
    list.mockResolvedValueOnce({ items: [item('doc-app'), item('a'), item('b'), item('c'), item('d')], next_cursor: 'cursor-1' });
    list.mockResolvedValueOnce({ items: [item('e')], next_cursor: null });
    const apps = [{
      id: 'pcfg_journal', title: 'Journal', status: 'active', icon_url: null,
      app: { icon: { name: 'book' }, accent: 'green', category: 'work', entry: 'dashboard' },
      entry: { kind: 'deliverable', id: 'doc-app', title: null },
    }] as PackageConfigurationSummary[];
    render(StarredSection, { apps });

    await waitFor(() => expect(screen.getAllByTestId('dashboard-starred-item')).toHaveLength(5));
    expect(screen.queryByText('Item doc-app')).not.toBeInTheDocument();
    expect(screen.getByText('Item e')).toBeInTheDocument();
  });

  it('expands in place on Show more, pages on inside the scroller and folds back on Show fewer', async () => {
    list.mockResolvedValueOnce({ items: ['a', 'b', 'c', 'd', 'e'].map((id) => item(id)), next_cursor: 'cursor-1' });
    list.mockResolvedValueOnce({ items: [item('f'), item('g')], next_cursor: null });
    render(StarredSection);

    await waitFor(() => expect(screen.getAllByTestId('dashboard-starred-item')).toHaveLength(5));
    expect(screen.queryByTestId('dashboard-starred-more-scroller')).not.toBeInTheDocument();
    await fireEvent.click(screen.getByTestId('dashboard-starred-more'));

    const scroller = await screen.findByTestId('dashboard-starred-more-scroller');
    await waitFor(() => expect(within(scroller).getAllByTestId('dashboard-starred-item')).toHaveLength(7));
    expect(list.mock.calls[1][1]).toBe('cursor-1');
    await fireEvent.click(screen.getByRole('button', { name: 'Show fewer' }));
    expect(screen.getAllByTestId('dashboard-starred-item')).toHaveLength(5);
    expect(screen.queryByTestId('dashboard-starred-more-scroller')).not.toBeInTheDocument();
  });

  describe('on a desktop layout', () => {
    beforeEach(() => {
      vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true, addEventListener: () => undefined, removeEventListener: () => undefined })));
    });
    afterEach(() => {
      vi.unstubAllGlobals();
      // jsdom has no layout: these are replaced by the test that needs a scroller taller than its card.
      Reflect.deleteProperty(HTMLElement.prototype, 'scrollHeight');
      Reflect.deleteProperty(HTMLElement.prototype, 'clientHeight');
    });

    it('scrolls in place at once, with no Show more, and counts the rows once they overflow the card', async () => {
      // A browser reports every observed element once, before the first paint; jsdom has to be told to.
      vi.stubGlobal('ResizeObserver', class {
        constructor(private readonly report: () => void) {}
        observe(): void { queueMicrotask(this.report); }
        unobserve(): void {}
        disconnect(): void {}
      });
      Object.defineProperty(HTMLElement.prototype, 'scrollHeight', { configurable: true, get: () => 700 });
      Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => 325 });
      list.mockResolvedValue({ items: ['a', 'b', 'c', 'd', 'e', 'f', 'g'].map((id) => item(id)), next_cursor: null });
      render(StarredSection);

      const scroller = await screen.findByTestId('dashboard-starred-more-scroller');
      expect(within(scroller).getAllByTestId('dashboard-starred-item')).toHaveLength(7);
      expect(screen.queryByTestId('dashboard-starred-more')).not.toBeInTheDocument();
      await waitFor(() => expect(screen.getByTestId('home-section-count')).toHaveTextContent('7'));
    });

    it('shows no count while every row fits', async () => {
      list.mockResolvedValue({ items: ['a', 'b', 'c'].map((id) => item(id)), next_cursor: null });
      render(StarredSection);

      await waitFor(() => expect(screen.getAllByTestId('dashboard-starred-item')).toHaveLength(3));
      expect(screen.queryByTestId('home-section-count')).not.toBeInTheDocument();
    });
  });

  it('stops paging on its own after a failed page and goes on when the person retries', async () => {
    list.mockResolvedValueOnce({ items: ['a', 'b', 'c', 'd', 'e'].map((id) => item(id)), next_cursor: 'cursor-1' });
    list.mockRejectedValueOnce({ message: 'Library unavailable' });
    list.mockResolvedValueOnce({ items: [item('f')], next_cursor: null });
    render(StarredSection);
    await waitFor(() => expect(screen.getAllByTestId('dashboard-starred-item')).toHaveLength(5));

    await fireEvent.click(screen.getByTestId('dashboard-starred-more'));
    expect(await screen.findByRole('alert')).toHaveTextContent('Library unavailable');
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(list).toHaveBeenCalledTimes(2);

    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.getAllByTestId('dashboard-starred-item')).toHaveLength(6));
    expect(list).toHaveBeenCalledTimes(3);
  });

  it('gives up filling the list after a few pages when every document is an app of the dock', async () => {
    const apps = [{
      id: 'pcfg_all', title: 'All', status: 'active', icon_url: null,
      app: { icon: { name: 'book' }, accent: 'green', category: 'work', entry: 'dashboard' },
      entry: { kind: 'deliverable', id: 'doc-app', title: null },
    }] as PackageConfigurationSummary[];
    for (let page = 0; page < 4; page += 1) list.mockResolvedValueOnce({ items: [item('doc-app')], next_cursor: 'more' });
    list.mockResolvedValue({ items: [], next_cursor: null });
    render(StarredSection, { apps });

    await waitFor(() => expect(list).toHaveBeenCalledTimes(4));
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(list).toHaveBeenCalledTimes(4);
    // Nothing to list yet, but the Library has more: the section stays so the person can go on.
    expect(screen.queryAllByTestId('dashboard-starred-item')).toHaveLength(0);
    await fireEvent.click(await screen.findByTestId('dashboard-starred-more'));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(5));
  });
});
