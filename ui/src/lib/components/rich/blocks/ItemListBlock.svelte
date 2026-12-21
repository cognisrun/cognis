<script lang="ts">
  /**
   * `data_table` with `layout: "items"`: the rows as items the reader acts on in place. The
   * declaration maps each gesture to a document action; this block prefills inputs from the
   * row, runs direct slots optimistically with undo, opens the action's form for slots that ask
   * first (edit, ask, anything with inputs the row does not fill), and offers snooze presets,
   * the detail sheet and quick capture.
   */
  import { get } from 'svelte/store';
  import { onMount, tick } from 'svelte';
  import ItemList from '$lib/components/items/ItemList.svelte';
  import ItemMenu, { type SnoozeChoice } from '$lib/components/items/ItemMenu.svelte';
  import ItemDetailSheet, { type HistoryEntry } from '$lib/components/items/ItemDetailSheet.svelte';
  import ItemCapture from '$lib/components/items/ItemCapture.svelte';
  import ToastViewport from '$lib/components/ToastViewport.svelte';
  import { rowAnchorKey } from '$lib/components/work/work-item-view';
  import RichEmptyState from '../RichEmptyState.svelte';
  import Button from '../../ui/Button.svelte';
  import type { ColumnDef } from '../block-helpers';
  import { getActionsContext, rowActionValues, type ActionDefinition, type TableRowAction } from '../actions';
  import { getLiveContext } from '../live-data';
  import { getRichViewerContext } from '../viewer-context';
  import { resolveNumberFormat } from '$lib/rich-value-format';
  import { timeZone } from '$lib/rich-chart-time';
  import { addUndoBar } from '$lib/stores/toasts';
  import { clockMinutes, shortWhen } from '$lib/items/clock';
  import { itemCopy, type ItemLanguage } from '$lib/items/copy';
  import { applyOverlays, createItemRunner, type ItemRuntime } from '$lib/items/item-actions';
  import { resolveSnooze, type SnoozePreset } from '$lib/items/snooze';
  import { itemView, listCell } from '$lib/items/view';
  import type { ClockRef, ItemDeclaration, ItemSlot, ItemSlotName, ItemView } from '$lib/items/types';
  import type { RichBlock } from '$lib/rich-deliverable';

  let { block, rows, columns, label }: { block: RichBlock; rows: Record<string, unknown>[]; columns: ColumnDef[]; label: string } = $props();

  const actions = getActionsContext();
  const actionState = actions?.state;
  const live = getLiveContext();
  const liveState = live?.state;
  const viewer = getRichViewerContext();

  const item = $derived(block.item as ItemDeclaration);
  const rowKey = $derived(String(block.row_key));
  const zone = $derived(timeZone(viewer?.timezone()));
  const language: ItemLanguage = $derived(viewer?.language()
    ?? (resolveNumberFormat(viewer?.numberFormat(), block.number_format).locale?.toLowerCase().startsWith('cs') ? 'cs' : 'en'));
  const copy = $derived(itemCopy(language));
  const definitions = $derived(($actionState?.definitions && Object.keys($actionState.definitions).length ? $actionState.definitions : viewer?.actions()) ?? {});
  const params = $derived($liveState?.params ?? {});
  const canAct = $derived(!!$actionState?.canAct);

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
  // Live work under rows: only the owner's view has an origin, and only it loads the cards.
  let WorkAnchor = $state<typeof import('$lib/components/work/WorkAnchor.svelte').default | null>(null);
  $effect(() => {
    if ($actionState?.workOrigin && !WorkAnchor) void import('$lib/components/work/WorkAnchor.svelte').then((module) => { WorkAnchor = module.default; });
  });

  const shownRows = $derived(applyOverlays(rows, rowKey, overlays ? $overlays ?? {} : {}));
  const views = $derived(shownRows.map((row) => {
    const view = itemView(row, rowKey, item, { now, zone, language, copy });
    // Gestures need a reader who may act and an action that exists.
    return { ...view, slots: canAct ? view.slots.filter((slot) => definitions[item[slot]!.run]) : [] };
  }));
  const rowOf = (key: string) => shownRows.find((row) => String(row[rowKey]) === key);
  // A declared limit shows the first rows; the reader expands the rest in place.
  let expanded = $state(false);
  const listed = $derived(item.limit && !expanded ? views.slice(0, item.limit) : views);
  async function showAll(event: MouseEvent) {
    // The button leaves with the expansion; focus moves to the first row it revealed.
    const first = views[listed.length]?.key;
    let list = (event.currentTarget as HTMLElement).closest('.item-more')?.previousElementSibling;
    while (list && list.getAttribute('role') !== 'listbox') list = list.previousElementSibling;
    expanded = true;
    await tick();
    if (first) list?.querySelector<HTMLElement>(`[data-item-key="${CSS.escape(first)}"]`)?.focus();
  }
  const labels = $derived(Object.fromEntries((['done', 'snooze', 'edit', 'decide', 'delegate', 'ask', 'open', 'drop'] as ItemSlotName[])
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
  function asksFirst(name: ItemSlotName, definition: ActionDefinition, filled: Record<string, unknown>): boolean {
    if (name === 'edit' || name === 'ask' || definition.chat || definition.confirm) return true;
    return Object.entries(definition.inputs ?? {}).some(([key, input]) => {
      // A required text input counts as filled only with text, whatever its (empty) default.
      if ('required' in input && input.required) return !String(filled[key] ?? '').trim();
      return !(key in filled) && (input.type === 'file' || !('default' in input));
    });
  }

  let menu = $state<{ key: string; anchor: HTMLElement; mode: 'menu' | 'snooze' | 'decide' } | null>(null);
  let detailKey = $state<string | null>(null);
  let form = $state<{ id: number; run: string; values: Record<string, unknown>; fixed: Record<string, unknown>; key: string; label: string } | null>(null);
  let formCounter = 0;
  const menuItem = $derived(menu ? views.find((view) => view.key === menu!.key) ?? null : null);
  const detailItem = $derived(detailKey ? views.find((view) => view.key === detailKey) ?? null : null);

  function run(view: ItemView, name: ItemSlotName, extra: Record<string, unknown> = {}) {
    const slot = item[name];
    const row = rowOf(view.key);
    const definition = slot && definitions[slot.run];
    if (!slot || !row || !definition) return;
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
      return;
    }
    if (name === 'done' || name === 'drop' || name === 'snooze') detailKey = null;
    void runner?.act(slot.run, view.key, filled, { label: view.title, row, index: rows.findIndex((entry) => String(entry[rowKey]) === view.key) });
  }
  function onaction(view: ItemView, name: ItemSlotName, anchor: HTMLElement, choice?: string) {
    if (name === 'snooze') { menu = { key: view.key, anchor, mode: 'snooze' }; return; }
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

<ToastViewport local />
{#if item.capture && captureDefinition && canAct}
  <ItemCapture bind:this={capture} {copy} {language} {zone} morning={clocks.morning} evening={clocks.evening}
    placeholder={item.capture.placeholder} kind={captureKind} destination={captureDefinition.label} busy={capturing} onsubmit={submitCapture} />
{/if}
{#if views.length === 0}
  <!-- A list declared with quick capture invites with the capture box, so it shows no generic empty state. -->
  {#if !item.capture || block.empty}
    <RichEmptyState empty={block.empty} fallback={copy.empty} />
  {/if}
{:else}
  <ItemList items={listed} {copy} {label}
    onaction={onaction}
    onopen={(view) => { detailKey = view.key; }}
    onmenu={(view, anchor) => { menu = { key: view.key, anchor, mode: 'menu' }; }}
    oncapture={item.capture && canAct ? () => capture?.focus() : undefined}
    onundo={() => void runner?.undoLast()}>
    {#snippet below(view)}
      {#if WorkAnchor}<div class="item-work-live">
        <WorkAnchor origin={$actionState?.workOrigin ?? null} compact
          match={(work) => rowAnchorKey(work.origin?.anchor) === view.key} label={`${copy.work}: ${view.title}`} />
      </div>{/if}
    {/snippet}
  </ItemList>
  {#if listed.length < views.length}
    <div class="item-more">
      <Button variant="ghost" size="sm" onclick={showAll}>{copy.showAll(views.length)}</Button>
    </div>
  {/if}
{/if}

{#if menuItem && menu}
  {@const current = menu}
  <ItemMenu open mode={current.mode} title={menuItem.title} {copy} anchor={current.anchor} {labels} {zone}
    slots={menuItem.slots.filter((slot) => slot !== 'decide' || !menuItem.options.length)}
    snooze={snoozeChoices} pickDefault={snoozeChoices.find((choice) => choice.preset === 'morning')?.at ?? now + 3_600_000}
    detail={!detailKey}
    onclose={() => { menu = null; }}
    ondetail={() => { detailKey = menuItem.key; menu = null; }}
    onpick={(slot) => { const view = menuItem, anchor = current.anchor; menu = null; onaction(view, slot, anchor); }}
    onsnooze={(at) => { const view = menuItem; menu = null; if (item.snooze) run(view, 'snooze', { [item.snooze.until_input]: new Date(at).toISOString() }); }}
    ondecide={(text) => { const view = menuItem; menu = null; if (item.decide?.choice_input) run(view, 'decide', { [item.decide.choice_input]: text }); }} />
{/if}

<ItemDetailSheet open={!!detailItem} item={detailItem} {copy} {fields} {note} {history} {labels}
  onclose={() => { detailKey = null; }}
  onpick={(slot, anchor) => { if (detailItem) onaction(detailItem, slot, anchor); }}
  onsavenote={saveNote} />

<style>
  .item-more { display: flex; margin-top: .375rem; }
  .item-work-live:not(:has(:global(.work-cards))) { display: none; }
  .item-work-live { padding: 0 .75rem .375rem 2.75rem; }
</style>

{#if form}
  {#key form.id}
    {#await import('../ActionControl.svelte') then control}
      {@const current = form}
      <control.default name={current.run} rowValues={current.values} fixedInputs={current.fixed} rowLabel={current.label} launcher autoOpen
        onclose={(runId: string) => { form = null; runner?.adopt(current.run, runId, current.key, current.label); }} />
    {/await}
  {/key}
{/if}
