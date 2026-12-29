import { get } from 'svelte/store';
import { describe, expect, it, vi } from 'vitest';
import { contributePaletteItems, contributedPaletteItems } from './contributions';

const titles = () => get(contributedPaletteItems).map((item) => item.title);

describe('page palette contributions', () => {
  it('lists mounted pages\u2019 actions until each page disposes them', () => {
    const run = vi.fn();
    const disposeList = contributePaletteItems('list', [{ id: 'done', title: 'Done \u00b7 3 selected', run }]);
    const disposeOther = contributePaletteItems('other', [{ id: 'refresh', title: 'Refresh' }].map((item) => ({ ...item, run: () => {} })));
    expect(titles()).toEqual(['Refresh', 'Done \u00b7 3 selected']);
    const [, done] = get(contributedPaletteItems);
    expect(done).toMatchObject({ kind: 'action' });
    done.run!();
    expect(run).toHaveBeenCalledOnce();
    disposeOther();
    expect(titles()).toEqual(['Done \u00b7 3 selected']);
    disposeList();
    expect(titles()).toEqual([]);
  });

  it('replaces a source\u2019s actions, and an earlier dispose leaves the newer ones', () => {
    const first = contributePaletteItems('list', [{ id: 'done', title: 'Done \u00b7 1 selected', run: () => {} }]);
    const second = contributePaletteItems('list', [{ id: 'done', title: 'Done \u00b7 2 selected', run: () => {} }]);
    expect(titles()).toEqual(['Done \u00b7 2 selected']);
    first();
    expect(titles()).toEqual(['Done \u00b7 2 selected']);
    second();
    expect(titles()).toEqual([]);
  });
});
