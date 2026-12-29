import type { RichBlock } from '$lib/rich-deliverable';

/** The item declaration of a `data_table` with `layout: "items"` (cognis/models/rich_items.py). */
export type ItemSlotName = 'done' | 'snooze' | 'plan' | 'priority' | 'edit' | 'decide' | 'delegate' | 'ask' | 'open' | 'track' | 'reopen' | 'drop';
export const ITEM_SLOTS: ItemSlotName[] = ['done', 'snooze', 'plan', 'priority', 'edit', 'decide', 'delegate', 'ask', 'open', 'track', 'reopen', 'drop'];
/** Slots a selection can run on every selected row. */
export type BulkSlotName = 'done' | 'snooze' | 'plan' | 'priority' | 'drop';
/** A row's priority, most urgent first (ITEM_PRIORITIES in cognis/models/rich_items.py). */
export type ItemPriority = 'urgent' | 'high' | 'normal' | 'low';
export const ITEM_PRIORITIES: ItemPriority[] = ['urgent', 'high', 'normal', 'low'];
export type PlanPreset = 'today' | 'this_week' | 'later';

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
/** Plan for a day: `day_input` gets `YYYY-MM-DD` (empty for later), `preset_input` the preset. */
export interface PlanSlot extends ItemSlot {
  day_input: string; preset_input?: string; presets?: PlanPreset[];
  /** Also offer this many days from today; `preset_input` then gets `day`. */
  days?: number;
}
/** A value a row can be moved to (a lane, a state, an owner). */
export interface MoveTarget { value: string; label: string; kind?: 'person' | 'agent' }
/** Moving a row to another group runs `run` with the group's value in `value_input`. */
export interface ItemMove extends ItemSlot { value_input: string; targets?: MoveTarget[] }
/** Rows moved in from another list run `run` (inputs from the moved row), plus this list's own value. */
export interface ItemReceive extends ItemSlot { value_input?: string; value?: string }
/** Hand over; with targets, to the owner chosen into `target_input`. */
export interface DelegateSlot extends ItemSlot { target_input?: string; targets?: MoveTarget[] }
/** Set the priority: `priority_input` gets one of ITEM_PRIORITIES, or '' to clear the reader's choice. */
export interface PrioritySlot extends ItemSlot { priority_input: string }
/** Manual order by `rank_column`; a move runs the action with the new rank in `rank_input`. */
export interface ItemOrder extends ItemSlot { rank_column: string; rank_input: string }
/** Buttons that act on a whole group: `options_column` of its first row holds `[{value, label, count?}]`. */
export interface GroupChoice extends ItemSlot { choice_input: string; options_column: string }
export interface ItemGroup {
  /** The page `page_column` names opens with this param set to the first row's `page_value_column`. */
  page_param?: string; page_value_column?: string;
  choose?: GroupChoice;
  column: string; header_columns?: string[]; collapsed?: boolean; summary_column?: string; page_column?: string; move?: ItemMove;
  /** `columns`: the groups sit side by side as a board; the move targets lead the order, empty ones included. */
  layout?: 'list' | 'columns';
  /** A board's swimlanes: rows split by this column's value, each lane with every column. */
  lane_column?: string;
  /** Where one column fills most of the screen, a board opens scrolled past this group. */
  start_after?: string;
}
export interface ItemKind { label: string; icon?: string; hue?: string }
/** One way to start agent work on a row (cognis/models/rich_items.py `WorkVerb`). */
export interface WorkVerb {
  id: string;
  label: string;
  mode: 'conversation' | 'task';
  workflow?: string | null;
  /** Display filter only; the server checks it again on its own row. */
  when?: { column: string; equals?: unknown; in?: unknown[] } | null;
  /** The person says in their own words what to do: the text is required and the row shows no button for it. */
  request?: boolean;
}
/** An allowed agent and how many of its works from the list run at once (`WorkAgent`). */
export interface WorkAgent { id: string; max_parallel?: number }
export type WorkStageKind = 'agent' | 'gate' | 'watch' | 'communication' | 'action';
/** A pipeline a task verb can run (`WorkPipeline`, docs/specs/work-board-v2.md §9). */
export interface WorkPipeline {
  id: string;
  label: string;
  workflow: string;
  agent?: string | null;
  /** `authorizable: false` stages can never be allowed at the start (a `never` rule). */
  stages: { id: string; label: string; kind: WorkStageKind; authorizable?: boolean }[];
  authorize_default?: string[];
  when?: { column: string; equals?: unknown; in?: unknown[] } | null;
}
/** Starting agent work on a row (`POST /deliverables/{id}/work`). */
export interface ItemWork {
  verbs: WorkVerb[];
  /** The row's first N verbs show as buttons on the row. */
  inline?: number;
  /** A row field listing verb IDs: the row offers its verbs in that order, the listed ones first. */
  verbs_column?: string | null;
  /** Allowed agents; the first is the default. */
  agents: (string | WorkAgent)[];
  pipelines?: WorkPipeline[];
  context: {
    key_column?: string | null; system_column: string; url_column?: string | null; title_column?: string | null;
    description_column?: string | null; notes_column?: string | null; fields?: string[];
  };
  on_finish?: string | null;
}
/** The item's private notes (`ItemNotes`). */
export interface ItemNotesDeclaration {
  list_column: string;
  search_column?: string;
  /** Who can read the notes. */
  hint?: string;
  add: ItemSlot & { text_input: string };
  edit?: { run: string; id_input: string; text_input: string };
  delete?: { run: string; id_input: string };
}
export interface ItemDeclaration {
  title_column: string;
  /** The rows are sentences to read: no lead control, plain group headings, the detail on a tap. */
  reading?: boolean;
  kind_column?: string;
  kinds?: Record<string, ItemKind>;
  /** One short line under the title, such as why the row matters now. */
  note_column?: string;
  /** A short label that leads the meta line, such as why the row needs the reader. */
  badge_column?: string;
  /** The row's own icon name and hue; each falls back to the kind's. */
  icon_column?: string;
  tint_column?: string;
  /** One of ITEM_PRIORITIES or empty, shown as a glyph before the title. */
  priority_column?: string;
  due_column?: string;
  /** `icon_column`: a named icon or an https image; without one the label's initial shows. */
  /** `lead`: the source's picture leads the row in place of the done control (a list of sources, of people). */
  source?: { label_column: string; url_column?: string; kind_column?: string; icon_column?: string; lead?: boolean };
  work_column?: string;
  /** A row whose value here is true reads dimmed: its facts may be out of date. */
  muted_column?: string;
  /** Who has the item now (`holder_kind_column`: `person`, `agent` or another value) and who it waits on. */
  holder_column?: string;
  holder_kind_column?: string;
  waiting_on_column?: string;
  group?: ItemGroup;
  order?: ItemOrder;
  bulk?: BulkSlotName[];
  detail?: {
    columns?: string[]; notes_column?: string; history_column?: string;
    notes?: ItemNotesDeclaration;
    /** The document param that holds the open item's key while its detail or page is shown. */
    param?: string;
    /** Data-bound blocks, evaluated with `param` set to the open item's key. */
    sections?: RichBlock[];
    /** The page that shows the item in full, opened with `param` set. */
    page?: string;
  };
  capture?: { run: string; text_input: string; when_input?: string; kind_input?: string; placeholder?: string };
  /** Show the first N rows with an inline "show all" that expands the list in place. */
  limit?: number;
  done?: ItemSlot;
  snooze?: SnoozeSlot;
  plan?: PlanSlot;
  priority?: PrioritySlot;
  edit?: ItemSlot;
  decide?: DecideSlot;
  delegate?: DelegateSlot;
  ask?: ItemSlot;
  open?: ItemSlot;
  /** One tap: the item is already tracked elsewhere (a journal entry, a todo). */
  track?: ItemSlot;
  /** One tap: a closed item goes back to where it was. */
  reopen?: ItemSlot;
  drop?: ItemSlot;
  work?: ItemWork;
  /** The rows are finished agent work: the detail shows the whole result and opens the conversation. */
  run?: { id_column: string; result_column: string; cut_column?: string };
  receive?: ItemReceive;
}

