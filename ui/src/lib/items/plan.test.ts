import { describe, expect, it } from 'vitest';
import { boardColumns, boardLanes, groupItems, moveTo, planDay } from './plan';
import { holderLine } from './holder';

// Wednesday 16 December 2026, 00:30 in Prague is still Tuesday 23:30 UTC.
const LATE_TUESDAY_UTC = Date.parse('2026-12-15T23:30:00Z');

describe('plan presets', () => {
  it('resolve the day in the document zone', () => {
    expect(planDay('today', LATE_TUESDAY_UTC, 'Europe/Prague')).toBe('2026-12-16');
    expect(planDay('today', LATE_TUESDAY_UTC, 'UTC')).toBe('2026-12-15');
    expect(planDay('this_week', LATE_TUESDAY_UTC, 'Europe/Prague')).toBe('2026-12-14');
    expect(planDay('this_week', Date.parse('2026-12-20T12:00:00Z'), 'Europe/Prague')).toBe('2026-12-14');
    expect(planDay('later', LATE_TUESDAY_UTC, 'Europe/Prague')).toBe('');
  });
});

describe('manual order', () => {
  const rows = [{ key: 'a', rank: 1 }, { key: 'b', rank: 2 }, { key: 'c', rank: 4 }];

  it('places a row halfway between its new neighbours', () => {
    expect(moveTo(rows, 'a', 1)).toEqual({ anchor: 'c', place: 'before', rank: 3 });
    expect(moveTo(rows, 'c', 0)).toEqual({ anchor: 'a', place: 'before', rank: 0 });
    expect(moveTo(rows, 'a', 2)).toEqual({ anchor: 'c', place: 'after', rank: 5 });
  });

  it('does nothing when the row stays where it is', () => {
    expect(moveTo(rows, 'b', 1)).toBeNull();
    expect(moveTo([{ key: 'a', rank: null }], 'a', 0)).toBeNull();
  });

  it('ignores neighbours nobody placed', () => {
    expect(moveTo([{ key: 'a', rank: null }, { key: 'b', rank: null }], 'b', 0)).toEqual({ anchor: 'a', place: 'before', rank: 0 });
  });
});

describe('groups', () => {
  it('keep the order their first row arrived in', () => {
    const items = [{ key: '1', group: 'B' }, { key: '2', group: 'A' }, { key: '3', group: 'B' }];
    expect(groupItems(items).map((group) => [group.value, group.items.map((item) => item.key)])).toEqual([['B', ['1', '3']], ['A', ['2']]]);
  });
});

describe('board', () => {
  const targets = [{ value: 'todo', label: 'To do' }, { value: 'doing', label: 'Doing' }, { value: 'done', label: 'Done' }];
  const rows = [
    { key: '1', group: 'doing', lane: 'Alice' }, { key: '2', group: 'todo', lane: 'Bob' },
    { key: '3', group: 'parked', lane: 'Alice' }, { key: '4', group: 'doing', lane: 'Bob' },
  ];

  it('leads with the move targets, empty ones included, then other values in row order', () => {
    expect(boardColumns(rows, targets).map((column) => [column.value, column.label, column.items.map((item) => item.key)])).toEqual([
      ['todo', 'To do', ['2']], ['doing', 'Doing', ['1', '4']], ['done', 'Done', []], ['parked', 'parked', ['3']],
    ]);
  });

  it('keeps empty target columns when there are no rows', () => {
    expect(boardColumns([], targets).map((column) => column.value)).toEqual(['todo', 'doing', 'done']);
  });

  it('splits rows into lanes in row order, every lane with every column', () => {
    const lanes = boardLanes(rows, targets);
    expect(lanes.map((lane) => lane.value)).toEqual(['Alice', 'Bob']);
    expect(lanes.map((lane) => lane.columns.map((column) => column.value))).toEqual([['todo', 'doing', 'done', 'parked'], ['todo', 'doing', 'done', 'parked']]);
    expect(lanes[0].columns.map((column) => column.items.map((item) => item.key))).toEqual([[], ['1'], [], ['3']]);
    expect(lanes[1].columns.map((column) => column.items.map((item) => item.key))).toEqual([['2'], ['4'], [], []]);
  });
});

describe('owner chip', () => {
  it('shows who it waits on only when that is someone else', () => {
    expect(holderLine({ name: 'Agent A', kind: 'Agent', waitingOn: 'Alice' })).toEqual({ holder: 'Agent A', kind: 'agent', waitingOn: 'Alice' });
    expect(holderLine({ name: 'Alice', kind: 'person', waitingOn: 'alice' })).toEqual({ holder: 'Alice', kind: 'person', waitingOn: '' });
    expect(holderLine({ name: ' ', kind: 'person', waitingOn: 'Bob' })).toBeNull();
  });
});
