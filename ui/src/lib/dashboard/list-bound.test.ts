import { describe, expect, it } from 'vitest';

import { canExpandList, listRows, needsNextPage, scrollEdges } from './list-bound';

describe('dashboard list bound', () => {
  const rows = ['a', 'b', 'c', 'd', 'e', 'f', 'g'];

  it('folds to the first rows and shows every loaded row once expanded', () => {
    expect(listRows(rows, 3, false)).toEqual(['a', 'b', 'c']);
    expect(listRows(rows, 3, true)).toEqual(rows);
    expect(listRows(['a'], 3, false)).toEqual(['a']);
  });

  it('offers to expand only when there is more to reveal', () => {
    expect(canExpandList(3, 3)).toBe(false);
    expect(canExpandList(4, 3)).toBe(true);
    expect(canExpandList(3, 3, true)).toBe(true);
  });

  it('reports which scroller edges have rows beyond them', () => {
    expect(scrollEdges({ scrollTop: 0, clientHeight: 300, scrollHeight: 900 })).toEqual({ before: false, after: true });
    expect(scrollEdges({ scrollTop: 300, clientHeight: 300, scrollHeight: 900 })).toEqual({ before: true, after: true });
    expect(scrollEdges({ scrollTop: 600, clientHeight: 300, scrollHeight: 900 })).toEqual({ before: true, after: false });
    expect(scrollEdges({ scrollTop: 0, clientHeight: 300, scrollHeight: 300 })).toEqual({ before: false, after: false });
  });

  it('asks for the next page near the end or when the rows do not fill the scroller', () => {
    expect(needsNextPage({ scrollTop: 0, clientHeight: 300, scrollHeight: 900 })).toBe(false);
    expect(needsNextPage({ scrollTop: 520, clientHeight: 300, scrollHeight: 900 })).toBe(true);
    expect(needsNextPage({ scrollTop: 0, clientHeight: 300, scrollHeight: 280 })).toBe(true);
  });
});
