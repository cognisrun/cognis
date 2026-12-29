import { describe, expect, it } from 'vitest';
import { itemCopy } from './copy';
import { moveDestinations, type DestinationContext } from './moves';
import type { ItemDeclaration } from './types';

// Wednesday 16 December 2026, 00:30 in Prague is still Tuesday 23:30 UTC.
const LATE_TUESDAY_UTC = Date.parse('2026-12-15T23:30:00Z');

const item: ItemDeclaration = {
  title_column: 'title',
  plan: { run: 'plan', inputs: { id: 'id' }, day_input: 'day', preset_input: 'preset', presets: ['today', 'this_week'], days: 2 },
  delegate: { run: 'hand_over', inputs: { id: 'id' }, target_input: 'owner', targets: [{ value: 'bob@example.com', label: 'Bob', kind: 'person' }] },
  group: { column: 'lane', move: { run: 'set_lane', inputs: { id: 'id' }, value_input: 'lane', targets: [{ value: 'later', label: 'Later on' }] } },
} as ItemDeclaration;

const context = (overrides: Partial<DestinationContext> = {}): DestinationContext => ({
  now: LATE_TUESDAY_UTC, zone: 'Europe/Prague', language: 'en', copy: itemCopy('en'),
  groups: ['doing', 'open'], group: 'open', slots: ['plan', 'delegate'], lists: [], row: { id: 'a', lane: 'open' }, ...overrides,
});

describe('move destinations', () => {
  it('offer the other groups, the plan presets and days in the document zone, owners and lists', () => {
    const lists = [{ id: 'later', document: 'doc', label: 'Later', slot: { run: 'set_state', inputs: { id: 'id' } }, arrive: () => {} }];
    expect(moveDestinations(item, context({ lists })).map((entry) => entry.id)).toEqual([
      'group:doing', 'group:later',
      'plan:today', 'plan:this_week', 'day:2026-12-17', 'day:2026-12-18',
      'owner:bob@example.com',
      'list:later',
    ]);
    const labels = Object.fromEntries(moveDestinations(item, context()).map((entry) => [entry.id, entry.label]));
    expect(labels['group:later']).toBe('Later on');
    expect(labels['day:2026-12-17']).toBe('Thu 17/12');
  });

  it('leave out gestures that do not apply to the row', () => {
    const ids = moveDestinations(item, context({ slots: [] })).map((entry) => entry.id);
    expect(ids).toEqual(['group:doing', 'group:later']);
    const guarded = { ...item, group: { ...item.group!, move: { ...item.group!.move!, when: { column: 'lane', equals: 'doing' } } } };
    expect(moveDestinations(guarded, context({ slots: [] }))).toEqual([]);
  });
});
