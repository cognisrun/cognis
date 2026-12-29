<script lang="ts" module>
  /** The row an item page was opened from: back on the list, that row takes focus again. */
  let returnTo: { list: string; key: string } | null = null;
</script>

<script lang="ts">
  /**
   * `data_table` with `layout: "items"`: the rows as items the reader acts on in place. The
   * declaration maps each gesture to a document action; this block prefills inputs from the
   * row, runs direct slots optimistically with undo, opens the action's form for slots that ask
   * first (edit, ask, anything with inputs the row does not fill), and offers snooze and plan
   * presets, the detail sheet and quick capture. Rows can be selected for the declared bulk
   * slots, moved by hand when the list declares an order, and grouped by a column. The detail
   * shows the declared sections for the open item (its key in `detail.param`), or the item's page
   * on a wide screen, with the agent work on the item first.
   *
   * The rows of a `run` list are finished pieces of agent work. Such a row opens the card of its item. The item
   * comes from another item list on the page with the same `detail.param` and neither sections nor a page: its query
   * selects the item of the open work, and it shows only as that card (`card`). Work whose item is not there opens
   * in the same card on its own.
   *
   * Moving a row (a drag, Move to… in the row's ⋯ or the detail, or `m`) runs the declared action of
   * the destination (`$lib/items/moves`): the group's `move`, the plan slot for a day, the delegate
   * slot for an owner, or another list's `receive`. The row shows at its new place at once, with undo.
   */
  import { get } from 'svelte/store';
  import { onMount, tick, untrack } from 'svelte';
  import ItemList from '$lib/components/items/ItemList.svelte';
  import ItemMenu, { type PlanChoice, type SnoozeChoice } from '$lib/components/items/ItemMenu.svelte';
  import ListChecks from 'lucide-svelte/icons/list-checks';
  import MessageSquarePlus from 'lucide-svelte/icons/message-square-plus';
  import Play from 'lucide-svelte/icons/play';
  import Send from 'lucide-svelte/icons/send';
  import BulkBar from '$lib/components/items/BulkBar.svelte';
  import ItemDetailSheet, { type HistoryEntry } from '$lib/components/items/ItemDetailSheet.svelte';
  import ItemCapture from '$lib/components/items/ItemCapture.svelte';
  import ToastViewport from '$lib/components/ToastViewport.svelte';
  import { rowAnchorKey, verbStatesByRow } from '$lib/components/work/work-item-view';
  import { liveWork } from '$lib/components/work/live-work';
  import RichEmptyState from '../RichEmptyState.svelte';
  import Button from '../../ui/Button.svelte';
  import type { ColumnDef } from '../block-helpers';
  import { ACTIVE_PENDING_PHASES, getActionsContext, rowActionValues, type ActionDefinition, type TableRowAction } from '../actions';
  import { getLiveContext } from '../live-data';
  import { getRichViewerContext } from '../viewer-context';
  import { createKeyResolver, keymapProfile } from '$lib/rich/keymap';
  import { resolveNumberFormat } from '$lib/rich-value-format';
  import { timeZone } from '$lib/rich-chart-time';
  import { addUndoBar } from '$lib/stores/toasts';
  import { clockMinutes, shortWhen } from '$lib/items/clock';
  import { itemCopy, type ItemLanguage } from '$lib/items/copy';
  import { applyOverlays, createItemRunner, type ActOptions, type ItemRuntime } from '$lib/items/item-actions';
  import { moveDestinations, moveLists, registerMoveList, type MoveDestination } from '$lib/items/moves';
  import { resolveSnooze, type SnoozePreset } from '$lib/items/snooze';
  import { groupOf, itemView, listCell, slotVisible } from '$lib/items/view';
  import { moveTo, planDay, type Move } from '$lib/items/plan';
  import { rowNotes } from '$lib/items/notes';
  import { givesItem, workCardOf } from '$lib/items/work-card';
  import { contributePaletteItems } from '$lib/palette/contributions';
  import { inFront, pageFilterScope } from '$lib/items/page-filter';
  import type { BulkSlotName, ClockRef, ItemDeclaration, ItemSlot, ItemSlotName, ItemView, PlanPreset } from '$lib/items/types';
  import type { RichBlock } from '$lib/rich-deliverable';
  import type { ShownWorkItem } from '$lib/stores/workItems';

  import Self from './ItemListBlock.svelte';

  let { block, rows, columns, label, passes = null, onmatches, card = null }: { block: RichBlock; rows: Record<string, unknown>[]; columns: ColumnDef[]; label: string;
    /** The page's filter: only rows that pass show, all of them, in closed groups and past the limit too. */
    passes?: ((row: Record<string, unknown>) => boolean) | null;
    /** How many rows show, counting changes not saved yet, and whether the card of a piece of work is open. */
    onmatches?: (count: number, cardOpen: boolean) => void;
    /** Draw only the detail of the one row, for this piece of work on it; `view` stands in until the row is there. */
    card?: { view: ItemView; run: { id: string; title: string; text: string; cut: boolean; seen: { label: string; run: () => void } | null };
      verbLabels: Record<string, string>; onclose: () => void } | null } = $props();
  const filtered = $derived(!!passes);
  const { narrowed } = pageFilterScope();

  const actions = getActionsContext();
  const actionState = actions?.state;
  const live = getLiveContext();
  const liveState = live?.state;
  const viewer = getRichViewerContext();
  // Outside a document viewer (previews) the list still answers to the reader's profile.
  const keys = viewer?.keys ?? createKeyResolver(() => get(keymapProfile));

  const item = $derived(block.item as ItemDeclaration);
  const rowKey = $derived(String(block.row_key));
  const zone = $derived(timeZone(viewer?.timezone()));
  const language: ItemLanguage = $derived(viewer?.language()
    ?? (resolveNumberFormat(viewer?.numberFormat(), block.number_format).locale?.toLowerCase().startsWith('cs') ? 'cs' : 'en'));
  const copy = $derived(itemCopy(language));
  const definitions = $derived(($actionState?.definitions && Object.keys($actionState.definitions).length ? $actionState.definitions : viewer?.actions()) ?? {});
  const params = $derived($liveState?.params ?? {});
  const canAct = $derived(!!$actionState?.canAct);
  const workCard = workCardOf(viewer);
  const { item: cardItem, open: cardOpener } = workCard;
  const givesCard = $derived(!card && givesItem(item));
  $effect(() => {
    if (!givesCard) return;
    const param = item.detail!.param!;
    const given = { param, value: $liveState?.result?.params?.[param], block, rows, columns };
    cardItem.set(given);
    return () => cardItem.update((current) => (current === given ? null : current));
  });

  let now = $state(Date.now());
  onMount(() => {
    const timer = setInterval(() => { now = Date.now(); }, 60_000);
    return () => clearInterval(timer);
  });

  // The runtime loads lazily with the document's action sheet; it exists before anyone can act.
  function runtime() {
    const value = actions?.runtime;
    if (!value) throw new Error(copy.failed);
    return value;
  }
  const itemRuntime: ItemRuntime = {
    begin: (...args) => runtime().begin(...args),
    discard: (id) => actions?.runtime?.discard(id),
    run: (...args) => runtime().run(...args),
  };
  const runner = actionState ? createItemRunner({
    runtime: itemRuntime, state: actionState,
    definitions: () => definitions, params: () => params, copy: () => copy,
    bar: (message, options) => addUndoBar(message, options),
  }) : null;
  const overlays = runner?.overlays;
  // Live work under rows: only the owner's view in the app has an origin, and only it loads the cards.
  const workOrigin = $derived(liveWork ? $actionState?.workOrigin ?? null : null);
  // Starting work is the owner's, on a list that declares how; the server finds the list by its block ID.
  const blockId = $derived(typeof block.id === 'string' && block.id ? block.id : null);
  const startsWork = $derived(!!workOrigin && !!blockId && !!item.work?.verbs.length);
  const documentId = $derived(actions?.runtime?.documentId());
  let WorkAnchor = $state<typeof import('$lib/components/work/WorkAnchor.svelte').default | null>(null);
  let WorkRowCard = $state<typeof import('$lib/components/work/WorkRowCard.svelte').default | null>(null);
  let WorkRuns = $state<typeof import('$lib/components/work/WorkRuns.svelte').default | null>(null);
  $effect(() => {
    if (!workOrigin) return;
    if (item.work) {
      if (!WorkRowCard) void import('$lib/components/work/WorkRowCard.svelte').then((module) => { WorkRowCard = module.default; });
    } else if (!WorkAnchor) void import('$lib/components/work/WorkAnchor.svelte').then((module) => { WorkAnchor = module.default; });
  });
  $effect(() => {
    if (workOrigin && (card || (item.work && detailKey)) && !WorkRuns) void import('$lib/components/work/WorkRuns.svelte').then((module) => { WorkRuns = module.default; });
  });

  // What the row's work does to its verbs, from the store the cards under the rows share: a verb whose run is
  // going is disabled until the run is terminal, one whose run waits or is done follows it up. The server's
  // state is the source, so it holds after a reload and on every device; a failed start never reaches it.
  let verbRows = $state<Record<string, Record<string, { phase: 'busy' | 'followup' }>>>({});
  const workOriginKey = $derived(workOrigin ? JSON.stringify([workOrigin.type, workOrigin.id]) : '');
  $effect(() => {
    const key = workOriginKey;
    if (!key || !item.work) { verbRows = {}; return; }
    // Keyed by value above: a new origin object with the same contents keeps the subscription.
    const origin = untrack(() => workOrigin)!;
    let stop = () => {};
    let gone = false;
    void import('$lib/stores/workItems').then(({ workItemsFor }) => {
      if (gone) return;
      stop = workItemsFor(origin).subscribe((items) => { verbRows = verbStatesByRow(items, origin); });
    });
    return () => { gone = true; stop(); };
  });

  // Rows moved in from another list show here at once, until their run ends and the reload has them.
  let arrivals = $state<Record<string, Record<string, unknown>>>({});
  function arrive(row: Record<string, unknown>, finished: Promise<unknown>) {
    const key = String(row[rowKey]);
    arrivals = { ...arrivals, [key]: row };
    void finished.finally(() => { const { [key]: _gone, ...rest } = arrivals; arrivals = rest; });
  }
  const shownRows = $derived.by(() => {
    if (givesCard) return [];
    const shown = applyOverlays(rows, rowKey, overlays ? $overlays ?? {} : {});
    const present = new Set(shown.map((row) => String(row[rowKey])));
    const all = [...shown, ...Object.entries(arrivals).filter(([key]) => !present.has(key)).map(([, row]) => row)];
    return passes ? all.filter(passes) : all;
  });
  $effect(() => { onmatches?.(shownRows.length, !!openRun); });
  // Images a list's image column declares, by reference: a source icon may name one.
  const images = $derived(new Map(columns.filter((column) => column.format === 'image').flatMap((column) => (column.images ?? [])
    .filter((image) => typeof image.ref === 'string' && typeof image.url === 'string' && image.url)
    .map((image) => [image.ref as string, image.url as string] as const))));
  const views = $derived(shownRows.map((row) => {
    const view = itemView(row, rowKey, item, { now, zone, language, copy, images });
    // Gestures need a reader who may act and an action that exists.
    return { ...view, slots: canAct ? view.slots.filter((slot) => definitions[item[slot]!.run]) : [], verbStates: verbRows[view.key] };
  }));
  const rowOf = (key: string) => shownRows.find((row) => String(row[rowKey]) === key);
  const externalKeys = $derived(views.flatMap((view) => (view.externalKey ? [view.externalKey] : [])));
  const verbLabels = $derived(Object.fromEntries((item.work?.verbs ?? []).filter((verb) => !verb.request).map((verb) => [verb.id, verb.label])));
  // A board of move targets shows its columns even with no rows: each still takes a drop.
  const board = $derived(item.group?.layout === 'columns'
    ? { targets: item.group.move?.targets ?? [], lanes: !!item.group.lane_column, startAfter: item.group.start_after } : null);
  // A declared limit shows the first rows; the reader expands the rest in place.
  let expanded = $state(false);
  const listed = $derived(item.limit && !expanded && !filtered ? views.slice(0, item.limit) : views);
  async function showAll() {
    // The button leaves with the expansion; focus moves to the first row it revealed.
    const first = views[listed.length]?.key;
    expanded = true;
    await tick();
    if (first) rowAnchor(first)?.focus();
  }
  const labels = $derived(Object.fromEntries((['done', 'snooze', 'plan', 'priority', 'edit', 'decide', 'delegate', 'ask', 'open', 'track', 'reopen', 'drop'] as ItemSlotName[])
    .flatMap((slot) => item[slot]?.label ? [[slot, item[slot]!.label]] : [])) as Partial<Record<ItemSlotName, string>>);

  function clock(ref: ClockRef | undefined, fallback: number): number {
    if (ref === undefined) return fallback;
    return clockMinutes(typeof ref === 'string' ? ref : params[ref.param]) ?? fallback;
  }
  const clocks = $derived({ morning: clock(item.snooze?.morning, 9 * 60), evening: clock(item.snooze?.evening, 19 * 60) });

  function values(slot: ItemSlot, row: Record<string, unknown>): Record<string, unknown> {
    return rowActionValues(definitions[slot.run], slot as TableRowAction, row, $liveState?.result?.action_options?.[slot.run]);
  }
  /** Whether the action's form must open first: by kind, by declaration, or for an input nothing filled. */
  function asksFirst(name: string, definition: ActionDefinition, filled: Record<string, unknown>): boolean {
    if (name === 'edit' || name === 'ask' || definition.chat || definition.confirm) return true;
    return Object.entries(definition.inputs ?? {}).some(([key, input]) => {
      // A required text input counts as filled only with text, whatever its (empty) default.
      if ('required' in input && input.required) return !String(filled[key] ?? '').trim();
      return !(key in filled) && (input.type === 'file' || !('default' in input));
    });
  }

  // `key` null: the menu is the selection's (a bulk snooze or plan).
  const viewDocument = viewer?.documentId?.() ?? '';
  let menu = $state<{ key: string | null; anchor: HTMLElement; mode: 'menu' | 'snooze' | 'decide' | 'plan' | 'move' | 'priority' } | null>(null);
  let detailKey = $state<string | null>(null);
  /** Whether work on the open item runs or waits, wherever it was started. */
  let workGoesOn = $state(false);
  // The list's identity on this device, for the row an item page returns to.
  const listId = $derived(`${viewer?.documentId?.() ?? ''}:${blockId ?? label}`);
  // The opened piece of work as it was: marking its result as seen may take the row off the list.
  let openRun = $state<{ view: ItemView; id: string; title: string; text: string; cut: boolean } | null>(null);
  function closeDetail() {
    detailKey = null;
    openRun = null;
    card?.onclose();
  }
  $effect(() => { if (card && views.length) detailKey = views[0].key; });
  function openDetail(view: ItemView) {
    if (item.run) {
      const row = rowOf(view.key) ?? rows.find((entry) => String(entry[rowKey]) === view.key) ?? {};
      openRun = { view, id: String(row[item.run.id_column] ?? ''), title: view.badge || view.title,
        text: String(row[item.run.result_column] ?? ''), cut: !!item.run.cut_column && row[item.run.cut_column] === true };
    }
    const page = item.detail?.page;
    const param = item.detail?.param;
    // A wide screen shows the item's own page; a phone the detail, full height.
    if (page && param && viewer?.openPage && window.innerWidth >= 720) {
      returnTo = { list: listId, key: view.key };
      viewer.openPage(page, { [param]: view.key });
      return;
    }
    detailKey = view.key;
  }
  $effect(() => {
    // Back from an item page: the row it was opened from takes focus again.
    if (!returnTo || returnTo.list !== listId || !views.length) return;
    const key = returnTo.key;
    returnTo = null;
    void tick().then(() => rowAnchor(key)?.focus());
    lastRow = key;
  });
  // Live work on the page opens in the same card, found by its item's key.
  $effect(() => {
    if (card || !item.run || !item.detail?.param) return;
    const open = (work: ShownWorkItem) => untrack(() => {
      const title = work.external?.title ?? work.title;
      openRun = { view: itemView({ [rowKey]: work.id, [item.title_column]: title }, rowKey, item, { now, zone, language, copy }), id: work.id, title: work.title, text: '', cut: false };
      detailKey = work.external?.key ?? rowAnchorKey(work.origin?.anchor) ?? work.id;
    });
    cardOpener.set(open);
    return () => cardOpener.update((current) => (current === open ? null : current));
  });
  // The open item's key in the detail param, for the sections; closing restores what it was.
  let paramBefore: { value: unknown } | null = null;
  $effect(() => {
    const name = item.detail?.param;
    const key = detailKey;
    if (!name || !live || card || givesCard) return;
    untrack(() => {
      if (key !== null) {
        paramBefore ??= { value: params[name] ?? '' };
        if (params[name] !== key) live.change(name, key);
      } else if (paramBefore) {
        const value = paramBefore.value;
        paramBefore = null;
        live.change(name, value);
      }
    });
  });
  // A link names the work to open (a notification about finished work): its row opens once, as the page loads, also
  // when a filter hides it. Work that is no longer in the list opens nothing.
  $effect(() => {
    const name = item.detail?.param;
    if (card || !item.run || !name || !workCard.linked || !$liveState?.result) return;
    workCard.linked = false;
    const row = rows.find((entry) => String(entry[rowKey]) === params[name]);
    if (!row) return;
    paramBefore = { value: '' };
    untrack(() => openDetail(itemView(row, rowKey, item, { now, zone, language, copy, images })));
  });
  // Only sections evaluated for the open item: the previous item's stay out while the new ones load.
  const evaluated = $derived(!!item.detail?.param && detailKey !== null && $liveState?.result?.params?.[item.detail.param] === detailKey);
  const sectionBlocks = $derived((evaluated ? item.detail?.sections : undefined) ?? []);
  const openItem = $derived(evaluated && item.run && $cardItem?.param === item.detail?.param && $cardItem?.value === detailKey ? $cardItem : null);
  let RichBlockView = $state<typeof import('../RichBlockView.svelte').default | null>(null);
  $effect(() => {
    if (sectionBlocks.length && !RichBlockView) void import('../RichBlockView.svelte').then((module) => { RichBlockView = module.default; });
  });
  /** Reply: the item's detail, where its latest work takes the next message. */
  function reply(view: ItemView) { detailKey = view.key; }
  let form = $state<{ id: number; run: string; values: Record<string, unknown>; fixed: Record<string, unknown>; key: string; label: string } | null>(null);
  let formCounter = 0;
  const menuItem = $derived(menu ? views.find((view) => view.key === menu!.key) ?? null : null);
  const detailItem = $derived(detailKey ? views.find((view) => view.key === detailKey) ?? null : null);

  function run(view: ItemView, name: ItemSlotName, extra: Record<string, unknown> = {}) {
    const slot = item[name];
    if (slot) gesture(view, slot, name, extra);
  }
  /** Run a declared gesture on the row: at once when nothing is left to ask, else through its form. */
  /** Resolves when the run it started ended (at once when nothing ran or a form opened). */
  function gesture(view: ItemView, slot: ItemSlot, name: string, extra: Record<string, unknown> = {}, shown: Partial<Pick<ActOptions, 'values' | 'hide' | 'label' | 'confirm' | 'once' | 'target'>> & { row?: Record<string, unknown> } = {}): Promise<unknown> {
    const row = shown.row ?? rowOf(view.key);
    const definition = definitions[slot.run];
    if (!row || !definition) return Promise.resolve();
    const filled = { ...values(slot, row), ...extra };
    // Runs at once only when nothing is left to ask: a gesture's own value (a snooze time,
    // a decision) fills its input, and a confirmation or other missing input opens the form prefilled.
    if (asksFirst(name, definition, filled)) {
      // The inputs the slot declares fixed, and the row's key when it is a text or number input,
      // go along unchanged (the form can send only those as they are); the rest is editable.
      const sendsAsIs = (input: string) => ['text', 'number'].includes(String(definition.inputs?.[input]?.type));
      const fixed = Object.fromEntries(Object.entries(slot.inputs ?? {})
        .filter(([input, column]) => ((column === rowKey && sendsAsIs(input)) || slot.fixed?.includes(input)) && input in filled)
        .map(([input]) => [input, filled[input]]));
      form = { id: ++formCounter, run: slot.run, values: filled, fixed, key: view.key, label: view.title };
      return Promise.resolve();
    }
    if (name === 'done' || name === 'drop' || name === 'snooze' || name === 'track' || name === 'reopen' || shown.hide) closeDetail();
    return runner?.act(slot.run, view.key, filled, { label: view.title, row, index: rows.findIndex((entry) => String(entry[rowKey]) === view.key), ...shown }) ?? Promise.resolve();
  }
  function onaction(view: ItemView, name: ItemSlotName, anchor: HTMLElement, choice?: string) {
    if (name === 'snooze') { menu = { key: view.key, anchor, mode: 'snooze' }; return; }
    if (name === 'priority') { menu = { key: view.key, anchor, mode: 'priority' }; return; }
    if (name === 'plan') {
      if (choice) { planFor(view, choice as PlanPreset); return; }
      menu = { key: view.key, anchor, mode: 'plan' };
      return;
    }
    if (name === 'decide') {
      const input = item.decide?.choice_input;
      if (choice !== undefined && input) { run(view, 'decide', { [input]: choice }); return; }
      if (input) { menu = { key: view.key, anchor, mode: 'decide' }; return; }
    }
    run(view, name);
  }
  const snoozeChoices = $derived.by((): SnoozeChoice[] => {
    const presets = item.snooze?.presets ?? ['hour', 'evening', 'morning', 'next_week', 'pick'];
    return presets.map((preset: SnoozePreset) => {
      if (preset === 'pick') return { preset, label: copy.pick, when: '', at: null };
      const resolved = resolveSnooze(preset, now, zone, clocks);
      const label = preset === 'evening' && resolved.tomorrow ? copy.eveningTomorrow
        : preset === 'morning' && !resolved.tomorrow ? copy.morningToday : copy[preset];
      return { preset, label, when: shortWhen(resolved.at, now, zone, language), at: resolved.at };
    });
  });

  // Planning a row for a day.
  const planChoices = $derived.by((): PlanChoice[] => {
    const presets = item.plan?.presets ?? ['today', 'this_week', 'later'];
    const format = new Intl.DateTimeFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', { timeZone: 'UTC', weekday: 'short', day: 'numeric', month: 'numeric' });
    const label = { today: copy.planToday, this_week: copy.planThisWeek, later: copy.planLater };
    return presets.map((preset: PlanPreset) => {
      const day = planDay(preset, now, zone);
      return { preset, label: label[preset], when: preset === 'today' && day ? format.format(Date.parse(day)) : '' };
    });
  });
  function planInputs(preset: PlanPreset): Record<string, unknown> {
    const slot = item.plan!;
    return { [slot.day_input]: planDay(preset, now, zone), ...(slot.preset_input ? { [slot.preset_input]: preset } : {}) };
  }
  function planFor(view: ItemView, preset: PlanPreset) {
    if (item.plan) run(view, 'plan', planInputs(preset));
  }

  // Selection and bulk actions: each runs the slot once per selected row, with one undo.
  let selected = $state<string[]>([]);
  // Publishing refuses bulk slots whose action confirms or chats, so a selection never skips a question.
  const bulkSlots = $derived(canAct ? (item.bulk ?? []).filter((slot) => item[slot] && definitions[item[slot]!.run]) : []);
  const selectedViews = $derived(selected.flatMap((key) => views.filter((view) => view.key === key)));
  function runBulk(name: BulkSlotName, extra: Record<string, unknown> = {}) {
    const slot = item[name];
    if (!slot || !runner) return;
    const entries = selectedViews.filter((view) => view.slots.includes(name)).flatMap((view) => {
      const row = rowOf(view.key);
      return row ? [{ rowKey: view.key, inputs: { ...values(slot, row), ...extra }, label: view.title, row, index: rows.findIndex((entry) => String(entry[rowKey]) === view.key) }] : [];
    });
    selected = [];
    void runner.actMany(slot.run, entries, copy.bulkDone(entries.length));
  }
  function onbulk(name: ItemSlotName, anchor: HTMLElement, choice?: string) {
    if (!bulkSlots.includes(name as BulkSlotName)) return;
    if (name === 'snooze') { menu = { key: null, anchor, mode: 'snooze' }; return; }
    if (name === 'priority') { menu = { key: null, anchor, mode: 'priority' }; return; }
    if (name === 'plan') {
      if (choice) runBulk('plan', planInputs(choice as PlanPreset));
      else menu = { key: null, anchor, mode: 'plan' };
      return;
    }
    runBulk(name as BulkSlotName);
  }
  // While rows are selected, ⌘K offers the bulk actions that need no further choice first.
  $effect(() => {
    if (!selected.length || !bulkSlots.length) return;
    const count = copy.selected(selected.length);
    const offered = bulkSlots.flatMap((slot) => slot === 'snooze' || slot === 'priority' ? []
      : slot === 'plan' ? planChoices.filter((choice) => choice.preset !== 'later').map((choice) => ({
        id: `plan:${choice.preset}`, title: `${choice.label} · ${count}`, run: () => runBulk('plan', planInputs(choice.preset)),
      }))
      : [{ id: slot, title: `${labels[slot] ?? copy[slot]} · ${count}`, run: () => runBulk(slot) }]);
    return contributePaletteItems(paletteSource, offered);
  });
  // The document's own shortcuts on this list's slots, in ⌘K: they act on the selection when the slot
  // runs in bulk, else on the row the reader was last on.
  let lastRow = $state<string | null>(null);
  $effect(() => {
    const declared = (viewer?.shortcuts?.() ?? []).filter((shortcut) => shortcut.slot && item[shortcut.slot as ItemSlotName]);
    const bulkSelection = (slot: ItemSlotName) => selected.length > 0 && bulkSlots.includes(slot as BulkSlotName);
    const row = lastRow ? views.find((view) => view.key === lastRow) ?? null : null;
    const offered = declared.flatMap((shortcut) => {
      const slot = shortcut.slot as ItemSlotName;
      if (bulkSelection(slot)) {
        return slot === 'snooze' || slot === 'plan' || slot === 'priority' ? [] : [{ id: `key:${shortcut.key}`, title: `${shortcut.label} · ${copy.selected(selected.length)}`, run: () => runBulk(slot as BulkSlotName) }];
      }
      if (!row || !row.slots.includes(slot)) return [];
      return [{ id: `key:${shortcut.key}`, title: `${shortcut.label} · ${row.title}`, run: () => {
        const anchor = rowAnchor(row.key);
        if (anchor) onaction(row, slot, anchor);
      } }];
    });
    return offered.length ? contributePaletteItems(`${paletteSource}:keys`, offered) : undefined;
  });

  // The rows themselves, for a search in ⌘K while the page is open and in front: choosing one opens its detail.
  // The same document can be open twice, so each list contributes under its own name.
  const instance = crypto.randomUUID();
  $effect(() => {
    if (viewer?.exportMode || card || !blockId || !views.length) return;
    return contributePaletteItems(`${paletteSource}:rows:${instance}`, views.map((view) => ({
      id: view.key, title: view.title, keywords: [view.key, view.source?.label, view.holder?.name].filter(Boolean).join(' '),
      available: () => inFront(scope?.querySelector<HTMLElement>('.item-list')), run: () => openDetail(view),
    })), { searchOnly: true });
  });

  // Moving a row by hand: the row shows at its new place until the list reloads in the new order.
  function onmove(view: ItemView, placed: Move) {
    const order = item.order;
    const row = rowOf(view.key);
    if (!order || !row || !runner) return;
    void runner.act(order.run, view.key, { ...values(order, row), [order.rank_input]: placed.rank }, {
      label: view.title, move: { anchor: placed.anchor, place: placed.place, values: { [order.rank_column]: placed.rank } },
    });
  }
  const canMove = $derived(canAct && !!item.order && !!definitions[item.order.run]);
  function moveToTop(view: ItemView) { moveBy(view, null); }
  /** Move the row one place up or down among its group's rows, or to the top (`step` null). */
  function moveBy(view: ItemView, step: number | null) {
    const peers = item.group ? listed.filter((entry) => entry.group === view.group && entry.lane === view.lane) : listed;
    const index = peers.findIndex((entry) => entry.key === view.key);
    const placed = moveTo(peers, view.key, step === null ? 0 : index + step);
    if (placed) onmove(view, placed);
  }

  // Moving a row elsewhere: the destinations the list declares, the same for a drag, Move to… and `m`.
  const groupValues = $derived([...new Set(listed.map((view) => view.group))]);
  const receives = $derived(canAct && !!item.receive && !!definitions[item.receive.run] && !!viewDocument);
  $effect(() => {
    if (!receives || !item.receive) return;
    return registerMoveList({ id: listId, document: viewDocument, label, slot: item.receive, arrive });
  });
  const otherLists = $derived($moveLists.filter((list) => list.document === viewDocument && list.id !== listId && !!definitions[list.slot.run]));
  function targetsOf(view: ItemView): MoveDestination[] {
    const row = rowOf(view.key);
    if (!canAct || !row) return [];
    const groupMove = item.group?.move;
    const declared = moveDestinations(item, { now, zone, language, copy, groups: groupValues, group: view.group, slots: view.slots, lists: otherLists, row });
    return declared.filter((entry) => entry.kind !== 'group' || (!!groupMove && !!definitions[groupMove.run]));
  }
  /** Every destination of the row, its place in the list included (Move to…). */
  function movesOf(view: ItemView): MoveDestination[] {
    if (!canMove || !view.movable) return targetsOf(view);
    const peers = item.group ? listed.filter((entry) => entry.group === view.group && entry.lane === view.lane) : listed;
    const index = peers.findIndex((entry) => entry.key === view.key);
    const place = (id: string, label: string) => ({ id: `position:${id}`, kind: 'position' as const, label });
    return [
      ...targetsOf(view),
      ...(index > 0 ? [place('top', copy.moveTop), place('up', copy.moveUp)] : []),
      ...(index >= 0 && index < peers.length - 1 ? [place('down', copy.moveDown)] : []),
    ];
  }
  function moveToDestination(view: ItemView, id: string) {
    const split = id.indexOf(':');
    const kind = id.slice(0, split);
    const value = id.slice(split + 1);
    const plan = item.plan;
    switch (kind) {
      case 'group': {
        const move = item.group?.move;
        if (move) gesture(view, move, 'move', { [move.value_input]: value }, { values: { [item.group!.column]: value } });
        return;
      }
      case 'plan': if (plan) moveWith(view, 'plan', planInputs(value as PlanPreset)); return;
      case 'day':
        if (plan) moveWith(view, 'plan', { [plan.day_input]: value, ...(plan.preset_input ? { [plan.preset_input]: 'day' } : {}) });
        return;
      case 'owner':
        if (item.delegate?.target_input) moveWith(view, 'delegate', { [item.delegate.target_input]: value });
        return;
      case 'list': {
        const list = otherLists.find((entry) => entry.id === value);
        const row = rowOf(view.key);
        const own = list?.slot.value_input && list.slot.value ? { [list.slot.value_input]: list.slot.value } : {};
        if (list && row) list.arrive(row, gesture(view, list.slot, 'receive', own, { hide: true }));
        return;
      }
      case 'position': moveBy(view, value === 'top' ? null : value === 'up' ? -1 : 1);
    }
  }
  /**
   * Run a move whose value fills an input the row prefills from a column (the day it is planned for,
   * its owner): the row shows that value at once, unless the action declares its own optimistic change.
   */
  function moveWith(view: ItemView, name: 'plan' | 'delegate', extra: Record<string, unknown>) {
    const slot = item[name];
    if (!slot) return;
    const echoed = definitions[slot.run]?.optimistic ? {} : Object.fromEntries(Object.entries(extra)
      .flatMap(([input, value]) => slot.inputs?.[input] ? [[slot.inputs[input], value]] : []));
    void gesture(view, slot, name, extra, Object.keys(echoed).length ? { values: echoed } : {});
  }
  function openMoveTo(view: ItemView, anchor: HTMLElement) {
    if (movesOf(view).length) menu = { key: view.key, anchor, mode: 'move' };
  }

  // Grouping: the header facts come from the group's first row.
  // What was just asked for a group, until its run ended: the header says so and offers nothing meanwhile.
  // The document's pending runs hold it, so it survives a change of page. It holds for the group of that name
  // under the same choices (two areas can each have one), and wherever a row the group had is still in it.
  // The page's own params (which area it shows): what other pages chose says nothing about this group.
  const pageParams = live?.filterParams;
  const pageChoices = $derived(JSON.stringify(($pageParams ?? []).map((name) => [name, $liveState?.result?.params[name] ?? params[name] ?? null])));
  const sending = $derived.by(() => {
    const groups = new Map(rows.map((row) => [String(row[rowKey]), groupOf(item, row)]));
    return new Map(($actionState?.pending ?? []).flatMap((entry): [string, string][] => {
      if (typeof entry.fixed.__target !== 'string' || !ACTIVE_PENDING_PHASES.includes(entry.phase)) return [];
      const [list, group, members, chosen] = JSON.parse(entry.fixed.__target) as [string, string, string[], string];
      return list === (blockId ?? label) && (chosen === pageChoices || members.some((key) => groups.get(key) === group)) ? [[group, String(entry.inputs[item.group?.choose?.choice_input ?? ''] ?? '')]] : [];
    }));
  });
  function chooseForGroup(view: ItemView, slot: ItemSlot, value: string, name: string, row: Record<string, unknown>) {
    if (sending.has(view.group)) return;
    const members = rows.filter((entry) => groupOf(item, entry) === view.group).map((entry) => String(entry[rowKey]));
    const target = JSON.stringify([blockId ?? label, view.group, members, pageChoices]);
    void gesture(view, slot, 'choose', { [item.group!.choose!.choice_input]: value }, { row, label: `${name}, ${view.group}`, confirm: true, once: true, target });
  }
  const choiceName = (row: Record<string, unknown>, value: string) => {
    const entries = listCell(row[item.group?.choose?.options_column ?? '']) as { value?: unknown; label?: unknown }[];
    return String(entries.find((entry) => entry?.value === value)?.label ?? value);
  };
  const groupFacts = (members: ItemView[]) => {
    const first = members[0] && rowOf(members[0].key);
    if (!first) return '';
    const sent = sending.get(members[0].group);
    return [...(item.group?.header_columns ?? []).map((key) => cellText(first[key])), sent ? copy.sending(choiceName(first, sent)) : ''].filter(Boolean).join(' · ');
  };
  // A group's own page (an area's), named by its first row; offered only when the document has it.
  const groupPage = (members: ItemView[]) => {
    const column = item.group?.page_column;
    const first = column && members[0] ? rowOf(members[0].key) : undefined;
    const page = first && column ? cellText(first[column]) : '';
    if (!page || !viewer?.openPage || !viewer.hasPage?.(page)) return null;
    const { page_param: param, page_value_column: value } = item.group!;
    return () => viewer.openPage!(page, param && value ? { [param]: first?.[value] } : undefined);
  };
  // A group's menu on a phone: what its header shows as buttons on a wide screen.
  let groupMenu = $state<{ name: string; entries: { id: string; label: string; run: () => void }[]; anchor: HTMLElement } | null>(null);
  // What the reader can do to a whole group at once, from its first row as shown: a menu that stays
  // open while the data changes still sends what its label named.
  const groupChoices = (members: ItemView[]) => {
    const slot = item.group?.choose;
    const first = members[0] && rowOf(members[0].key);
    if (!slot || !first || !canAct || sending.has(members[0].group) || !definitions[slot.run] || !slotVisible(slot, first)) return [];
    // A filter or the list's limit may hide members: the button then says how many it really acts on.
    const loaded = rows.filter((row) => groupOf(item, row) === members[0].group).length;
    return listCell(first[slot.options_column]).flatMap((entry) => {
      const { value, label: name, count } = (entry ?? {}) as { value?: unknown; label?: unknown; count?: unknown };
      const total = typeof count === 'number' ? count : loaded;
      const scope = total > members.length ? ` · ${copy.wholeGroup(total)}` : '';
      return typeof value === 'string' && value ? [{ value, label: String(name ?? value) + scope, run: () => { chooseForGroup(members[0], slot, value, String(name ?? value), first); } }] : [];
    });
  };
  // Kept per document and list, as the document's filters are (`cognis-rich-params:<document>`).
  const paletteSource = $derived(`items:${viewDocument}:${blockId ?? label}`);
  const groupStorage = $derived(item.group && viewDocument ? `cognis-items-groups:${viewDocument}:${blockId ?? label}` : null);

  // Detail sheet content.
  const columnLabel = (key: string) => columns.find((column) => column.key === key)?.label ?? key;
  const cellText = (value: unknown) => value === null || value === undefined ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value);
  const detailRow = $derived(detailKey ? rowOf(detailKey) : undefined);
  const fields = $derived(detailRow ? (item.detail?.columns ?? []).map((key) => ({ label: columnLabel(key), value: cellText(detailRow[key]) })).filter((field) => field.value) : []);
  const noteInput = $derived(item.edit && item.detail?.notes_column
    ? Object.entries(item.edit.inputs ?? {}).find(([, column]) => column === item.detail!.notes_column)?.[0] : undefined);
  const note = $derived(detailRow && item.detail?.notes_column
    ? { value: cellText(detailRow[item.detail.notes_column]), editable: !!noteInput && !!detailItem?.slots.includes('edit') } : null);
  const history = $derived.by((): HistoryEntry[] => {
    if (!detailRow || !item.detail?.history_column) return [];
    const format = new Intl.DateTimeFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', { timeZone: zone, day: 'numeric', month: 'numeric', hour: 'numeric', minute: '2-digit', hourCycle: 'h23' });
    return listCell(detailRow[item.detail.history_column]).flatMap((entry) => {
      if (!entry || typeof entry !== 'object') return [];
      const record = entry as Record<string, unknown>;
      const at = typeof record.at === 'string' ? Date.parse(record.at) : NaN;
      return [{ at: Number.isFinite(at) ? format.format(at) : '', actor: cellText(record.actor), text: cellText(record.text) }];
    }).slice(0, 50);
  });
  function saveNote(text: string) {
    if (!detailItem || !noteInput || !item.edit) return;
    const row = rowOf(detailItem.key);
    if (!row) return;
    void runner?.act(item.edit.run, detailItem.key, { ...values(item.edit, row), [noteInput]: text }, { label: detailItem.title });
  }

  // The item's notes, for a reader who has any to see or may write one.
  const notesSpec = $derived(item.detail?.notes);
  const noteAction = (slot: { run: string } | undefined) => !!slot && canAct && !!definitions[slot.run];
  const showsNotes = $derived(!!notesSpec && !!detailRow && (noteAction(notesSpec.add) || rowNotes(detailRow[notesSpec.list_column]).length > 0));
  let ItemNotes = $state<typeof import('$lib/components/items/ItemNotes.svelte').default | null>(null);
  $effect(() => {
    if (showsNotes && !ItemNotes) void import('$lib/components/items/ItemNotes.svelte').then((module) => { ItemNotes = module.default; });
  });
  /** `once`: the field keeps the text, so a Retry beside it could only repeat what the reader already changed. */
  const noteRun = (view: ItemView, name: string, inputs: Record<string, unknown>) => runner!.act(name, view.key, inputs, { label: view.title, once: true });
  const noteWhen = (at: string) => {
    const time = Date.parse(at);
    return Number.isFinite(time) ? new Intl.DateTimeFormat(language === 'cs' ? 'cs-CZ' : 'en-GB', { timeZone: zone, day: 'numeric', month: 'numeric', hour: 'numeric', minute: '2-digit', hourCycle: 'h23' }).format(time) : '';
  };

  // Starting agent work on a row.
  let StartWorkSheet = $state<typeof import('$lib/components/work/StartWorkSheet.svelte').default | null>(null);
  let starting = $state<{ key: string; anchor: HTMLElement; id: number; verb: string | null } | null>(null);
  const startingItem = $derived(starting ? views.find((view) => view.key === starting!.key) ?? null : null);
  // Rows of this list only: another list may show the same row key.
  let scope = $state<HTMLElement | null>(null);
  function rowAnchor(key: string): HTMLElement | null {
    return scope?.querySelector<HTMLElement>(`[data-item-key="${CSS.escape(key)}"]`) ?? null;
  }
  function openStart(view: ItemView, anchor: HTMLElement, verb: string | null = null) {
    if (!startsWork || !view.verbs.length) return;
    // A run is going on this row: the buttons are disabled, and so are the keyboard and the detail's start.
    if (Object.values(view.verbStates ?? {}).some((state) => state.phase === 'busy')) return;
    menu = null;
    starting = { key: view.key, anchor, id: (starting?.id ?? 0) + 1, verb };
    if (!StartWorkSheet) void import('$lib/components/work/StartWorkSheet.svelte').then((module) => { StartWorkSheet = module.default; });
  }
  /** Starts more work from the detail; undefined while a run is going, as `openStart` refuses it. */
  const detailStart = $derived.by(() => {
    const view = detailItem;
    if (!startsWork || !view?.verbs.length || Object.values(view.verbStates ?? {}).some((state) => state.phase === 'busy')) return undefined;
    return (anchor: HTMLElement) => openStart(view, anchor);
  });
  /** The starts a row's menu offers: a board card's buttons, which only show on hover, and at its end the person's own request. */
  function menuStarts(view: ItemView, anchor: HTMLElement, request: boolean) {
    if (!startsWork || Object.values(view.verbStates ?? {}).some((state) => state.phase === 'busy')) return [];
    const verbs = view.verbs.filter((verb) => !!verb.request === request);
    return (request ? verbs : board ? verbs.slice(0, item.work?.inline ?? 0) : []).map((verb) => (
      { id: `verb:${verb.id}`, label: verb.label, Icon: request ? MessageSquarePlus : Play, run: () => openStart(view, anchor, verb.id) }));
  }
  const startingRow = $derived(startingItem ? rowOf(startingItem.key) : undefined);

  // Quick capture.
  let capture = $state<{ focus: () => void }>();
  let capturing = $state(false);
  let openAfter = $state<{ title: string; known: Set<string> } | null>(null);
  const captureDefinition = $derived(item.capture ? definitions[item.capture.run] : undefined);
  const captureKind = $derived.by(() => {
    const input = item.capture?.kind_input && captureDefinition?.inputs?.[item.capture.kind_input];
    const value = input && 'default' in input && typeof input.default === 'string' ? input.default : '';
    return value ? item.kinds?.[value]?.label ?? value : '';
  });
  async function submitCapture(entry: { title: string; at: number | null; open: boolean }): Promise<boolean> {
    const spec = item.capture;
    if (!spec || !captureDefinition) return false;
    const inputs: Record<string, unknown> = { [spec.text_input]: entry.title };
    if (spec.when_input && entry.at !== null) inputs[spec.when_input] = new Date(entry.at).toISOString();
    capturing = true;
    const pending = itemRuntime.begin(spec.run, { __capture: crypto.randomUUID() }, {});
    try {
      await itemRuntime.run(spec.run, inputs, params, crypto.randomUUID(), pending, { item_label: entry.title });
      if (entry.open) openAfter = { title: entry.title, known: new Set(rows.map((row) => String(row[rowKey]))) };
      return true;
    } catch (error) {
      itemRuntime.discard(pending);
      addUndoBar(`${entry.title}. ${(error as Error).message}`, { title: `${copy.failed}:`, variant: 'error' });
      return false;
    } finally {
      capturing = false;
    }
  }
  $effect(() => {
    // Shift+Enter opens the new item once its row arrives.
    if (!openAfter) return;
    const added = views.find((view) => !openAfter!.known.has(view.key) && view.title === openAfter!.title);
    if (added) { detailKey = added.key; openAfter = null; }
  });
