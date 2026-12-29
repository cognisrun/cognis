import { render } from '@testing-library/svelte';
import { describe, expect, it, vi } from 'vitest';

import { itemCopy } from '$lib/items/copy';
import type { ItemDeclaration } from '$lib/items/types';
import { itemView } from '$lib/items/view';
import ItemRow from './ItemRow.svelte';

const copy = itemCopy('en');
const declaration = {
  title_column: 'title', kind_column: 'kind', note_column: 'note', badge_column: 'reason', icon_column: 'icon',
  tint_column: 'tint', priority_column: 'level',
  kinds: { pr: { label: 'Change', icon: 'issue' } },
  source: { label_column: 'source', url_column: 'url', icon_column: 'source_icon' },
  priority: { run: 'set_priority', inputs: { key: 'key' }, priority_input: 'priority' },
} as unknown as ItemDeclaration;
const row = {
  key: 'tracker:a#1', title: 'Review the parser change', kind: 'pr', note: 'Asked yesterday → Review it',
  reason: 'Requested of you', icon: 'pull_request', tint: 'green', level: 'urgent', source: 'tracker',
  url: 'https://example.org/a/1', source_icon: 'https://example.org/icon.png',
};
const view = (cells: Record<string, unknown>) =>
  itemView(cells, 'key', declaration, { now: Date.parse('2026-01-05T09:00:00Z'), zone: 'UTC', language: 'en', copy });

describe('ItemRow priority, reason and icons', () => {
  it('shows the priority glyph, the row icon over the kind icon, the note, the reason and the source image', () => {
    const { container } = render(ItemRow, { item: view(row), copy, onaction: vi.fn(), onopen: vi.fn(), onmenu: vi.fn() });
    const glyph = container.querySelector<HTMLElement>('.priority-glyph');
    expect(glyph?.dataset.priority).toBe('urgent');
    expect(glyph?.getAttribute('aria-label')).toBe('Priority: Urgent');
    expect(container.querySelector('.item-note')?.textContent).toBe('Asked yesterday → Review it');
    expect(container.querySelector('.item-badge')?.textContent).toBe('Requested of you');
    expect(container.querySelector('.item-kind-icon')?.getAttribute('style')).toContain('--chart-hue-green');
    expect(container.querySelector<HTMLImageElement>('.item-source-image')?.src).toBe('https://example.org/icon.png');
  });

  it('keeps an unknown priority empty and draws the source initial when its icon is no web image', () => {
    const item = view({ ...row, level: 'p9', source_icon: 'javascript:alert(1)' });
    expect(item.priority).toBeNull();
    const { container } = render(ItemRow, { item, copy, onaction: vi.fn(), onopen: vi.fn(), onmenu: vi.fn() });
    expect(container.querySelector('.item-source-image')).toBeNull();
    expect(container.querySelector('.item-source-initial')?.textContent).toBe('T');
    expect(container.querySelector<HTMLElement>('.priority-glyph')?.dataset.priority).toBe('');
  });

  it('shows a source picture the list declares as an image, by its reference', () => {
    const images = new Map([['art_' + 'a'.repeat(32), '/media/tracker.png']]);
    const item = itemView({ ...row, source_icon: 'art_' + 'a'.repeat(32) }, 'key', declaration,
      { now: 0, zone: 'UTC', language: 'en', copy, images });
    const { container } = render(ItemRow, { item, copy, onaction: vi.fn(), onopen: vi.fn(), onmenu: vi.fn() });
    expect(container.querySelector<HTMLImageElement>('.item-source-image')?.getAttribute('src')).toBe('/media/tracker.png');
    expect(container.querySelector('.item-lead-image')).toBeNull();
  });

  it('leads with the source picture when the list says so', () => {
    const leading = { ...declaration, source: { ...declaration.source!, lead: true } } as ItemDeclaration;
    const item = itemView(row, 'key', leading, { now: 0, zone: 'UTC', language: 'en', copy });
    const { container } = render(ItemRow, { item, copy, onaction: vi.fn(), onopen: vi.fn(), onmenu: vi.fn() });
    expect(container.querySelector<HTMLImageElement>('.item-lead-image')?.getAttribute('src')).toBe('https://example.org/icon.png');
    expect(container.querySelector('.item-source-image')).toBeNull();
  });
});

