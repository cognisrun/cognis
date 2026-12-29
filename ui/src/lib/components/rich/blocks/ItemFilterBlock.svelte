<script lang="ts">
  /**
   * `item_filter`: one row over the page's item lists that never wraps: search, quick filters that scroll
   * sideways, and the Filter button with every facet in one panel (a popover, on a phone a sheet).
   *
   * Quick filters are one tap on and off: the reader's saved filters first, then the values of `quick_column`
   * with the most rows. What else is active shows as a chip with a remove button, so the row says everything
   * that narrows the page and nothing that does not. A facet is offered only while the page has more than one
   * value for it (or one is chosen). Choices are remembered per block on this device; the search text is not.
   * The page's param filters next to the block are in the same panel (ItemFilterBar). `/` focuses the search.
   */
  import { onDestroy, onMount, tick } from 'svelte';
  import { writable } from 'svelte/store';
  import Search from 'lucide-svelte/icons/search';
  import SlidersHorizontal from 'lucide-svelte/icons/sliders-horizontal';
  import Bookmark from 'lucide-svelte/icons/bookmark';
  import Ellipsis from 'lucide-svelte/icons/ellipsis';
  import Pencil from 'lucide-svelte/icons/pencil';
  import Trash2 from 'lucide-svelte/icons/trash-2';
  import X from 'lucide-svelte/icons/x';
  import AnchoredPanel from '../../ui/AnchoredPanel.svelte';
  import Button from '../../ui/Button.svelte';
  import ChoiceMenu from '../../ui/ChoiceMenu.svelte';
  import HScrollFrame from '../../ui/HScrollFrame.svelte';
  import Input from '../../ui/Input.svelte';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { itemCopy } from '$lib/items/copy';
  import { applyOverlays, createItemRunner } from '$lib/items/item-actions';
  import { barLauncher, facetOptions, filterText, inFront, leadingFilters, pageFilterScope, rowTest, savedFilters, type FilterState, type ItemFacet, type SavedFilter } from '$lib/items/page-filter';
  import type { ItemSlot } from '$lib/items/types';
  import { resolveNumberFormat } from '$lib/rich-value-format';
  import { isRichPhoneViewport } from '$lib/stores/viewport';
  import { addUndoBar } from '$lib/stores/toasts';
  import { getActionsContext } from '../actions';
  import { getLiveContext, type LiveState } from '../live-data';
  import { getRichViewerContext } from '../viewer-context';
  import type { RichBlock } from '$lib/rich-deliverable';

  const QUICK = 5;
  let { block }: { block: RichBlock } = $props();
  const viewer = getRichViewerContext();
  const live = getLiveContext();
  const liveState = live?.state ?? writable<LiveState | null>(null);
  const actions = getActionsContext();
  const actionState = actions?.state ?? writable(null);
  const scope = pageFilterScope();
  const givenFilters = leadingFilters();
  const givenLauncher = barLauncher();
  const { lists, active, narrowed } = scope;
  const leading = $derived(givenFilters?.());
  const launcher = $derived(givenLauncher?.());
  const cs = $derived((viewer?.language() ?? resolveNumberFormat(viewer?.numberFormat()).locale ?? 'en').toLowerCase().startsWith('cs'));
  const copy = $derived(cs
    ? { search: 'Hledat', done: 'Hotovo', clear: 'Zrušit', clearAll: 'Zrušit filtry', of: (n: number, all: number) => `${n} z ${all}`, none: 'Nic neodpovídá.', bar: 'Filtry', button: 'Filtr', count: (n: number) => `Aktivní filtry: ${n}`,
      remove: (label: string) => `Zrušit filtr ${label}`, save: 'Uložit jako rychlý filtr', name: 'Název filtru', ok: 'Uložit', cancel: 'Zrušit', rename: 'Přejmenovat', drop: 'Smazat', more: (name: string) => `Další k filtru ${name}`, copyNote: 'Filtry a hledání fungují jen v živém dokumentu.' }
    : { search: 'Search', done: 'Done', clear: 'Clear', clearAll: 'Clear filters', of: (n: number, all: number) => `${n} of ${all}`, none: 'Nothing matches.', bar: 'Filters', button: 'Filter', count: (n: number) => `${n} active filters`,
      remove: (label: string) => `Remove filter ${label}`, save: 'Save as quick filter', name: 'Filter name', ok: 'Save', cancel: 'Cancel', rename: 'Rename', drop: 'Remove', more: (name: string) => `More for ${name}`, copyNote: 'Filters and search work only in the live document.' });
  const locale = $derived(cs ? 'cs' as const : 'en' as const);
  const facets = $derived((block.facets ?? []) as ItemFacet[]);
  const searched = $derived((block.search_columns ?? []) as string[]);
  const placeholder = $derived(String(block.placeholder ?? copy.search));
  const only = $derived(Array.isArray(block.lists) ? block.lists as string[] : null);
  const covered = $derived([...$lists.values()].filter((list) => !only || only.includes(list.id)));

  const storageKey = $derived(`cognis-item-filter:${viewer?.documentId?.() ?? ''}:${scope.page}:${typeof block.id === 'string' ? block.id : ''}`);
  let choices = $state<Record<string, string[]>>({});
  let query = $state('');
  let root = $state<HTMLElement>();
  /** A phone's row has room for the search or for the rest: the search takes it while it is used. */
  let searching = $state(false);
  onMount(() => {
    try {
      const saved: unknown = JSON.parse(localStorage.getItem(storageKey) ?? '{}');
      if (saved && typeof saved === 'object') {
        choices = Object.fromEntries(Object.entries(saved).filter(([column, values]) =>
          facets.some((facet) => facet.column === column) && Array.isArray(values) && values.every((value) => typeof value === 'string')));
      }
    } catch { /* Optional persistence. */ }
  });
  function choose(next: Record<string, string[]>) {
    choices = next;
    try { localStorage.setItem(storageKey, JSON.stringify(next)); } catch { /* Optional persistence. */ }
  }

  const labelOf = (facet: ItemFacet, value: string) => facet.values?.find((entry) => entry.value === value)?.label ?? value;
  const shown = $derived(facets.flatMap((facet) => {
    const options = facetOptions(facet, covered);
    const selected = choices[facet.column] ?? [];
    // A remembered value the page no longer has stays listed, so it can be cleared.
    const gone = selected.filter((value) => !options.some((option) => option.value === value))
      .map((value) => ({ value, label: labelOf(facet, value), count: 0 }));
    return options.length > 1 || selected.length ? [{ facet, selected, options: [...options, ...gone] }] : [];
  }));
  // Counted over every row of the page, so a chip keeps its number and its place while filters change.
  const quickFacet = $derived(facets.find((facet) => facet.column === block.quick_column));
  const quick = $derived.by(() => {
    if (!quickFacet) return [];
    const options = facetOptions(quickFacet, covered);
    return options.length > 1 ? options.sort((a, b) => b.count - a.count || a.label.localeCompare(b.label)).slice(0, QUICK) : [];
  });
  const toggled = (column: string, value: string) => {
    const values = choices[column] ?? [];
    return { ...choices, [column]: values.includes(value) ? values.filter((entry) => entry !== value) : [...values, value] };
  };

  // The page's param filters away from where they start.
  const defaultOf = (name: string) => $liveState?.defaults?.[name] ?? $liveState?.definitions[name]?.default;
  const away = (name: string, value: unknown) => {
    if (value === undefined || value === null || value === '' || value === false || (Array.isArray(value) && !value.length)) return false;
    return JSON.stringify(value) !== JSON.stringify(defaultOf(name));
  };
  const params = $derived((leading?.params ?? []).flatMap(({ name, label }) => {
    const value = $liveState?.params[name];
    if (!away(name, value)) return [];
    const options = $liveState?.options[name] ?? [];
    const said = (entry: unknown) => $liveState?.result?.option_labels?.[name]?.[options.indexOf(entry)] ?? String(entry);
    return [{ name, value, label: value === true ? label : (Array.isArray(value) ? value : [value]).map(said).join(', ') }];
  }));
  // What the lists were given last, not what was asked for: a board keeps its columns until the rows arrive.
  const given = $derived((leading?.params ?? []).some(({ name }) => away(name, $liveState?.result?.params[name] ?? $liveState?.params[name])));
  function setParams(values: Record<string, unknown>) {
    const next = Object.fromEntries((leading?.params ?? []).map(({ name }) => [name, name in values ? values[name] : defaultOf(name)])
      .filter(([name, value]) => JSON.stringify(value) !== JSON.stringify($liveState?.params[name as string])));
    if (!Object.keys(next).length) return;
    if (live?.changeMany) live.changeMany(next);
    else for (const [name, value] of Object.entries(next)) live?.change(name, value);
  }

  const test = $derived(viewer?.exportMode ? null : rowTest(choices, query, searched));
  $effect(() => { active.set(test ? { lists: only, passes: test } : null); });
  $effect(() => { narrowed.set(given); });
  onDestroy(() => { active.set(null); narrowed.set(false); });
  const total = $derived(covered.reduce((sum, list) => sum + list.rows.length, 0));
  const matching = $derived(test ? covered.reduce((sum, list) => sum + list.rows.filter(test).length, 0) : total);
  const chosen = $derived(params.length + Object.values(choices).filter((values) => values.length).length);
  const anything = $derived(chosen > 0 || !!query.trim());
  function clear() { choose({}); query = ''; setParams({}); }

  // Saved filters: rows of the document's data, changed by the document's own actions.
  const current = $derived<FilterState>({ facets: choices, search: query, params: Object.fromEntries(params.map(({ name, value }) => [name, value])) });
  const canSave = $derived(!!block.save && !!$actionState?.canAct);
  const runner = actions && live ? createItemRunner({
    runtime: {
      begin: (...args) => actions.runtime!.begin(...args),
      discard: (id) => actions.runtime?.discard(id),
      run: (...args) => actions.runtime!.run(...args),
    },
    state: actions.state, copy: () => itemCopy(locale), params: () => $liveState?.params ?? {},
    definitions: () => ($actionState?.definitions && Object.keys($actionState.definitions).length ? $actionState.definitions : viewer?.actions()) ?? {},
    bar: (message, options) => addUndoBar(message, options),
  }) : null;
  const overlays = runner?.overlays ?? writable({});
  /** Filters just saved, until the document's own rows have them. */
  let adding = $state<{ id: string; name: string; filter: string }[]>([]);
  const saved = $derived.by(() => {
    const rows = Array.isArray(block.saved) ? block.saved as Record<string, unknown>[] : [];
    return savedFilters(applyOverlays([...rows, ...adding.filter((row) => !rows.some((entry) => entry.id === row.id))], 'id', $overlays));
  });
  const isOn = (filter: SavedFilter) => anything && filterText(filter.state) === filterText(current);
  const on = $derived(saved.find(isOn));
  function apply(filter: SavedFilter) {
    if (isOn(filter)) { clear(); return; }
    choose(filter.state.facets);
    query = filter.state.search;
    setParams(filter.state.params);
  }
  let naming = $state<{ id: string | null; name: string } | null>(null);
  let menu = $state<{ filter: SavedFilter; anchor: HTMLElement; rename: boolean } | null>(null);
  const slotInputs = (slot: ItemSlot, row: Record<string, unknown>) => Object.fromEntries(Object.entries(slot.inputs ?? {}).map(([name, column]) => [name, row[column]]));
  async function save(id: string | null, name: string, state: FilterState) {
    const slot = block.save as ItemSlot | undefined;
    const label = name.trim();
    if (!slot || !runner || !label) return;
    // A name is one chip: saving under a name again replaces it.
    const known = saved.find((filter) => filter.id === id) ?? saved.find((filter) => filter.name.toLowerCase() === label.toLowerCase());
    const row = { id: id ?? known?.id ?? crypto.randomUUID(), name: label, filter: filterText(state), page: scope.page };
    if (!known) adding = [...adding, row];
    await runner.act(slot.run, row.id, slotInputs(slot, row), { label, ...(known ? { values: { name: label, filter: row.filter } } : {}) });
    adding = adding.filter((entry) => entry.id !== row.id);
  }
  function remove(filter: SavedFilter) {
    const slot = block.remove as ItemSlot | undefined;
    if (!slot || !runner) return;
    void runner.act(slot.run, filter.id, slotInputs(slot, { id: filter.id, name: filter.name, page: scope.page }), { label: filter.name, hide: true });
  }

  // Active, and no quick filter shows it.
  const chips = $derived(on ? [] : [
    ...params.map(({ name, label }) => ({ id: `p:${name}`, label, clear: () => setParams(Object.fromEntries(params.filter((entry) => entry.name !== name).map((entry) => [entry.name, entry.value]))) })),
    ...facets.flatMap((facet) => (choices[facet.column] ?? [])
      .filter((value) => facet !== quickFacet || !quick.some((option) => option.value === value))
      .map((value) => ({ id: `f:${facet.column}:${value}`, label: labelOf(facet, value), clear: () => choose(toggled(facet.column, value)) }))),
    ...($isRichPhoneViewport && query.trim() ? [{ id: 'q', label: `“${query.trim()}”`, clear: () => { query = ''; } }] : []),
  ]);

  let open = $state(false);
  let filterButton = $state<HTMLButtonElement | null>(null);
  const rects = (element: HTMLElement | null | undefined) => (element ? [element.getBoundingClientRect()] : []);

  const input = () => root?.querySelector<HTMLInputElement>('input[data-item-filter-search]') ?? null;
  async function startSearch() { searching = true; await tick(); input()?.focus(); }
  function searchLeft(event: FocusEvent) {
    if (event.currentTarget instanceof HTMLElement && event.currentTarget.contains(event.relatedTarget as Node | null)) return;
    searching = false;
  }
  const searches = () => [...document.querySelectorAll<HTMLElement>('[data-item-filter-search]')].filter(inFront);
  // With focus nowhere, `/` belongs to the one search in view; inside a document its keymap handles it. With
  // several documents in view (a chat) nothing says which one is meant, so it does nothing.
  function slash(event: KeyboardEvent) {
    if (event.key !== '/' || event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.target !== document.body || !searched.length || !inFront(root)) return;
    if (searches().some((element) => !root?.contains(element))) return;
    event.preventDefault();
    void startSearch();
  }
