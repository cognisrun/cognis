import { zonedDay } from './clock';
import type { MoveTarget, PlanPreset } from './types';

const DAY_MS = 86_400_000;

/**
 * The day a plan preset puts an item on, as `YYYY-MM-DD` in the document zone (cognis/models/rich_items.py
 * `PlanSlot`): today's date, the Monday of the current week for this week, and '' for later.
 */
export function planDay(preset: PlanPreset, now: number, zone: string): string {
  if (preset === 'later') return '';
  const { day, weekday } = zonedDay(now, zone);
  const start = preset === 'today' ? day : day - ((weekday + 6) % 7) * DAY_MS;
  return new Date(start).toISOString().slice(0, 10);
}

/** An item with its manual rank, as the list shows it (rank null: never placed by hand). */
export interface Ranked { key: string; rank: number | null }

/** Where a moved row lands: next to `anchor`, and the rank that keeps it there. */
export interface Move { anchor: string; place: 'before' | 'after'; rank: number }

/**
 * Moving `key` to position `to` of the shown rows `items` (counted without the row itself). The new rank lies
 * halfway between the new neighbours' ranks, one below the first or one above the last; a neighbour without a
 * rank does not count. Null when the row is already there.
 */
export function moveTo(items: Ranked[], key: string, to: number): Move | null {
  const from = items.findIndex((item) => item.key === key);
  const others = items.filter((item) => item.key !== key);
  const at = Math.max(0, Math.min(to, others.length));
  if (from < 0 || at === from || !others.length) return null;
  const before = at > 0 ? others[at - 1] : null;
  const after = at < others.length ? others[at] : null;
  const low = before?.rank ?? null;
  const high = after?.rank ?? null;
  const rank = low !== null && high !== null ? (low + high) / 2
    : high !== null ? high - 1
      : low !== null ? low + 1
        : at;
  return after ? { anchor: after.key, place: 'before', rank } : { anchor: before!.key, place: 'after', rank };
}

/** One group of a grouped list: its value and its rows, in the order they arrived. */
export interface ItemGroupView<T> { value: string; items: T[] }

/** Rows grouped by their group value, groups in the order their first row arrived. */
export function groupItems<T extends { group: string }>(items: T[]): ItemGroupView<T>[] {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const list = groups.get(item.group);
    if (list) list.push(item);
    else groups.set(item.group, [item]);
  }
  return [...groups].map(([value, members]) => ({ value, items: members }));
}

/** One column of a board: its group value, the label it shows and its rows. */
export interface BoardColumn<T> { value: string; label: string; items: T[] }

/**
 * A board's columns: the move targets first, in their order and with their labels (a target without
 * rows stays, so it still takes a drop), then any other group value in the order its first row arrived.
 */
export function boardColumns<T extends { group: string }>(items: T[], targets: readonly MoveTarget[] = []): BoardColumn<T>[] {
  const columns = new Map<string, BoardColumn<T>>();
  for (const target of targets) {
    if (!columns.has(target.value)) columns.set(target.value, { value: target.value, label: target.label, items: [] });
  }
  for (const item of items) {
    const column = columns.get(item.group);
    if (column) column.items.push(item);
    else columns.set(item.group, { value: item.group, label: item.group, items: [item] });
  }
  return [...columns.values()];
}

/** One swimlane of a board: its value, all its rows, and the board's full set of columns holding them. */
export interface BoardLane<T> { value: string; items: T[]; columns: BoardColumn<T>[] }

/** The board's rows split by lane value (lanes in the order their first row arrived), every lane with every column. */
export function boardLanes<T extends { group: string; lane: string }>(items: T[], targets: readonly MoveTarget[] = []): BoardLane<T>[] {
  const all = boardColumns(items, targets);
  return groupItems(items.map((item) => ({ item, group: item.lane }))).map((lane) => {
    const members = new Set(lane.items.map((entry) => entry.item));
    return {
      value: lane.value,
      items: lane.items.map((entry) => entry.item),
      columns: all.map((column) => ({ ...column, items: column.items.filter((item) => members.has(item)) })),
    };
  });
}