describe('ItemRow verbs', () => {
  const verbs = (when: boolean) => ({
    ...declaration,
    work: {
      verbs: [
        { id: 'review', label: 'Review', mode: 'conversation', when: { column: 'can_review', equals: true } },
        { id: 'reply', label: 'Reply', mode: 'conversation' },
        { id: 'explain', label: 'Explain', mode: 'conversation' },
      ],
      inline: 2, agents: ['agent-a'], context: { system_column: 'source' },
    },
    _when: when,
  }) as unknown as ItemDeclaration;

  it("shows the row's first verbs as buttons that start that verb, instead of the start button", async () => {
    const onwork = vi.fn();
    const item = itemView({ ...row, can_review: true }, 'key', verbs(true), { now: 0, zone: 'UTC', language: 'en', copy });
    const { container, getByRole } = render(ItemRow, {
      item, copy, onaction: vi.fn(), onopen: vi.fn(), onmenu: vi.fn(), onwork, inlineVerbs: 2,
    });
    const shown = [...container.querySelectorAll<HTMLElement>('[data-item-verb]')].map((button) => button.textContent?.trim());
    expect(shown).toEqual(['Review', 'Reply']);
    expect(container.querySelector('[data-item-start]')).toBeNull();
    getByRole('button', { name: 'Reply: Review the parser change' }).click();
    expect(onwork).toHaveBeenCalledWith(expect.any(HTMLElement), 'reply');
  });

  it('offers the verbs in the order the row lists them', () => {
    const ordered = { ...verbs(true), work: { ...verbs(true).work!, verbs_column: 'order' } } as ItemDeclaration;
    const item = itemView({ ...row, can_review: true, order: '["explain", "review"]' }, 'key', ordered, { now: 0, zone: 'UTC', language: 'en', copy });
    expect(item.verbs.map((verb) => verb.id)).toEqual(['explain', 'review', 'reply']);
  });

  it('offers only the verbs the row allows, and none to a reader who cannot start work', () => {
    const item = itemView({ ...row, can_review: false }, 'key', verbs(false), { now: 0, zone: 'UTC', language: 'en', copy });
    const owner = render(ItemRow, { item, copy, onaction: vi.fn(), onopen: vi.fn(), onmenu: vi.fn(), onwork: vi.fn(), inlineVerbs: 2 });
    expect([...owner.container.querySelectorAll('[data-item-verb]')].map((button) => button.textContent?.trim())).toEqual(['Reply', 'Explain']);
    const reader = render(ItemRow, { item, copy, onaction: vi.fn(), onopen: vi.fn(), onmenu: vi.fn(), inlineVerbs: 2 });
    expect(reader.container.querySelector('[data-item-verb]')).toBeNull();
  });

  it('disables every verb while one verb of the row has a run going, and shows progress on that one', () => {
    const onwork = vi.fn();
    const base = itemView({ ...row, can_review: true }, 'key', verbs(true), { now: 0, zone: 'UTC', language: 'en', copy });
    const item = { ...base, verbStates: { review: { phase: 'busy' as const } } };
    const { container, getByRole } = render(ItemRow, { item, copy, onaction: vi.fn(), onopen: vi.fn(), onmenu: vi.fn(), onwork, inlineVerbs: 2 });
    const buttons = [...container.querySelectorAll<HTMLButtonElement>('[data-item-verb]')];
    expect(buttons.map((button) => button.disabled)).toEqual([true, true]);
    expect(buttons[0].getAttribute('aria-busy')).toBe('true');
    expect(buttons[1].getAttribute('aria-busy')).toBeNull();
    expect(getByRole('button', { name: 'Review – in progress: Review the parser change' })).toBe(buttons[0]);
    buttons[1].click();
    expect(onwork).not.toHaveBeenCalled();
  });

  it('turns the verb of a run that waits or is done into a follow-up and keeps the others startable', () => {
    const onwork = vi.fn();
    const base = itemView({ ...row, can_review: true }, 'key', verbs(true), { now: 0, zone: 'UTC', language: 'en', copy });
    const item = { ...base, verbStates: { review: { phase: 'followup' as const } } };
    const { container } = render(ItemRow, { item, copy, onaction: vi.fn(), onopen: vi.fn(), onmenu: vi.fn(), onwork, inlineVerbs: 2 });
    const buttons = [...container.querySelectorAll<HTMLButtonElement>('[data-item-verb]')];
    expect(buttons.map((button) => button.textContent?.trim())).toEqual(['Follow up', 'Reply']);
    expect(buttons.map((button) => button.disabled)).toEqual([false, false]);
    buttons[0].click();
    expect(onwork).toHaveBeenCalledWith(expect.any(HTMLElement), 'review');
  });
});

describe('ItemRow compact (a board card)', () => {
  const slots = (names: string[]) => ({ ...view(row), slots: names }) as ReturnType<typeof view>;
  const props = { copy, onaction: vi.fn(), onopen: vi.fn(), onmenu: vi.fn(), ondrag: vi.fn() };

  it('puts the done control in the title line, keeps ⋯ and leaves the dismiss × to the menu', () => {
    const item = slots(['done', 'drop']) as never;
    const { container } = render(ItemRow, { ...props, item, compact: true });
    expect(container.querySelector('.item-head .item-check-hit')).not.toBeNull();
    expect(container.querySelector('.item-more')).not.toBeNull();
    expect(container.querySelector('.item-dismiss')).toBeNull();
  });

  it('keeps the dismiss × and a leading done control of its own in a list', () => {
    const item = slots(['done', 'drop']) as never;
    const { container } = render(ItemRow, { ...props, item });
    expect(container.querySelector('.item-dismiss')).not.toBeNull();
    expect(container.querySelector('.item-head .item-check-hit')).toBeNull();
    expect(container.querySelector('.item-row > .item-check-hit')).not.toBeNull();
  });
});
