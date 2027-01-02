import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { request } from '$lib/feedback/transport';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import RichDeliverable from './RichDeliverable.svelte';
import { cardPlan, linkParts } from './table-cards';
import { tableColumns } from './block-helpers';

vi.mock('$lib/feedback/transport', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/feedback/transport')>(),
  request: vi.fn(async () => ({ items: [], can_act: false, can_inspect: false })),
}));

const id = 'dlv_' + 'c'.repeat(32);
const key = `media_${'a'.repeat(24)}`;
const ref = `art_${'b'.repeat(32)}`;
const columns = [
  { key: 'photo', label: 'Photo', format: 'image', priority: 2, images: [{ key, alt: 'Family Wagon' }] },
  { key: 'name', label: 'Car', priority: 1 },
  { key: 'status', label: 'Status', priority: 1 },
  { key: 'km', label: 'Odometer', priority: 1, unit: 'suffix: km' },
  { key: 'oil', label: 'Oil change', priority: 2 },
  { key: 'inspection', label: 'Inspection', priority: 2 },
  { key: 'notes', label: 'Notes', priority: 3 },
];
const rows = [
  { id: 'wagon', photo: ref, name: 'Family Wagon', status: 'Due soon', tone: 'warning', km: 52000, oil: 'Jun', inspection: '31 Jan', notes: 'Squeal in rain' },
  { id: 'hatch', photo: 'att_unlisted', name: 'City Hatch', status: 'All good', tone: 'positive', km: 31000, oil: 'May', inspection: 'Oct', notes: '' },
];
const actions = {
  add_service: { label: 'Add service', inputs: { car: { type: 'text', max_length: 40 }, what: { type: 'text', max_length: 40 } }, workflow: 'wf_service' },
  rate: { label: 'Rate car', inputs: { car: { type: 'text', max_length: 40 } }, workflow: 'wf_rate' },
};

function renderBlock(block: Record<string, unknown>, extra: Record<string, unknown> = {}) {
  return render(RichDeliverable, { props: {
    instanceId: id, surface: 'standalone', mediaUrlFor: () => '/authorized-car.png',
    payload: { title: 'Garage', actions, media_manifest: { [key]: { artifact_ref: ref, mime_type: 'image/png' } }, blocks: [block], ...extra },
  } });
}
const garage = (changes: Record<string, unknown> = {}) => ({ type: 'data_table', row_key: 'id', columns, rows, ...changes });

class Events {
  readyState = 1;
  addEventListener() {}
  close() { this.readyState = 2; }
}
const innerWidth = window.innerWidth;
function setViewport(width: number) {
  Object.defineProperty(window, 'innerWidth', { configurable: true, value: width });
  window.dispatchEvent(new Event('resize'));
}

beforeEach(() => {
  vi.stubGlobal('EventSource', Events);
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    deliverable_id: id, source_vector: {}, params: {}, options: {}, invalid_params: [], blocks: {},
    evaluated_at: '2026-11-17T00:00:00Z', evaluator_version: 'rich-data-1',
  })));
  vi.mocked(request).mockImplementation(async () => ({ items: [], can_act: true, can_inspect: true }) as never);
});
afterEach(() => {
  cleanup();
  setViewport(innerWidth);
  vi.unstubAllGlobals();
  vi.mocked(request).mockReset();
  vi.mocked(request).mockImplementation(async () => ({ items: [], can_act: false, can_inspect: false }) as never);
});
beforeAll(async () => {
  await Promise.all([
    import('./ActionControl.svelte'), import('./blocks/DataTableBlock.svelte'), import('./RowActionsCell.svelte'),
  ]);
});

describe('card plan parity with the static renderer', () => {
  type Case = { name: string; block: Record<string, unknown>; plan: Record<string, unknown> };
  const cases: Case[] = JSON.parse(readFileSync(resolve(process.cwd(), '../tests/fixtures/table_cards.json'), 'utf8'));
  it.each(cases)('$name', ({ block, plan }) => {
    const found = cardPlan(block, tableColumns(block, []));
    expect({
      image: found.image?.key ?? null, title: found.title?.key ?? null, subtitle: found.subtitle?.key ?? null,
      status: found.status?.key ?? null, tone_key: found.toneKey, chips: found.chips.map(column => column.key),
      trailing: found.trailing?.key ?? null, icon_key: found.iconKey, color_key: found.colorKey,
      label_key: found.labelKey, expandable: found.expandable,
    }).toEqual({ icon_key: null, color_key: null, label_key: null, expandable: false, ...plan });
  });
});

