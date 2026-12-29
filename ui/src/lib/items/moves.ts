/**
 * Where a row can be moved: the destinations an item list declares (cognis/models/rich_items.py
 * `ItemMove`, `PlanSlot.days`, `DelegateSlot.targets`, `ItemReceive`). A drag, the Move to… menu and
 * the `m` key offer the same destinations, and each runs the same declared action.
 *
 * Destination IDs: `group:<value>`, `plan:<preset>`, `day:<YYYY-MM-DD>`, `owner:<value>`,
 * `list:<list id>` and `position:<top|up|down>`.
 */
import { writable, type Readable } from 'svelte/store';
import { zonedDay } from './clock';
import type { ItemCopy, ItemLanguage } from './copy';
import { planDay } from './plan';
import { slotVisible } from './view';
import type { ItemDeclaration, ItemReceive, PlanPreset } from './types';

const DAY_MS = 86_400_000;

export type MoveKind = 'group' | 'plan' | 'owner' | 'list' | 'position';

export interface MoveDestination {
  id: string;
  kind: MoveKind;
  label: string;
  /** A short second reading, such as the date of a plan preset. */
  detail?: string;
  /** An owner destination reads as a person or an agent. */
  owner?: 'person' | 'agent';
}

/** Another item list of the document that takes rows (`item.receive`). */
export interface MoveList {
  id: string; document: string; label: string; slot: ItemReceive;
  /** Show a row moved in at once, until `finished` (its run) ends. */
  arrive(row: Record<string, unknown>, finished: Promise<unknown>): void;
}

const lists = writable<MoveList[]>([]);
/** The item lists that take rows, across the documents on screen. */
export const moveLists: Readable<MoveList[]> = { subscribe: lists.subscribe };

/** Offer this list's receive slot to the other lists of its document while it is shown. */
export function registerMoveList(entry: MoveList): () => void {
  lists.update((value) => [...value.filter((list) => list.id !== entry.id), entry]);
  return () => lists.update((value) => value.filter((list) => list !== entry));
}

/** The day `offset` days after today in the document zone, as `YYYY-MM-DD`. */
export function dayAfter(offset: number, now: number, zone: string): string {
  return new Date(zonedDay(now, zone).day + offset * DAY_MS).toISOString().slice(0, 10);
}

export interface DestinationContext {
  now: number;
  zone: string;
  language: ItemLanguage;
  copy: ItemCopy;
  /** The group values the list shows now, in order. */
  groups: string[];
  /** The group of the row being moved ('' without grouping). */
  group: string;
  /** The row's gestures: plan and delegate destinations need their slot to apply to the row. */
  slots: readonly string[];
  /** The other lists of the document that take rows. */
  lists: readonly MoveList[];
  /** The row: a gesture's `when` decides whether it applies. */
  row: Record<string, unknown>;
}

/** Every declared destination of a row except its own place, in menu order. */
export function moveDestinations(item: ItemDeclaration, context: DestinationContext): MoveDestination[] {
  const { copy, now, zone } = context;
  const out: MoveDestination[] = [];
  const move = item.group?.move;
  if (move && slotVisible(move, context.row)) {
    const labels = new Map((move.targets ?? []).map((target) => [target.value, target.label]));
    const values = [...context.groups, ...(move.targets ?? []).map((target) => target.value)];
    for (const value of new Set(values)) {
      if (value === context.group || value === '') continue;
      out.push({ id: `group:${value}`, kind: 'group', label: labels.get(value) ?? value });
    }
  }
  if (item.plan && context.slots.includes('plan')) {
    const format = new Intl.DateTimeFormat(context.language === 'cs' ? 'cs-CZ' : 'en-GB', { timeZone: 'UTC', weekday: 'short', day: 'numeric', month: 'numeric' });
    const names: Record<PlanPreset, string> = { today: copy.planToday, this_week: copy.planThisWeek, later: copy.planLater };
    for (const preset of item.plan.presets ?? ['today', 'this_week', 'later']) {
      const day = planDay(preset, now, zone);
      out.push({ id: `plan:${preset}`, kind: 'plan', label: names[preset], detail: preset === 'today' && day ? format.format(Date.parse(day)) : undefined });
    }
    for (let offset = 1; offset <= (item.plan.days ?? 0); offset += 1) {
      const day = dayAfter(offset, now, zone);
      out.push({ id: `day:${day}`, kind: 'plan', label: format.format(Date.parse(day)) });
    }
  }
  if (item.delegate?.target_input && context.slots.includes('delegate')) {
    for (const target of item.delegate.targets ?? []) {
      out.push({ id: `owner:${target.value}`, kind: 'owner', label: target.label, owner: target.kind });
    }
  }
  for (const list of context.lists.filter((entry) => slotVisible(entry.slot, context.row))) out.push({ id: `list:${list.id}`, kind: 'list', label: list.label });
  return out;
}
