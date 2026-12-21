<script lang="ts">
  /**
   * A list of item rows with one tab stop (roving tabindex) and list-scoped keys:
   * j/k or arrows move, x done, s snooze, e edit, a ask, d delegate, Enter detail, n new, z undo.
   * Keys act only while focus is in the list, so document shortcuts keep working elsewhere.
   */
  import { onMount, type Snippet } from 'svelte';
  import { focusItemList, registerItemList, showsKeyHint } from '$lib/items/key-hint.svelte';
  import ItemRow from './ItemRow.svelte';
  import type { ItemCopy } from '$lib/items/copy';
  import type { ItemSlotName, ItemView } from '$lib/items/types';

  let {
    items, copy, label, onaction, onopen, onmenu, oncapture, onundo, work, below,
  }: {
    items: ItemView[];
    copy: ItemCopy;
    label: string;
    onaction: (item: ItemView, slot: ItemSlotName, anchor: HTMLElement, choice?: string) => void;
    onopen: (item: ItemView) => void;
    onmenu: (item: ItemView, anchor: HTMLElement) => void;
    oncapture?: () => void;
    onundo?: () => void;
    work?: Snippet<[string[]]>;
    /** Drawn under a row: the live work its actions started. */
    below?: Snippet<[ItemView]>;
  } = $props();

  const KEYS: Record<string, ItemSlotName> = { x: 'done', s: 'snooze', e: 'edit', a: 'ask', d: 'delegate' };
  const HINT_KEY = 'cognis.items.keys-used';
  let list = $state<HTMLElement>();
  let current = $state('');
  let within = $state(false);
  let keysUsed = $state(typeof localStorage !== 'undefined' && localStorage.getItem(HINT_KEY) === '1');
  // The tab stop stays on the current row, or the row that took its place when it left.
  // The index follows the row as rows above it come and go, and is also taken when the
  // row is chosen: an action can hide it in the same tick.
  let lastIndex = 0;
  function select(key: string) {
    current = key;
    lastIndex = Math.max(0, items.findIndex((item) => item.key === key));
  }
  $effect.pre(() => {
    const index = items.findIndex((item) => item.key === current);
    if (index >= 0) lastIndex = index;
  });
  const stop = $derived.by(() => {
    const index = items.findIndex((item) => item.key === current);
    if (index >= 0) return items[index].key;
    return items[Math.min(lastIndex, items.length - 1)]?.key ?? '';
  });
  let hadFocus = false;
  onMount(() => registerItemList(list!));
  // One hint row per document: under the focused list, otherwise under the first one.
  const hint = $derived(!keysUsed && items.length > 0 && !!list && showsKeyHint(list));
  $effect(() => {
    // A row that left (done, snoozed) hands focus to its neighbour instead of the page.
    // Runs on every list change: the neighbour can be the row that was the stop already.
    const key = stop;
    void items;
    const lost = !document.activeElement || document.activeElement === document.body;
    if (hadFocus && key && lost) rowElement(key)?.focus({ preventScroll: false });
  });

  function rowElement(key: string) {
    return list?.querySelector<HTMLElement>(`[data-item-key="${CSS.escape(key)}"]`) ?? null;
  }
  function move(step: number) {
    const index = Math.max(0, items.findIndex((item) => item.key === stop));
    const next = items[Math.min(items.length - 1, Math.max(0, index + step))];
    if (!next) return;
    select(next.key);
    const row = rowElement(next.key);
    row?.focus();
    row?.scrollIntoView({ block: 'nearest' });
  }
  function used() {
    if (keysUsed) return;
    keysUsed = true;
    try { localStorage.setItem(HINT_KEY, '1'); } catch { /* private mode keeps the hint */ }
  }
  function keydown(event: KeyboardEvent) {
    if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
    const target = event.target as HTMLElement;
    if (target.closest('input, textarea, select, [contenteditable="true"]')) return;
    const item = items.find((entry) => entry.key === stop);
    const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
    if (key === 'j' || key === 'ArrowDown') { event.preventDefault(); used(); move(1); return; }
    if (key === 'k' || key === 'ArrowUp') { event.preventDefault(); used(); move(-1); return; }
    if (key === 'Home' || key === 'End') { event.preventDefault(); move(key === 'Home' ? -items.length : items.length); return; }
    if (key === 'n' && oncapture) { event.preventDefault(); used(); oncapture(); return; }
    if (key === 'z' && onundo) { event.preventDefault(); used(); onundo(); return; }
    if (!item) return;
    const anchor = rowElement(item.key);
    if (!anchor) return;
    if (key === 'Enter' && target === anchor) { event.preventDefault(); used(); onopen(item); return; }
    const slot = KEYS[key];
    if (slot && item.slots.includes(slot)) { event.preventDefault(); used(); onaction(item, slot, anchor); }
  }
</script>

<!-- svelte-ignore a11y_interactive_supports_focus -->
<div bind:this={list} class="item-list" role="listbox" aria-label={label} tabindex={-1}
  onkeydown={keydown} onfocusin={() => { within = true; hadFocus = true; focusItemList(list!, true); }}
  onfocusout={(event) => {
    if (list?.contains(event.relatedTarget as Node)) return;
    within = false;
    // Focus moving out of every list (not to another one) puts the hint back under the first.
    focusItemList(list!, false);
    // A focused row that leaves the list drops focus to the body; keep the claim so its neighbour takes it.
    if (event.relatedTarget) hadFocus = false;
  }}>
  {#each items as item (item.key)}
    <ItemRow {item} {copy} focused={item.key === stop} active={within && item.key === stop} {work}
      onfocusrow={() => select(item.key)}
      onaction={(slot, anchor, choice) => { select(item.key); onaction(item, slot, anchor, choice); }}
      onopen={() => { select(item.key); onopen(item); }}
      onmenu={(anchor) => { select(item.key); onmenu(item, anchor); }} />
    {#if below}{@render below(item)}{/if}
  {/each}
</div>
{#if hint}
  <div class="item-keys" aria-hidden="true">
    {#each copy.keys as entry (entry.join())}
      <span>{#each entry.slice(0, -1) as key (key)}<kbd>{key}</kbd>{/each} {entry.at(-1)}</span>
    {/each}
  </div>
{/if}

<style>
  .item-list {
    overflow: hidden;
    border-radius: var(--rich-radius-card, .875rem);
    background: var(--rich-surface-solid, rgb(var(--color-surface)));
    box-shadow: var(--rich-shadow-surface, var(--shadow-surface));
    outline: none;
  }
  .item-keys {
    display: none; flex-wrap: wrap; gap: .25rem .875rem; margin-top: .5rem;
    color: var(--rich-muted, rgb(var(--color-muted))); font-size: .75rem;
  }
  .item-keys span { display: inline-flex; align-items: center; gap: .2rem; }
  .item-keys kbd {
    min-width: 1.25rem; padding: 0 .3rem; border-radius: .3rem; text-align: center; font: inherit; font-weight: 600;
    background: color-mix(in srgb, var(--rich-text, rgb(var(--color-foreground))) 8%, transparent);
  }
  @media (hover: hover) and (pointer: fine) { .item-keys { display: flex; } }
</style>