describe('data_table cards', () => {
  it('lays each row out as a picture card with cover, badge, title, subtitle and chips', async () => {
    const { container } = renderBlock(garage({ layout: 'cards' }));
    const cards = await waitFor(() => {
      const found = container.querySelectorAll('li.card');
      expect(found).toHaveLength(2);
      return found;
    });
    expect(screen.queryByRole('table')).toBeNull();
    // Only the manifest-granted image becomes a cover; the unlisted ref stays an empty cover.
    expect(within(cards[0] as HTMLElement).getByRole('img', { name: 'Family Wagon' })).toHaveAttribute('src', '/authorized-car.png');
    expect(cards[1].querySelector('img')).toBeNull();
    expect(container.textContent).not.toContain(ref);
    expect(cards[0].querySelector('.badge')).toHaveTextContent('Due soon');
    expect(cards[0].querySelector('.badge')).toHaveClass('tone-warning');
    expect(cards[0].querySelector('.title')).toHaveTextContent('Family Wagon');
    expect(cards[0].querySelector('.subtitle')).toHaveTextContent(/52,000\s*km/);
    // Chips come from the priority 1 and 2 columns; the priority 3 note stays in "More details".
    expect(within(cards[0] as HTMLElement).getAllByText(/Oil change|Inspection/)).toHaveLength(2);
    expect(cards[0].querySelector('.facts')).not.toHaveTextContent('Notes');
    expect(cards[0].querySelector('.more')).toHaveTextContent('Squeal in rain');
  });

  it('shows at most three chips and honours declared title, subtitle and chip columns', async () => {
    const wide = [...columns, { key: 'a', label: 'A', priority: 2 }, { key: 'b', label: 'B', priority: 2 }];
    const { container } = renderBlock(garage({
      layout: 'cards', columns: wide, rows: rows.map(row => ({ ...row, a: 'a1', b: 'b1' })),
      title_column: 'status', subtitle_column: 'name',
    }));
    await waitFor(() => expect(container.querySelectorAll('li.card')).toHaveLength(2));
    const card = container.querySelector('li.card')!;
    expect(card.querySelector('.title')).toHaveTextContent('Due soon');
    expect(card.querySelector('.subtitle')).toHaveTextContent('Family Wagon');
    expect(card.querySelectorAll('.facts > div').length).toBeLessThanOrEqual(3);
  });

  it('keeps sorting and linked values that the table offered', async () => {
    const { container } = renderBlock(garage({
      layout: 'cards',
      columns: columns.map(column => column.key === 'name' ? { ...column, link: { param: 'car', value: 'id' } } : column),
    }));
    await waitFor(() => expect(container.querySelectorAll('li.card')).toHaveLength(2));
    const titles = () => [...container.querySelectorAll('li.card .title')].map(node => node.textContent?.trim());
    expect(titles()).toEqual(['Family Wagon', 'City Hatch']);
    const sort = screen.getByRole('group', { name: 'Sort by' });
    await fireEvent.click(within(sort).getByRole('button', { name: 'Odometer' }));
    await waitFor(() => expect(titles()).toEqual(['City Hatch', 'Family Wagon']));
    await fireEvent.click(within(sort).getByRole('button', { name: /Odometer/ }));
    await waitFor(() => expect(titles()).toEqual(['Family Wagon', 'City Hatch']));
    // A linked title is a control that sets its parameter, as in the table.
    expect(within(container.querySelector('li.card .title') as HTMLElement).getByRole('button', { name: /Family Wagon/ })).toBeInTheDocument();
  });

  it('keeps a linked status as a control and sorts by a single text field', async () => {
    const { container } = renderBlock(garage({
      layout: 'cards',
      columns: [columns[0], columns[1]],
    }));
    await waitFor(() => expect(container.querySelectorAll('li.card')).toHaveLength(2));
    // With only the car name to show, it is still the one thing to sort by.
    expect(within(screen.getByRole('group', { name: 'Sort by' })).getAllByRole('button')).toHaveLength(1);
    cleanup();
    const linked = renderBlock(garage({
      layout: 'cards',
      columns: columns.map(column => column.key === 'status' ? { ...column, link: { param: 'car', value: 'id' } } : column),
    }));
    await waitFor(() => expect(linked.container.querySelectorAll('li.card')).toHaveLength(2));
    const badge = linked.container.querySelector('li.card .badge') as HTMLElement;
    expect(within(badge).getByRole('button', { name: /Due soon/ })).toBeInTheDocument();
  });

  it('names the tone of a card badge for assistive technology', async () => {
    const { container } = renderBlock(garage({ layout: 'cards' }));
    await waitFor(() => expect(container.querySelectorAll('li.card')).toHaveLength(2));
    expect(container.querySelector('li.card .badge .sr-only')).toHaveTextContent('Warning');
  });

  it('shows cards on a phone for a table with an image column, unless it asks for the table', async () => {
    setViewport(390);
    const phone = renderBlock(garage());
    await waitFor(() => expect(phone.container.querySelectorAll('li.card')).toHaveLength(2));
    expect(screen.queryByRole('table')).toBeNull();
    cleanup();
    renderBlock(garage({ layout: 'table' }));
    expect(await screen.findByRole('table')).toBeInTheDocument();
  });

  it('keeps the table on a desktop, and on a phone when there is no image column', async () => {
    renderBlock(garage());
    expect(await screen.findByRole('table')).toBeInTheDocument();
    cleanup();
    setViewport(390);
    renderBlock(garage({ columns: columns.slice(1) }));
    expect(await screen.findByRole('table')).toBeInTheDocument();
  });

  it('runs row actions from card buttons', async () => {
    const { container } = renderBlock(garage({
      layout: 'cards',
      row_action: { run: 'rate', input: 'car' },
      row_actions: [{ run: 'add_service', label: 'Add service', icon: 'plus', inputs: { car: 'id' } }],
    }));
    await waitFor(() => expect(container.querySelectorAll('li.card')).toHaveLength(2));
    const posted: Record<string, unknown>[] = [];
    vi.mocked(request).mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'POST') {
        posted.push(JSON.parse(String(init.body)));
        return { run_id: 'run_1', deliverable_id: id, action: 'rate', triggered_by: 'user:owner@test.invalid', surface: 'owner',
          guest_label: null, status: 'queued', outcome_summary: null, error: null, task_id: null, submission_id: null,
          created_at: '2026-11-17T00:00:00Z', completed_at: null, conversation_id: null, share_id: null, inputs: {}, params: {},
          steps: [], owner_attention: null } as never;
      }
      return { items: [], can_act: true, can_inspect: true } as never;
    });
    const card = container.querySelector('li.card') as HTMLElement;
    // A visible label, not an icon only, and a direct run button for the keyed action.
    expect(await within(card).findByLabelText('Add service · wagon', { selector: 'summary' })).toHaveTextContent('Add service');
    await fireEvent.click(await within(card).findByRole('button', { name: /Rate car/ }));
    await waitFor(() => expect(posted).toHaveLength(1), { timeout: 3000 });
    expect(posted[0].inputs).toEqual({ car: 'wagon' });
  });

  it('keeps footers as totals under the cards', async () => {
    const { container } = renderBlock(garage({
      layout: 'cards', columns: columns.map(column => column.key === 'km' ? { ...column, footer: 'sum' } : column),
    }));
    await waitFor(() => expect(container.querySelector('.totals')).toHaveTextContent(/Odometer\s*Sum: 83,000\s*km/));
  });
});