</script>

{#if !card && !givesCard}
<ToastViewport local />
{#if item.capture && captureDefinition && canAct}
  <ItemCapture bind:this={capture} {copy} {language} {zone} morning={clocks.morning} evening={clocks.evening}
    placeholder={item.capture.placeholder} kind={captureKind} destination={captureDefinition.label} busy={capturing} onsubmit={submitCapture} />
{/if}
{#if views.length === 0 && !board?.targets.length && !openRun}
  <!-- A list declared with quick capture invites with the capture box, so it shows no generic empty state. -->
  {#if !item.capture || block.empty}
    <RichEmptyState empty={block.empty} fallback={copy.empty} />
  {/if}
{:else if views.length || board?.targets.length}
  <div class="item-list-scope" bind:this={scope}
    onfocusin={(event) => { const key = (event.target as HTMLElement).closest<HTMLElement>('[data-item-key]')?.dataset.itemKey; if (key) lastRow = key; }}>
  <ItemList items={listed} {copy} {label} {keys} shortcuts={viewer?.shortcuts?.() ?? []} bind:selected selectable={bulkSlots.length > 0} bulk={bulkSlots} {onbulk}
    onmove={canMove ? onmove : undefined} grouped={!!item.group} reading={!!item.reading} {board} {groupFacts} {groupPage} {groupChoices} ongroupmenu={(name, entries, anchor) => { menu = null; groupMenu = { name, entries, anchor }; }} groupsCollapsed={!!item.group?.collapsed} reveal={filtered} matchesOnly={filtered || ($narrowed && views.length > 0)} storageKey={groupStorage}
    onaction={onaction}
    onopen={openDetail}
    onreply={workOrigin && item.work ? reply : undefined}
    onmenu={(view, anchor) => { menu = { key: view.key, anchor, mode: 'menu' }; }}
    oncapture={item.capture && canAct ? () => capture?.focus() : undefined}
    onundo={() => void runner?.undoLast()}
    targets={targetsOf} ontarget={moveToDestination} ondragstart={() => { menu = null; }} onmoveto={openMoveTo} dropId={receives ? `list:${listId}` : null}
    onwork={startsWork ? openStart : undefined} inlineVerbs={item.work?.inline ?? 0} opens={!!item.run} doneLabel={labels.done}>
    {#snippet below(view)}
      {#if WorkRowCard && workOrigin}<div class="item-work-live">
        <WorkRowCard origin={workOrigin} rowKey={view.key} externalKey={view.externalKey} {externalKeys} {verbLabels} {language}
          anchor={() => rowAnchor(view.key)} />
      </div>{:else if WorkAnchor}<div class="item-work-live">
        <WorkAnchor origin={workOrigin} compact
          match={(work) => rowAnchorKey(work.origin?.anchor) === view.key} label={`${copy.work}: ${view.title}`} />
      </div>{/if}
    {/snippet}
  </ItemList>
  </div>
  {#if listed.length < views.length}
    <div class="item-more">
      <Button variant="ghost" size="sm" onclick={showAll}>{copy.showAll(views.length)}</Button>
    </div>
  {/if}
  {#if selected.length && bulkSlots.length}
    <BulkBar count={selected.length} slots={bulkSlots} {copy} {labels}
      onrun={(slot, anchor) => onbulk(slot, anchor)} onclear={() => { selected = []; }} />
  {/if}
{/if}
{/if}

{#if menuItem && menu}
  {@const current = menu}
  <ItemMenu open mode={current.mode} title={menuItem.title} {copy} anchor={current.anchor} {labels} {zone}
    slots={menuItem.slots.filter((slot) => slot !== 'decide' || !menuItem.options.length)}
    snooze={snoozeChoices} plan={planChoices} pickDefault={snoozeChoices.find((choice) => choice.preset === 'morning')?.at ?? now + 3_600_000}
    detail={!detailKey} moves={current.mode === 'move' ? movesOf(menuItem) : []}
    extra={menuStarts(menuItem, current.anchor, false)} last={menuStarts(menuItem, current.anchor, true)}
    onmove={(id) => { const view = menuItem; menu = null; moveToDestination(view, id); }}
    onmoveto={movesOf(menuItem).length ? () => { menu = { ...current, mode: 'move' }; } : undefined}
    onclose={() => { menu = null; }}
    ondetail={() => { const view = menuItem; menu = null; openDetail(view); }}
    ontop={canMove && menuItem.movable ? () => { const view = menuItem; menu = null; moveToTop(view); } : undefined}
    onpick={(slot) => { const view = menuItem, anchor = current.anchor; menu = null; onaction(view, slot, anchor); }}
    onsnooze={(at) => { const view = menuItem; menu = null; if (item.snooze) run(view, 'snooze', { [item.snooze.until_input]: new Date(at).toISOString() }); }}
    onplan={(preset) => { const view = menuItem; menu = null; planFor(view, preset); }}
    priority={menuItem.priority}
    onpriority={(value) => { const view = menuItem; menu = null; if (item.priority) run(view, 'priority', { [item.priority.priority_input]: value }); }}
    ondecide={(text) => { const view = menuItem; menu = null; if (item.decide?.choice_input) run(view, 'decide', { [item.decide.choice_input]: text }); }} />
{:else if menu && menu.key === null}
  {@const current = menu}
  <ItemMenu open mode={current.mode} title={copy.selected(selected.length)} {copy} anchor={current.anchor} {labels} {zone}
    snooze={snoozeChoices.filter((choice) => choice.preset !== 'pick')} plan={planChoices}
    onclose={() => { menu = null; }} onpick={() => {}} ondecide={() => {}}
    onsnooze={(at) => { menu = null; if (item.snooze) runBulk('snooze', { [item.snooze.until_input]: new Date(at).toISOString() }); }}
     onplan={(preset) => { menu = null; runBulk('plan', planInputs(preset)); }}
     onpriority={(value) => { menu = null; if (item.priority) runBulk('priority', { [item.priority.priority_input]: value }); }} />
{/if}

{#if groupMenu}
  {@const current = groupMenu}
  <ItemMenu open mode="menu" title={current.name} {copy} anchor={current.anchor} onpick={() => {}} onsnooze={() => {}} ondecide={() => {}}
    onclose={() => { groupMenu = null; }}
    extra={current.entries.map((entry) => ({ ...entry, Icon: entry.id === 'select' ? ListChecks : Send, run: () => { groupMenu = null; entry.run(); } }))} />
{/if}

{#if item.run && openRun}
  {@const { view, ...opened } = openRun}
  {@const current = views.find((entry) => entry.key === view.key)}
  {@const seen = item.done}
  <Self block={openItem?.block ?? { type: 'data_table', row_key: rowKey, item: { title_column: item.title_column } }} rows={openItem?.rows ?? []} columns={openItem?.columns ?? []} {label}
    card={{ view: { ...view, kind: null, due: null, slots: [], options: [], verbs: [], movable: false }, verbLabels: Object.fromEntries(Object.entries(item.kinds ?? {}).map(([id, kind]) => [id, kind.label])), onclose: closeDetail,
      run: { ...opened,
        seen: seen && current?.slots.includes('done') ? { label: labels.done ?? copy.done, run: () => void gesture(current, seen, 'seen') } : null } }} />
{:else}
<ItemDetailSheet open={!!card || !!detailItem} item={detailItem ?? card?.view ?? null} {copy} {fields} {note} {history} {labels} {keys}
  full={!!item.detail?.page}
  sections={sectionBlocks.length ? detailSections : undefined} notes={showsNotes ? detailNotes : undefined}
  onpage={item.detail?.page && item.detail.param && viewer?.openPage ? () => {
    const view = detailItem, page = item.detail!.page!, param = item.detail!.param!;
    if (!view) return;
    detailKey = null;
    returnTo = { list: listId, key: view.key };
    viewer.openPage!(page, { [param]: view.key });
  } : undefined}
  onclose={closeDetail}
  onpick={(slot, anchor) => { if (detailItem) onaction(detailItem, slot, anchor); }}
  onsavenote={saveNote}
  onmoveto={detailItem && movesOf(detailItem).length ? (anchor) => { if (detailItem) openMoveTo(detailItem, anchor); } : undefined}
  onstart={workGoesOn ? detailStart : undefined}
  runs={card || (workOrigin && item.work && detailItem?.externalKey) ? detailRuns : undefined} />
{/if}

{#snippet detailNotes()}
  {#if ItemNotes && notesSpec && detailItem && detailRow}
    {@const view = detailItem}
    {@const row = detailRow}
    {@const { add, edit, delete: remove } = notesSpec}
    {#key view.key}
      <ItemNotes draftKey={`${listId}:${view.key}`} notes={rowNotes(row[notesSpec.list_column])} hint={notesSpec.hint} {copy} when={noteWhen}
        onadd={noteAction(add) ? (text) => noteRun(view, add.run, { ...values(add, row), [add.text_input]: text }) : undefined}
        onedit={edit && noteAction(edit) ? (id, text) => noteRun(view, edit.run, { [edit.id_input]: id, [edit.text_input]: text }) : undefined}
        ondelete={remove && noteAction(remove) ? (id) => noteRun(view, remove.run, { [remove.id_input]: id }) : undefined} />
    {/key}
  {/if}
{/snippet}

{#snippet detailRuns()}
  {#if WorkRuns && workOrigin}
    <WorkRuns origin={workOrigin} rowKey={detailItem?.key ?? null} externalKey={detailItem?.externalKey ?? detailItem?.key ?? null}
      verbLabels={card?.verbLabels ?? verbLabels} {language} {copy} {zone} run={card?.run ?? null}
      onstart={detailStart} bind:goesOn={workGoesOn} />
  {:else if card}<p class="run-text">{card.run.text}</p>{/if}
{/snippet}

{#snippet detailSections()}
  {#if RichBlockView}
    {#each sectionBlocks as section, index (index)}
      <section class="item-detail-block" data-testid="item-detail-section"><RichBlockView block={section} /></section>
    {/each}
  {/if}
{/snippet}

{#if StartWorkSheet && starting && startingItem && startingRow && item.work && workOrigin && blockId && documentId}
  {@const key = starting.key}
  {#key starting.id}
    <StartWorkSheet anchor={starting.anchor} rowAnchor={() => rowAnchor(key)} {documentId} origin={workOrigin} {blockId} rowKey={key} {params}
      row={startingRow} titleColumn={item.title_column} {columnLabel} verbs={startingItem.verbs} initialVerb={starting.verb}
      work={item.work} {copy} onclose={() => { starting = null; }} />
  {/key}
{/if}

<style>
  .item-list-scope { display: contents; }
  .run-text { margin: 0; font-size: .875rem; line-height: 1.5; white-space: pre-wrap; overflow-wrap: anywhere; }
  .item-more { display: flex; margin-top: .375rem; }
  .item-work-live:not(:has(:global(.work-cards))) { display: none; }
  .item-work-live { padding: 0 .75rem .375rem 2.75rem; }
  /* A board card is narrow: its work takes the card's width. */
  :global(.is-board) .item-work-live { padding: 0 .375rem .375rem; }
</style>

{#if form}
  {#key form.id}
    {#await import('../ActionControl.svelte') then control}
      <!-- The open form, kept as it was when it opened: closing sets `form` to null before this block leaves. -->
      {@const current = untrack(() => form!)}
      <control.default name={current.run} rowValues={current.values} fixedInputs={current.fixed} rowLabel={current.label} launcher autoOpen
        onclose={(runId: string) => { form = null; runner?.adopt(current.run, runId, current.key, current.label); }} />
    {/await}
  {/key}
{/if}
