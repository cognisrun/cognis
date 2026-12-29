import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { setViewerTheme } from './viewer-theme';
import RichDeliverable from './RichDeliverable.svelte';

vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(async () => ({ items: [], can_act: false, can_inspect: false })),
}));

const id = 'dlv_' + 'd'.repeat(32);
const rows = [
  { id: '1', text: 'I reviewed the onboarding.', heading: 'Done', facts: '2', about: null },
  { id: '2', text: 'The quote is blocked.', heading: 'Blocked', facts: '1', about: 'Mail' },
];
const payload = {
  title: 'Recap',
  data_sources: { log: { artifact: 'art_' + 'f'.repeat(32) } },
  params: { day: { type: 'enum', transient: true, options: { query: 'SELECT day AS value, title AS label FROM log.days' } } },
  blocks: [
    { type: 'select', variant: 'title', title: 'Day', param: 'day' },
    { type: 'actions', copy_text: { query: 'SELECT text AS value FROM log.texts' } },
    { type: 'data_table', title: 'Lines', layout: 'items', row_key: 'id', rows: { query: 'SELECT * FROM log.lines' },
      columns: [{ key: 'text', label: 'Line' }, { key: 'heading', label: 'Part' }, { key: 'facts', label: 'Facts' }, { key: 'about', label: 'From' }],
      item: { title_column: 'text', reading: true, badge_column: 'facts', group: { column: 'heading' }, source: { label_column: 'about' } } },
  ],
};

describe('A summary to read', () => {
  const width = window.innerWidth;
  beforeAll(async () => { setViewerTheme('light'); await import('./blocks/ItemListBlock.svelte'); await import('./blocks/ActionsBlock.svelte'); });
  beforeEach(() => {
    vi.stubGlobal('EventSource', class { readyState = 1; addEventListener() {} close() {} });
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      const params = JSON.parse(new URL(url, 'http://test.invalid').searchParams.get('params') ?? '{}');
      const fresh = (fields: Record<string, unknown>) => ({ status: 'fresh', fields, error: null, source_time: null });
      return Response.json({
        deliverable_id: id, source_vector: {}, params: { day: 'd2', ...params }, invalid_params: [], option_errors: {},
        options: { day: ['d2', 'd1'] }, option_labels: { day: ['Yesterday, Monday', 'Friday'] },
        blocks: { '$.blocks[1]': fresh({ copy_text: 'text' }), '$.blocks[2]': fresh({ rows }) },
        evaluated_at: '2026-12-15T00:00:00Z', evaluator_version: 'rich-data-2',
      });
    }));
  });
  afterEach(async () => {
    cleanup(); vi.unstubAllGlobals(); localStorage.clear(); history.replaceState(null, '', '/');
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: width });
    await fireEvent(window, new Event('resize'));
  });
  const show = () => render(RichDeliverable, { props: { instanceId: id, surface: 'standalone', payload } });

  it('opens the days from its heading', async () => {
    show();
    const heading = await screen.findByRole('heading', { name: /Yesterday, Monday/ }, { timeout: 10_000 });
    await fireEvent.click(within(heading).getByText('Yesterday, Monday'));
    await fireEvent.click(await screen.findByText('Friday'));
    expect(await screen.findByRole('heading', { name: /Friday/ })).toBeVisible();
  });

  it('shows its choices and Copy on a phone without opening filters', async () => {
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 });
    show();
    const heading = await screen.findByRole('heading', { name: /Yesterday, Monday/ });
    expect(heading.closest('details.rich-filter-group')).toHaveAttribute('open');
    expect(await within(heading.closest('.rich-filter-group') as HTMLElement).findByRole('button', { name: 'Copy' }, { timeout: 10_000 })).toBeInTheDocument();
  });

  it('reads as sentences under plain headings, with nothing to tick off', async () => {
    show();
    expect(await screen.findByText('I reviewed the onboarding.')).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Done' })).toBeVisible();
    expect(screen.getByRole('heading', { name: 'Blocked' })).toBeVisible();
    expect(screen.getByText('Mail')).toBeVisible();
    await waitFor(() => expect(document.querySelector('.item-check')).toBeNull());
  });
});