describe('data_table list rows', () => {
  it('shows a tone tile, title and detail lines and a trailing value', async () => {
    const { container } = renderBlock({
      type: 'data_table', row_key: 'id', layout: 'list', trailing_column: 'when',
      columns: [
        { key: 'name', label: 'What', priority: 1 },
        { key: 'detail', label: 'Detail', priority: 1 },
        { key: 'when', label: 'When', priority: 2 },
      ],
      rows: [{ id: 'a', name: 'Inspection', detail: 'Family Wagon', when: '31 Jan 2027', tone: 'warning' }],
    });
    await waitFor(() => expect(container.querySelectorAll('li.row')).toHaveLength(1));
    const row = container.querySelector('li.row')!;
    expect(row.querySelector('.rich-icon-tile')).toHaveClass('tone-warning');
    expect(row.querySelector('.title')).toHaveTextContent('Inspection');
    expect(row.querySelector('.subtitle')).toHaveTextContent('Family Wagon');
    expect(row.querySelector('.when')).toHaveTextContent('31 Jan 2027');
    // The tone is named for assistive technology, never printed as the raw enum.
    expect(row).toHaveTextContent('Warning');
    expect(row).not.toHaveTextContent('warning');
  });
});

describe('links in expanded text', () => {
  type Case = { text: string; parts: [string, string | null][] };
  const cases: Case[] = JSON.parse(readFileSync(resolve(process.cwd(), '../tests/fixtures/prose_links.json'), 'utf8'));

  it.each(cases)('finds the links in "$text" as the shared cases say', ({ text, parts }) => {
    expect(linkParts(text).map(part => [part.text, part.href])).toEqual(parts);
  });

  it('shows a URL in the details of an opened row as a link, and nothing else as markup', async () => {
    const notes = 'Offer: https://example.org/hosting/offer, or javascript:alert(1) and <b>bold</b> text here.';
    const { container } = renderBlock({
      type: 'data_table', row_key: 'id', layout: 'list', expandable: true, title_column: 'text',
      columns: [{ key: 'text', label: 'What' }, { key: 'notes', label: 'Details' }],
      rows: [{ id: 'a', text: 'Renew the hosting contract?', notes }],
    });
    await waitFor(() => expect(container.querySelectorAll('li.row')).toHaveLength(1));
    await fireEvent.click(container.querySelector('button.row-head') as HTMLElement);
    const prose = container.querySelector('.row-more .prose') as HTMLElement;
    expect([...prose.querySelectorAll('a')].map(link => [link.getAttribute('href'), link.getAttribute('rel')])).toEqual([
      ['https://example.org/hosting/offer', 'noopener noreferrer'],
    ]);
    expect(prose.textContent?.trim()).toBe(notes);
    expect(prose.querySelector('b')).toBeNull();
  });
});