/** One row as the item row draws it. */
export interface ItemView {
  key: string;
  title: string;
  kind: { value: string; label: string; icon?: string; hue?: string } | null;
  /** The line under the title; '' without `note_column`. */
  note: string;
  /** The short label that leads the meta line; '' without `badge_column`. */
  badge: string;
  priority: ItemPriority | null;
  due: { text: string; tone: 'late' | 'today' | '' } | null;
  /** `icon`: a named icon, `image` an https image; neither shows the label's initial. */
  source: { label: string; url: string; kind: string; icon: string; image: string; lead: boolean } | null;
  /** Work item IDs attached to the row; drawn by the live work card in a later phase. */
  work: string[];
  /** The row's facts may be out of date. */
  muted: boolean;
  /** Who has the item now and who it waits on; null when the list declares no holder. */
  holder: { name: string; kind: string; waitingOn: string } | null;
  /** The row's group value; '' without grouping. */
  group: string;
  /** The row's swimlane value; '' without `group.lane_column`. */
  lane: string;
  /** The row's manual rank; null without `order` or a numeric rank. */
  rank: number | null;
  /** The row offers reordering (`order` declared and its `when` matches). */
  movable: boolean;
  /** Decision options of the row, recommended first. */
  options: string[];
  /** The gestures this row offers (declared slots whose `when` matches). */
  slots: ItemSlotName[];
  /** The declared ways to start agent work that apply to this row; empty when it declares none. */
  verbs: WorkVerb[];
  /**
   * What the row's work does to each verb, from the live work of the row (set by the list that
   * watches it): `busy` while the verb's run is going (its button is disabled), `followup` while it
   * waits for the person or is done (its button follows it up).
   */
  verbStates?: Record<string, { phase: 'busy' | 'followup' }>;
  /** The external item the row is about (`work.context.key_column`, else the row key); null without `work`. */
  externalKey: string | null;
}
