/** The item declaration of a `data_table` with `layout: "items"` (cognis/models/rich_items.py). */
export type ItemSlotName = 'done' | 'snooze' | 'edit' | 'decide' | 'delegate' | 'ask' | 'open' | 'drop';
export const ITEM_SLOTS: ItemSlotName[] = ['done', 'snooze', 'edit', 'decide', 'delegate', 'ask', 'open', 'drop'];

export interface ItemSlot {
  run: string;
  label?: string;
  inputs?: Record<string, string>;
  when?: { column: string; equals?: unknown; in?: unknown[] };
  /** Mapped inputs a form sends unchanged instead of showing; the row key's input always is. */
  fixed?: string[];
}
export type ClockRef = string | { param: string };
export interface SnoozeSlot extends ItemSlot {
  until_input: string;
  presets?: Array<'hour' | 'evening' | 'morning' | 'next_week' | 'pick'>;
  morning?: ClockRef;
  evening?: ClockRef;
}
export interface DecideSlot extends ItemSlot { choice_input?: string; options_column?: string }
export interface ItemKind { label: string; icon?: string; hue?: string }
export interface ItemDeclaration {
  title_column: string;
  kind_column?: string;
  kinds?: Record<string, ItemKind>;
  due_column?: string;
  source?: { label_column: string; url_column?: string; kind_column?: string };
  work_column?: string;
  detail?: { columns?: string[]; notes_column?: string; history_column?: string };
  capture?: { run: string; text_input: string; when_input?: string; kind_input?: string; placeholder?: string };
  /** Show the first N rows with an inline "show all" that expands the list in place. */
  limit?: number;
  done?: ItemSlot;
  snooze?: SnoozeSlot;
  edit?: ItemSlot;
  decide?: DecideSlot;
  delegate?: ItemSlot;
  ask?: ItemSlot;
  open?: ItemSlot;
  drop?: ItemSlot;
}

/** One row as the item row draws it. */
export interface ItemView {
  key: string;
  title: string;
  kind: { value: string; label: string; icon?: string; hue?: string } | null;
  due: { text: string; tone: 'late' | 'today' | '' } | null;
  source: { label: string; url: string; kind: string } | null;
  /** Work item IDs attached to the row; drawn by the live work card in a later phase. */
  work: string[];
  /** Decision options of the row, recommended first. */
  options: string[];
  /** The gestures this row offers (declared slots whose `when` matches). */
  slots: ItemSlotName[];
}