describe('period filter chips', () => {
  const period = (options: string[]) => renderBlock(
    { type: 'select', param: 'period', title: 'Period' },
    { params: { period: { type: 'enum', options, default: options[0] } } },
  );

  it('shows four short choices as chips and five as a dropdown', async () => {
    const four = period(['Today', '7 days', '30 days', 'Year']);
    const group = await waitFor(() => {
      const found = four.container.querySelector('.choices') as HTMLElement;
      expect(found).not.toBeNull();
      return found;
    });
    expect([...group.querySelectorAll('button')].map(button => button.textContent?.trim())).toEqual(['Today', '7 days', '30 days', 'Year']);
    expect(group.querySelector('button[aria-pressed="true"]')).toHaveTextContent('Today');
    cleanup();
    const five = period(['Today', '7 days', '30 days', 'Year', 'All']);
    await waitFor(() => expect(five.container.querySelector('[data-filter-type="enum"]')).not.toBeNull());
    expect(five.container.querySelector('.choices')).toBeNull();
  });
});

describe('data_table expandable list rows', () => {
  const longText = 'The contract ends on 31 December. Offer: 2,400 per year when paid in advance, otherwise 2,820.\nRecommended to renew.';
  const list = (changes: Record<string, unknown> = {}) => ({
    type: 'data_table', row_key: 'id', layout: 'list', expandable: true, title: 'Decide', icon: 'scale', color: 'violet', count: true,
    title_column: 'text', status_column: 'marker', icon_column: 'kind_icon', color_column: 'kind_hue', icon_label_column: 'kind',
    row_actions: [{ run: 'add_service', label: 'Snooze', icon: 'clock', inputs: { car: 'id' } }],
    columns: [
      { key: 'text', label: 'What' }, { key: 'marker', label: 'Marker' }, { key: 'kind', label: 'Kind' },
      { key: 'due', label: 'Due' }, { key: 'by', label: 'Recorded by' }, { key: 'notes', label: 'Details' },
    ],
    rows: [
      { id: 'a', text: 'Renew the hosting contract?', marker: 'overdue 3 d', tone: 'critical', kind: 'Decide', kind_icon: 'scale', kind_hue: 'violet', due: '11. 12.', by: 'riker', notes: longText },
      { id: 'b', text: 'Pick the garden furniture', marker: '', kind: 'Decide', kind_icon: 'scale', kind_hue: 'violet', due: '', by: 'mara', notes: '' },
    ],
    ...changes,
  });

  it('shows only the text and one marker, and opens facts, long text and labelled actions on tap', async () => {
    const { container } = renderBlock(list());
    await waitFor(() => expect(container.querySelectorAll('li.row')).toHaveLength(2));
    const row = container.querySelector('li.row') as HTMLElement;
    expect(row).toHaveTextContent('Renew the hosting contract?');
    expect(row.querySelector('.badge')).toHaveTextContent('overdue 3 d');
    // Collapsed: nothing else of the record is in the DOM.
    expect(row).not.toHaveTextContent('riker');
    expect(row).not.toHaveTextContent('31 December');
    expect(row.querySelector('button.row-head')).toHaveAttribute('aria-expanded', 'false');
    await fireEvent.click(row.querySelector('button.row-head') as HTMLElement);
    expect(row.querySelector('button.row-head')).toHaveAttribute('aria-expanded', 'true');
    const facts = row.querySelector('.row-more .facts') as HTMLElement;
    // Short values are chips (only the ones that are set); the long text is a paragraph with its line break kept.
    expect(facts).toHaveTextContent('Due11. 12.');
    expect(facts).toHaveTextContent('Recorded byriker');
    expect(row.querySelector('.row-more .prose')).toHaveTextContent('The contract ends on 31 December.');
    expect(row.querySelector('.row-more .prose')?.textContent).toContain('\n');
    expect(await within(row).findByLabelText('Snooze · a', { selector: 'summary' })).toHaveTextContent('Snooze');
    await fireEvent.click(row.querySelector('button.row-head') as HTMLElement);
    expect(row.querySelector('.row-more')).toBeNull();
  });

  it('leaves an unset fact out and opens one row at a time independently', async () => {
    const { container } = renderBlock(list());
    await waitFor(() => expect(container.querySelectorAll('li.row')).toHaveLength(2));
    const second = container.querySelectorAll('li.row')[1] as HTMLElement;
    await fireEvent.click(second.querySelector('button.row-head') as HTMLElement);
    expect(second.querySelector('.row-more .facts')).not.toHaveTextContent('Due');
    expect(second.querySelector('.row-more .prose')).toBeNull();
    expect((container.querySelectorAll('li.row')[0] as HTMLElement).querySelector('.row-more')).toBeNull();
  });

  it('marks the kind with its own icon and hue, and names the icon', async () => {
    const { container } = renderBlock(list());
    await waitFor(() => expect(container.querySelectorAll('li.row')).toHaveLength(2));
    const tile = container.querySelector('li.row .kind-icon') as HTMLElement;
    expect(tile).toHaveAttribute('aria-label', 'Decide');
    expect(tile.style.getPropertyValue('--kind-hue')).toBe('rgb(var(--chart-hue-violet))');
    expect(tile.querySelector('svg')).not.toBeNull();
  });

  it('heads the list with the icon, the title and the count, and hides an empty list when asked', async () => {
    const { container } = renderBlock(list());
    await waitFor(() => expect(container.querySelector('.table-heading')).not.toBeNull());
    const heading = container.querySelector('.table-heading') as HTMLElement;
    expect(heading.querySelector('h4')).toHaveTextContent('Decide');
    expect(heading.querySelector('.table-count')).toHaveTextContent('2');
    expect(heading.querySelector('.kind-icon')).not.toBeNull();
    cleanup();
    const hidden = renderBlock(list({ rows: [], hide_when_empty: true, empty: { title: 'Nothing to decide' } }));
    await waitFor(() => expect(hidden.container.querySelector('[data-rich-block-type="data_table"]')).toBeNull());
    expect(hidden.container).not.toHaveTextContent('Nothing to decide');
    cleanup();
    const shown = renderBlock(list({ rows: [], empty: { title: 'Nothing to decide' } }));
    await waitFor(() => expect(shown.container.querySelector('.rich-empty-state')).toHaveTextContent('Nothing to decide'));
  });
});