</script>

<svelte:window onkeydown={slash} />

{#snippet outcome()}
  {#if test}<span class="result" role="status">{matching ? copy.of(matching, total) : copy.none}</span>{/if}
  {#if anything}<Button variant="link" size="sm" class="clear" aria-label={copy.clearAll} onclick={clear}>{copy.clear}</Button>{/if}
{/snippet}

{#if viewer?.exportMode}
  <p class="note" data-rich-block-type="item_filter">{copy.copyNote}</p>
{:else}
  {@const overRow = $isRichPhoneViewport && searching}
  <div bind:this={root} class="item-filter" class:phone={$isRichPhoneViewport} data-rich-block-type="item_filter" role="group" aria-label={copy.bar}>
    {#if searched.length}
      {#if $isRichPhoneViewport && !searching}
        <Button variant="secondary" size="icon-mobile" class="search-open" data-item-filter-search aria-label={placeholder} onclick={startSearch}><Search size={18} aria-hidden="true" /></Button>
      {:else}
        <div class="search" onfocusout={searchLeft}>
          <Search size={15} aria-hidden="true" />
          <Input type="search" data-item-filter-search aria-label={placeholder} {placeholder}
            bind:value={query} onkeydown={(event: KeyboardEvent) => {
              if (event.key === 'Enter') { event.preventDefault(); input()?.blur(); return; }
              if (event.key !== 'Escape') return;
              event.preventDefault(); event.stopPropagation();
              if (query) query = ''; else input()?.blur();
            }} />
          {#if overRow}
            {#if test}<span class="result" role="status">{matching ? copy.of(matching, total) : copy.none}</span>{/if}
            <Button variant="ghost" class="search-done" onclick={() => { searching = false; }}>{copy.done}</Button>
          {/if}
        </div>
      {/if}
    {/if}
    {#if !overRow}
      <HScrollFrame class="quick">
        <div class="chips" use:hscroll>
          {#each saved as filter (filter.id)}
            <span class="chip-set">
              <Button variant="secondary" size="sm" class="chip" data-saved-filter={filter.id} aria-pressed={filter === on}
                onclick={() => apply(filter)} oncontextmenu={(event: MouseEvent) => { if (!canSave) return; event.preventDefault(); menu = { filter, anchor: event.currentTarget as HTMLElement, rename: false }; }}>
                <Bookmark size={13} aria-hidden="true" />{filter.name}</Button>
              {#if filter === on && canSave}
                <Button variant="ghost" size="icon" class="chip-more" aria-label={copy.more(filter.name)} aria-haspopup="dialog"
                  onclick={(event) => { menu = { filter, anchor: event.currentTarget as HTMLElement, rename: false }; }}><Ellipsis size={15} aria-hidden="true" /></Button>
              {/if}
            </span>
          {/each}
          {#each quick as option (option.value)}
            <Button variant="secondary" size="sm" class="chip" data-quick-filter={option.value} aria-pressed={(choices[quickFacet!.column] ?? []).includes(option.value)}
              onclick={() => choose(toggled(quickFacet!.column, option.value))}>{`${option.label} `}<span class="n">{option.count}</span></Button>
          {/each}
          {#each chips as chip (chip.id)}
            <Button variant="secondary" size="sm" class="chip on" data-active-filter aria-label={copy.remove(chip.label)} onclick={chip.clear}>{chip.label}<X size={13} aria-hidden="true" /></Button>
          {/each}
          {#if $isRichPhoneViewport}<span class="outcome">{@render outcome()}</span>{/if}
        </div>
      </HScrollFrame>
      {#if !$isRichPhoneViewport}<span class="outcome">{@render outcome()}</span>{/if}
      {#if leading || shown.length}
        <Button variant="secondary" size="sm" class="filter-button" bind:ref={filterButton} aria-expanded={open} aria-haspopup="dialog"
          aria-label={chosen ? `${copy.button}, ${copy.count(chosen)}` : copy.button} onclick={() => { open = !open; naming = null; }}>
          <SlidersHorizontal size={16} aria-hidden="true" />{#if !$isRichPhoneViewport}{copy.button}{/if}{#if chosen}<span class="chosen" aria-hidden="true">{chosen}</span>{/if}
        </Button>
      {/if}
      {#if launcher}<div class="launcher">{@render launcher()}</div>{/if}
    {/if}
  </div>

  <AnchoredPanel {open} label={copy.bar} width={340} trigger={() => filterButton} anchor={() => rects(filterButton)} onClose={() => { open = false; }} testId="item-filter-panel">
    <div class="panel">
      {#if leading}{@render leading.controls()}{/if}
      {#each shown as { facet, selected, options } (facet.column)}
        <div class="facet"><span class="facet-name">{facet.label}</span>
          <ChoiceMenu label={facet.label} {options} {selected} multiple inlineLabel={false} {locale}
            onchange={(values) => choose({ ...choices, [facet.column]: values })} /></div>
      {/each}
      {#if naming}
        <form class="name" onsubmit={(event) => { event.preventDefault(); const name = naming!.name; naming = null; open = false; void save(null, name, current); }}>
          <!-- svelte-ignore a11y_autofocus -->
          <Input aria-label={copy.name} placeholder={copy.name} maxlength={40} required bind:value={naming.name} autofocus />
          <Button type="submit" disabled={!naming.name.trim()}>{copy.ok}</Button>
        </form>
      {:else if anything}
        <div class="foot">
          {@render outcome()}
          {#if canSave && !on}<Button variant="secondary" size="sm" class="save" onclick={() => { naming = { id: null, name: '' }; }}><Bookmark size={14} aria-hidden="true" />{copy.save}</Button>{/if}
        </div>
      {/if}
    </div>
  </AnchoredPanel>

  {#if menu}
    {@const at = menu}
    <AnchoredPanel open label={at.filter.name} width={260} anchor={() => rects(at.anchor)} onClose={() => { menu = null; }}>
      {#if at.rename && naming}
        <form class="name" onsubmit={(event) => { event.preventDefault(); const name = naming!.name; naming = null; menu = null; void save(at.filter.id, name, at.filter.state); }}>
          <!-- svelte-ignore a11y_autofocus -->
          <Input aria-label={copy.name} maxlength={40} required bind:value={naming.name} autofocus />
          <Button type="submit" disabled={!naming.name.trim()}>{copy.ok}</Button>
        </form>
      {:else}
        <div role="menu" class="entries" aria-label={at.filter.name}>
          <Button variant="ghost" role="menuitem" onclick={() => { naming = { id: at.filter.id, name: at.filter.name }; menu = { ...at, rename: true }; }}><Pencil size={16} aria-hidden="true" />{copy.rename}</Button>
          <Button variant="ghost" role="menuitem" class="danger" onclick={() => { menu = null; remove(at.filter); }}><Trash2 size={16} aria-hidden="true" />{copy.drop}</Button>
        </div>
      {/if}
    </AnchoredPanel>
  {/if}
{/if}

<style>
  .item-filter { display: flex; align-items: center; gap: .5rem; min-width: 0; }
  .item-filter :global(.search-open) { flex: none; }
  .search { position: relative; flex: 0 1 13rem; min-width: 8rem; display: flex; align-items: center; gap: .5rem; }
  .search > :global(svg:first-child) { position: absolute; left: .7rem; opacity: .6; pointer-events: none; }
  .search :global(input) { padding-left: 2.1rem; }
  .item-filter:not(.phone) .search :global(input) { min-height: 32px; height: 32px; padding-block: 0; }
  .item-filter :global(.quick) { flex: 1 1 0; min-width: 0; }
  .chips { display: flex; align-items: center; gap: .375rem; overflow-x: auto; overscroll-behavior-x: contain; scrollbar-width: none; padding-block: 2px; }
  .chips::-webkit-scrollbar { display: none; }
  .chip-set { flex: none; display: inline-flex; align-items: center; }
  .item-filter :global(.chip) { flex: none; gap: .375rem; min-height: 32px; padding: 0 .75rem; border-radius: 999px; font-size: .8125rem; white-space: nowrap; }
  .item-filter :global(.chip[aria-pressed='true']), .item-filter :global(.chip.on) {
    background: color-mix(in srgb, var(--rich-accent) 18%, var(--rich-surface-raised)); color: color-mix(in srgb, var(--rich-accent) 80%, var(--rich-text));
  }
  .item-filter :global(.chip-more) { width: 28px; height: 32px; }
  .n { opacity: .7; font-variant-numeric: tabular-nums; }
  .item-filter :global(.filter-button) { flex: none; gap: .4rem; min-height: 32px; font-size: .8125rem; }
  .launcher { flex: none; }
  .launcher :global(.action-launcher button) { min-height: 32px; }
  .outcome { flex: none; display: inline-flex; align-items: center; gap: .125rem; white-space: nowrap; }
  .outcome:empty { display: none; }
  .result { font-size: .8125rem; color: var(--rich-muted-text, rgb(var(--color-secondary))); white-space: nowrap; font-variant-numeric: tabular-nums; }
  .note { margin: 0; font-size: .8125rem; color: var(--rich-muted-text, rgb(var(--color-secondary))); }
  .chosen {
    min-width: 1.25rem; padding: 0 .3rem; border-radius: 999px; font-size: .75rem; line-height: 1.25rem; font-variant-numeric: tabular-nums;
    background: color-mix(in srgb, var(--rich-accent) 18%, transparent); color: var(--rich-accent);
  }
  /* The panel: the name of a facet on the left, its choice on the right, in one column of rows. */
  .panel { display: flex; flex-direction: column; gap: .375rem; }
  .facet, .panel :global(.rich-filter[data-filter-type='enum']) { display: flex; width: 100%; max-width: none; align-items: center; justify-content: space-between; gap: .75rem; }
  .facet-name { flex: none; font-size: .875rem; }
  .facet :global(.choice-menu) { max-width: 65%; }
  .panel :global(.filter-controls) { display: grid; gap: .375rem; padding: 0; margin: 0; }
  .panel :global(.filter-controls .rich-block-anchor) { width: 100%; }
  /* A legend is no flex item of its fieldset: it is placed at the row's start. */
  .panel :global(.rich-filter[data-filter-type='enum']) { position: relative; justify-content: flex-end; min-height: 34px; padding-left: 6rem; }
  .panel :global(.rich-filter[data-filter-type='enum'] > legend) { position: absolute; left: 0; top: 50%; translate: 0 -50%; width: auto; height: auto; margin: 0; clip: auto; font-size: .875rem; font-weight: 400; }
  .panel :global(.rich-filter .choice-menu) { width: auto; }
  .panel :global(.rich-filter .choice-menu .name) { display: none; }
  .panel :global(.rich-filter .choices) { flex-wrap: wrap; justify-content: flex-end; gap: .25rem; }
  .foot { display: flex; align-items: center; gap: .5rem; margin-top: .25rem; padding-top: .625rem; border-top: 1px solid rgb(var(--color-separator)); }
  .foot :global(.save) { margin-left: auto; gap: .375rem; }
  .name { display: flex; gap: .5rem; padding-top: .25rem; }
  .name :global(button) { flex: none; }
  .entries { display: grid; }
  .entries :global(button) { width: 100%; justify-content: flex-start; gap: .625rem; min-height: 40px; }
  .entries :global(button.danger) { color: rgb(var(--color-danger)); }
  @media (pointer: coarse) {
    .item-filter :global(.chip), .item-filter :global(.filter-button), .launcher :global(.action-launcher button), .foot :global(button), .entries :global(button) { min-height: 44px; }
    .item-filter:not(.phone) .search :global(input) { min-height: 44px; }
    .item-filter :global(.chip-more) { width: 44px; height: 44px; }
  }
  .phone :global(.chip), .phone :global(.filter-button) { min-height: 44px; }
  .phone .search { flex: 1 1 auto; min-width: 0; }
  .phone :global(.search-done) { flex: none; min-height: 44px; padding-inline: .25rem; }
  .phone :global(.filter-button) { min-width: 44px; padding-inline: .7rem; }
  /* A phone's row has room for the button's icon; its name stays for screen readers. */
  .phone .launcher :global(.action-launcher button) { width: 44px; min-height: 44px; padding: 0; justify-content: center; gap: 0; font-size: 0; }
</style>
