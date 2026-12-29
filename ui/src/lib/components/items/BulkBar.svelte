<script lang="ts">
  /**
   * The selection's floating bar: how many rows are selected, the actions the list offers in bulk
   * and clearing the selection. It floats at the bottom of the list while the list scrolls by.
   * On a phone it shows at most four actions as icons (with their names for assistive tech); the
   * rest go into ⋯. Each action runs once per selected row with one undo for them all.
   */
  import Check from 'lucide-svelte/icons/check';
  import Clock from 'lucide-svelte/icons/clock';
  import CalendarCheck from 'lucide-svelte/icons/calendar-check';
  import Trash2 from 'lucide-svelte/icons/trash-2';
  import SignalHigh from 'lucide-svelte/icons/signal-high';
  import X from 'lucide-svelte/icons/x';
  import Ellipsis from 'lucide-svelte/icons/ellipsis';
  import Button from '$lib/components/ui/Button.svelte';
  import ItemMenu from './ItemMenu.svelte';
  import type { ItemCopy } from '$lib/items/copy';
  import type { BulkSlotName, ItemSlotName } from '$lib/items/types';

  let { count, slots, copy, labels = {}, onrun, onclear }: {
    count: number;
    slots: BulkSlotName[];
    copy: ItemCopy;
    labels?: Partial<Record<ItemSlotName, string>>;
    /** Run a slot on the selection; `anchor` positions its follow-up menu (snooze, plan). */
    onrun: (slot: BulkSlotName, anchor: HTMLElement) => void;
    onclear: () => void;
  } = $props();

  const ICONS = { done: Check, snooze: Clock, plan: CalendarCheck, priority: SignalHigh, drop: Trash2 };
  const MAX_VISIBLE = 4;
  const shown = $derived(slots.length > MAX_VISIBLE ? slots.slice(0, MAX_VISIBLE - 1) : slots);
  const overflow = $derived(slots.slice(shown.length));
  let moreButton = $state<HTMLElement | null>(null);
  let moreOpen = $state(false);
</script>

<div class="bulk-bar" role="toolbar" aria-label={copy.selected(count)} data-testid="item-bulk-bar">
  <span class="bulk-count" aria-live="polite">{copy.selected(count)}</span>
  <div class="bulk-actions">
    {#each shown as slot (slot)}
      {@const Icon = ICONS[slot]}
      <Button variant={slot === 'done' ? 'primary' : 'secondary'} size="sm" class={`bulk-action ${slot === 'drop' ? 'danger' : ''}`} data-bulk-slot={slot}
        aria-label={labels[slot] ?? copy[slot]} aria-haspopup={slot === 'snooze' || slot === 'plan' || slot === 'priority' ? 'menu' : undefined}
        onclick={(event) => onrun(slot, event.currentTarget as HTMLElement)}>
        <Icon size={16} aria-hidden="true" /><span class="bulk-label">{labels[slot] ?? copy[slot]}</span>
      </Button>
    {/each}
    {#if overflow.length}
      <Button variant="secondary" size="sm" class="bulk-action" aria-label={copy.more} aria-haspopup="menu" aria-expanded={moreOpen}
        onclick={(event) => { moreButton = event.currentTarget as HTMLElement; moreOpen = !moreOpen; }}><Ellipsis size={16} /></Button>
    {/if}
  </div>
  <!-- Clearing the selection dismisses the bar: the last control, at the right edge (DESIGN.md). -->
  <Button variant="ghost" size="icon-mobile" class="bulk-clear" aria-label={copy.clearSelection} title={`${copy.clearSelection} (Esc)`} onclick={onclear}><X size={18} /></Button>
</div>

{#if overflow.length}
  <ItemMenu open={moreOpen} mode="menu" title={copy.selected(count)} {copy} anchor={moreButton} slots={overflow} {labels}
    onpick={(slot) => { moreOpen = false; onrun(slot as BulkSlotName, moreButton!); }}
    onsnooze={() => {}} ondecide={() => {}} onclose={() => { moreOpen = false; }} />
{/if}

<style>
  .bulk-bar {
    position: sticky; bottom: max(.75rem, var(--app-safe-area-bottom, 0px)); z-index: 3;
    display: flex; align-items: center; gap: .375rem; width: fit-content; max-width: 100%; margin: .625rem auto 0;
    padding: .25rem .25rem .25rem .875rem; border-radius: 999px;
    background: var(--rich-surface-solid, rgb(var(--color-elevated, var(--color-surface))));
    color: var(--rich-text, rgb(var(--color-foreground)));
    border: 1px solid var(--rich-line, rgb(var(--color-separator)));
    box-shadow: var(--rich-shadow, var(--shadow-overlay));
  }
  .bulk-bar :global(.bulk-clear) { flex: none; width: 44px; height: 44px; }
  .bulk-count { padding-right: .25rem; font-size: .875rem; font-weight: 600; white-space: nowrap; font-variant-numeric: tabular-nums; }
  .bulk-actions { display: flex; gap: .375rem; }
  .bulk-actions :global(.bulk-action) { gap: .3rem; border-radius: 999px; }
  .bulk-actions :global(.bulk-action.danger) { color: rgb(var(--color-danger)); }
  @media (max-width: 639.98px), (pointer: coarse) {
    .bulk-actions :global(.bulk-action) { min-width: 44px; min-height: 44px; padding-inline: .625rem; }
  }
  @media (max-width: 639.98px) {
    .bulk-label { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
  }
</style>
