import { timeZone } from '$lib/rich-chart-time';
import { shortWhen, zonedDay } from './clock';
import type { ItemCopy, ItemLanguage } from './copy';
import { ITEM_PRIORITIES, ITEM_SLOTS, type ItemDeclaration, type ItemPriority, type ItemSlot, type ItemView } from './types';

const DAY_MS = 86_400_000;

/** A list-valued cell: an array, or that array as JSON text. Other values give an empty list. */
export function listCell(value: unknown): unknown[] {
  if (Array.isArray(value)) return value;
  if (typeof value === 'string' && value.trim().startsWith('[')) {
    try {
      const parsed: unknown = JSON.parse(value);
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }
  return [];
}

export function slotVisible(slot: Pick<ItemSlot, 'when'> | undefined, row: Record<string, unknown>): boolean {
  if (!slot) return false;
  if (!slot.when) return true;
  const value = row[slot.when.column];
  return slot.when.in ? slot.when.in.some((item) => item === value) : value === slot.when.equals;
}

/** Epoch ms of a due cell (ISO date or datetime), and whether it carries a time. */
export function dueInstant(value: unknown, zone: string): { at: number; dated: boolean } | null {
  if (typeof value !== 'string' || !value.trim()) return null;
  const text = value.trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(text)) {
    // A date without a time is the whole day in the document zone; compare by day.
    const day = Date.parse(`${text}T00:00:00Z`);
    return Number.isFinite(day) ? { at: day, dated: true } : null;
  }
  const at = Date.parse(text);
  return Number.isFinite(at) ? { at, dated: false } : null;
}

export function dueView(value: unknown, now: number, zone: string, language: ItemLanguage, copy: ItemCopy): ItemView['due'] {
  const tz = timeZone(zone);
  const due = dueInstant(value, tz);
  if (!due) return null;
  const today = zonedDay(now, tz).day;
  const day = due.dated ? due.at : zonedDay(due.at, tz).day;
  const days = Math.round((day - today) / DAY_MS);
  const late = due.dated ? days < 0 : due.at < now;
  const tone = late ? 'late' : days === 0 ? 'today' : '';
  const time = due.dated ? '' : new Intl.DateTimeFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', { timeZone: tz, hour: 'numeric', minute: '2-digit', hourCycle: 'h23' }).format(due.at);
  const named = days === 0 ? copy.today : days === -1 ? copy.yesterday : days === 1 ? copy.tomorrow : '';
  if (named) return { text: time && days >= 0 ? `${named} ${time}` : named, tone };
  if (due.dated) {
    const label = new Intl.DateTimeFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', { timeZone: 'UTC', weekday: 'short', day: 'numeric', month: 'numeric' }).format(due.at);
    return { text: label, tone };
  }
  return { text: shortWhen(due.at, now, tz, language), tone };
}

const text = (value: unknown) => (typeof value === 'string' || typeof value === 'number' ? String(value).trim() : '');
/** The group a row is in, as its header names it. */
export const groupOf = (item: ItemDeclaration, row: Record<string, unknown>) => (item.group ? text(row[item.group.column]) : '');
/** A key cell as the server reads it (cognis/core/rich_work.py `_cell_key`), untrimmed. */
const cellKey = (value: unknown) => (typeof value === 'string' || typeof value === 'number') && String(value) ? String(value) : null;

/** The verbs a row offers (each verb's `when`), in the order its `verbs_column` lists them. */
function orderedVerbs(item: ItemDeclaration, row: Record<string, unknown>) {
  const offered = item.work?.verbs.filter((verb) => slotVisible({ when: verb.when ?? undefined }, row)) ?? [];
  const order = item.work?.verbs_column ? listCell(row[item.work.verbs_column]).map(text) : [];
  const rank = (id: string) => { const at = order.indexOf(id); return at < 0 ? order.length : at; };
  return order.length ? [...offered].sort((a, b) => rank(a.id) - rank(b.id)) : offered;
}

export function itemView(
  row: Record<string, unknown>, rowKey: string, item: ItemDeclaration,
  context: { now: number; zone: string; language: ItemLanguage; copy: ItemCopy; images?: ReadonlyMap<string, string> },
): ItemView {
  const kindValue = item.kind_column ? text(row[item.kind_column]) : '';
  const declaredKind = kindValue ? item.kinds?.[kindValue] : undefined;
  const sourceLabel = item.source ? text(row[item.source.label_column]) : '';
  const url = item.source?.url_column ? text(row[item.source.url_column]) : '';
  const sourceIcon = item.source?.icon_column ? text(row[item.source.icon_column]) : '';
  // A source icon is an image of the list's image column, an https image or a named icon.
  const sourceImage = context.images?.get(sourceIcon) ?? (/^https:\/\//i.test(sourceIcon) ? sourceIcon : '');
  const priority = item.priority_column ? text(row[item.priority_column]) : '';
  const ownIcon = item.icon_column ? text(row[item.icon_column]) : '';
  const ownTint = item.tint_column ? text(row[item.tint_column]) : '';
  return {
    key: String(row[rowKey]),
    title: text(row[item.title_column]),
    kind: kindValue ? {
      value: kindValue, label: declaredKind?.label ?? kindValue,
      icon: ownIcon || declaredKind?.icon, hue: ownTint || declaredKind?.hue,
    } : null,
    note: item.note_column ? text(row[item.note_column]) : '',
    badge: item.badge_column ? text(row[item.badge_column]) : '',
    priority: (ITEM_PRIORITIES as string[]).includes(priority) ? priority as ItemPriority : null,
    due: item.due_column ? dueView(row[item.due_column], context.now, context.zone, context.language, context.copy) : null,
    source: sourceLabel || url ? {
      label: sourceLabel || url,
      // Only web links leave the document; other schemes stay text.
      url: /^https?:\/\//i.test(url) ? url : '',
      kind: item.source?.kind_column ? text(row[item.source.kind_column]) : '',
      icon: sourceImage ? '' : sourceIcon,
      image: sourceImage,
      lead: !!item.source?.lead,
    } : null,
    work: item.work_column ? listCell(row[item.work_column]).map(text).filter(Boolean) : [],
    muted: item.muted_column ? row[item.muted_column] === true : false,
    holder: item.holder_column ? {
      name: text(row[item.holder_column]),
      kind: item.holder_kind_column ? text(row[item.holder_kind_column]) : '',
      waitingOn: item.waiting_on_column ? text(row[item.waiting_on_column]) : '',
    } : null,
    group: groupOf(item, row),
    lane: item.group?.lane_column ? text(row[item.group.lane_column]) : '',
    rank: item.order && typeof row[item.order.rank_column] === 'number' && Number.isFinite(row[item.order.rank_column]) ? row[item.order.rank_column] as number : null,
    movable: !!item.order && slotVisible(item.order, row),
    options: item.decide?.options_column && slotVisible(item.decide, row) ? listCell(row[item.decide.options_column]).map(text).filter(Boolean).slice(0, 6) : [],
    slots: ITEM_SLOTS.filter((name) => slotVisible(item[name], row)),
    verbs: orderedVerbs(item, row),
    externalKey: item.work ? cellKey(row[item.work.context.key_column ?? rowKey]) : null,
  };
}