describe('empty states', () => {
  it('replaces an empty table with the declared sentence and its action, or a neutral line', async () => {
    const { container } = renderBlock(garage({ rows: [], empty: { title: 'No cars yet', body: 'Add your first car.', run: 'add_service' } }));
    await waitFor(() => expect(container.querySelector('.rich-empty-state')).toHaveTextContent('No cars yet'));
    expect(container.querySelector('.rich-empty-state')).toHaveTextContent('Add your first car.');
    await waitFor(() => expect(container.querySelector('.rich-empty-state button')).toHaveTextContent('Add service'));
    expect(screen.queryByRole('table')).toBeNull();
    cleanup();
    const neutral = renderBlock(garage({ rows: [] }));
    await waitFor(() => expect(neutral.container.querySelector('.rich-empty-state')).toHaveTextContent('Nothing here yet'));
    expect(screen.queryByRole('table')).toBeNull();
  });

  it('shows one empty state for a grid the author gave an empty text', async () => {
    renderBlock({ type: 'grid', children: [], empty: { title: 'No numbers yet' } });
    await screen.findByText('No numbers yet');
    // The viewer's toolbar has its own status line; the grid shows exactly one empty state.
    expect(screen.getAllByRole('status').filter(status => status.textContent?.includes('No numbers yet'))).toHaveLength(1);
  });

  it('shows a dashboard\'s populated items next to an empty metrics list, not its empty state', async () => {
    const { container } = render(RichDeliverable, { props: {
      instanceId: id, surface: 'standalone',
      payload: { title: 'Items', blocks: [{
        type: 'dashboard', metrics: [], items: [{ label: 'Open issues', value: 3 }], empty: { title: 'Nothing yet' },
      }] },
    } });
    await screen.findByText('Open issues');
    expect(container.querySelector('[data-rich-empty]')).toBeNull();
    cleanup();
    const none = render(RichDeliverable, { props: {
      instanceId: id, surface: 'standalone',
      payload: { title: 'Items', blocks: [{ type: 'dashboard', metrics: [], items: [], empty: { title: 'Nothing yet' } }] },
    } });
    await waitFor(() => expect(none.container.querySelector('[data-rich-empty]')).toHaveTextContent('Nothing yet'));
  });

  it.each(['grid', 'columns', 'card_grid', 'dashboard'])('leaves an empty %s container blank without an authored text', async (type) => {
    const { container } = render(RichDeliverable, { props: {
      instanceId: id, surface: 'standalone',
      payload: { title: 'Blank', blocks: [{ type, children: [] }, { type: 'markdown', content: 'Below the container' }] },
    } });
    await screen.findByText('Below the container');
    expect(container.querySelector('[data-rich-empty]')).toBeNull();
  });
});

describe('focus callout', () => {
  it('shows an icon tile, a title, one line and a button for the declared action', async () => {
    const { container } = renderBlock({
      type: 'callout', variant: 'focus', tone: 'warning', title: 'Inspection in 7 weeks',
      content: 'Due 31 January.', run: 'add_service',
    });
    const focus = await waitFor(() => {
      const found = container.querySelector('.rich-callout-focus');
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    expect(focus).toHaveClass('tone-warning');
    expect(focus.querySelector('.rich-icon-tile svg')).not.toBeNull();
    expect(focus).toHaveTextContent('Inspection in 7 weeks');
    expect(focus).toHaveTextContent('Due 31 January.');
    await waitFor(() => expect(within(focus).getByRole('button', { name: /Add service/ })).toBeInTheDocument());
  });

  it('leaves other callouts as they were', async () => {
    const { container } = renderBlock({ type: 'callout', variant: 'warning', title: 'Heads up', content: 'Careful.' });
    await screen.findByText('Heads up');
    expect(container.querySelector('.rich-callout-focus')).toBeNull();
    expect(container.querySelector('.rich-callout')).toHaveClass('tone-warning');
  });
});
