<script lang="ts">
  /**
   * The item's menus: every gesture (long-press, ⋯), the snooze presets with their resolved
   * times, and a short decision note. A popover by the row on a wide screen, a bottom sheet
   * on a phone (AnchoredPanel).
   */
  import Check from 'lucide-svelte/icons/check';
  import Clock from 'lucide-svelte/icons/clock';
  import Moon from 'lucide-svelte/icons/moon';
  import Sunrise from 'lucide-svelte/icons/sunrise';
  import CalendarRange from 'lucide-svelte/icons/calendar-range';
  import CalendarDays from 'lucide-svelte/icons/calendar-days';
  import Pencil from 'lucide-svelte/icons/pencil';
  import UserRoundPlus from 'lucide-svelte/icons/user-round-plus';
  import MessageCircle from 'lucide-svelte/icons/message-circle';
  import ExternalLink from 'lucide-svelte/icons/external-link';
  import Trash2 from 'lucide-svelte/icons/trash-2';
  import Scale from 'lucide-svelte/icons/scale';
  import Info from 'lucide-svelte/icons/info';
  import { tick } from 'svelte';
  import AnchoredPanel from '$lib/components/ui/AnchoredPanel.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { instantOf, timeZone, wallMs } from '$lib/rich-chart-time';
  import type { ItemCopy } from '$lib/items/copy';
  import type { SnoozePreset } from '$lib/items/snooze';
  import type { ItemSlotName } from '$lib/items/types';

  export interface SnoozeChoice { preset: SnoozePreset; label: string; when: string; at: number | null }

  let {
    open, mode, title, copy, anchor, slots = [], labels = {}, snooze = [], zone = 'UTC', pickDefault = null, detail = false,
    onpick, onsnooze, ondecide, ondetail, onclose,
  }: {
    open: boolean;
    mode: 'menu' | 'snooze' | 'decide';
    title: string;
    copy: ItemCopy;
    anchor: HTMLElement | null;
    slots?: ItemSlotName[];
    /** Declared slot labels that replace the default ones. */
    labels?: Partial<Record<ItemSlotName, string>>;
    snooze?: SnoozeChoice[];
    zone?: string;
    pickDefault?: number | null;
    /** Offer the detail sheet in the full menu. */
    detail?: boolean;
    onpick: (slot: ItemSlotName) => void;
    onsnooze: (at: number) => void;
    ondecide: (text: string) => void;
    ondetail?: () => void;
    onclose: () => void;
  } = $props();

  const ICONS = { done: Check, snooze: Clock, edit: Pencil, decide: Scale, delegate: UserRoundPlus, ask: MessageCircle, open: ExternalLink, drop: Trash2 };
  const PRESET_ICONS = { hour: Clock, evening: Moon, morning: Sunrise, next_week: CalendarRange, pick: CalendarDays };
  let picking = $state(false);
  let picked = $state('');
  let note = $state('');
  let panel = $state<HTMLElement>();

  const tz = $derived(timeZone(zone));
  // datetime-local reads and writes the document zone's wall clock.
  const toLocal = (at: number) => new Date(wallMs(at, tz)).toISOString().slice(0, 16);
  const fromLocal = (value: string) => {
    const wall = Date.parse(`${value}:00Z`);
    return Number.isFinite(wall) ? instantOf(wall, tz) : NaN;
  };
  $effect(() => {
    if (!open) { picking = false; note = ''; return; }
    if (pickDefault !== null) picked = toLocal(pickDefault);
  });
  async function choose(choice: SnoozeChoice) {
    if (choice.preset === 'pick') {
      picking = true;
      await tick();
      panel?.querySelector<HTMLInputElement>('input[type="datetime-local"]')?.focus();
    } else if (choice.at !== null) onsnooze(choice.at);
  }
  function confirmPick(event: SubmitEvent) {
    event.preventDefault();
    const at = fromLocal(picked);
    if (Number.isFinite(at)) onsnooze(at);
  }
  function confirmNote(event: SubmitEvent) {
    event.preventDefault();
    if (note.trim()) ondecide(note.trim());
  }
  // Arrow keys move between the menu entries.
  function menuKeys(event: KeyboardEvent) {
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const entries = [...(panel?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])];
    const index = entries.indexOf(document.activeElement as HTMLElement);
    entries[(index + (event.key === 'ArrowDown' ? 1 : entries.length - 1)) % entries.length]?.focus();
    event.preventDefault();
  }
  const heading = $derived(mode === 'snooze' ? copy.snoozeTitle(title) : mode === 'decide' ? copy.decide : title);
</script>

<AnchoredPanel {open} label={heading} width={320} onClose={onclose}
  anchor={() => anchor ? [anchor.getBoundingClientRect()] : []}>
  {#snippet header()}<p class="item-menu-title">{heading}</p>{/snippet}
  <div bind:this={panel} class="item-menu" data-item-menu={mode}>
    {#if mode === 'decide'}
      <form class="item-menu-form" onsubmit={confirmNote}>
        <label class="item-menu-label" for="item-decide-note">{copy.decidedNote}</label>
        <!-- svelte-ignore a11y_autofocus -->
        <input id="item-decide-note" class="item-menu-input" bind:value={note} maxlength="500" autofocus />
        <div class="item-menu-row"><Button variant="ghost" onclick={onclose}>{copy.cancel}</Button><Button type="submit" disabled={!note.trim()}>{copy.confirm}</Button></div>
      </form>
    {:else if mode === 'snooze' && picking}
      <form class="item-menu-form" onsubmit={confirmPick}>
        <label class="item-menu-label" for="item-snooze-pick">{copy.snoozeAt}</label>
        <input id="item-snooze-pick" class="item-menu-input" type="datetime-local" bind:value={picked} required />
        <div class="item-menu-row"><Button variant="ghost" onclick={() => { picking = false; }}>{copy.cancel}</Button><Button type="submit">{copy.confirm}</Button></div>
      </form>
    {:else}
      <div role="menu" tabindex="-1" aria-label={heading} onkeydown={menuKeys}>
        {#if mode === 'snooze'}
          {#each snooze as choice (choice.preset)}
            {@const Icon = PRESET_ICONS[choice.preset]}
            {#if choice.preset === 'pick' && snooze.length > 1}<div class="item-menu-sep" role="separator"></div>{/if}
            <Button variant="ghost" role="menuitem" class="item-menu-entry" data-snooze-preset={choice.preset} onclick={() => choose(choice)}>
              <Icon size={18} aria-hidden="true" /><span class="item-menu-text">{choice.label}</span>{#if choice.when}<span class="item-menu-when">{choice.when}</span>{/if}
            </Button>
          {/each}
        {:else}
          {#each slots as slot (slot)}
            {@const Icon = ICONS[slot]}
            <Button variant="ghost" role="menuitem" class={`item-menu-entry ${slot === 'drop' ? 'danger' : ''}`} data-item-slot={slot} onclick={() => onpick(slot)}>
              <Icon size={18} aria-hidden="true" /><span class="item-menu-text">{labels[slot] ?? copy[slot]}</span>
            </Button>
          {/each}
          {#if detail && ondetail}
            <div class="item-menu-sep" role="separator"></div>
            <Button variant="ghost" role="menuitem" class="item-menu-entry" onclick={ondetail}><Info size={18} aria-hidden="true" /><span class="item-menu-text">{copy.details}</span></Button>
          {/if}
        {/if}
      </div>
    {/if}
  </div>
</AnchoredPanel>

<style>
  .item-menu-title { margin: 0; font-weight: 600; overflow-wrap: anywhere; }
  .item-menu { display: flex; flex-direction: column; margin: -.25rem; }
  .item-menu :global(.item-menu-entry) {
    width: 100%; min-height: 44px; justify-content: flex-start; gap: .75rem; padding: 0 .625rem;
    color: inherit; font-size: .9375rem; font-weight: 450;
  }
  .item-menu :global(.item-menu-entry.danger) { color: rgb(var(--color-danger)); }
  .item-menu-text { flex: 1; text-align: left; }
  .item-menu-when { color: rgb(var(--color-muted)); font-size: .8125rem; font-variant-numeric: tabular-nums; }
  .item-menu-sep { height: 1px; margin: .25rem .5rem; background: rgb(var(--color-separator)); }
  .item-menu-form { display: flex; flex-direction: column; gap: .5rem; padding: .25rem; }
  .item-menu-label { font-size: .875rem; font-weight: 550; color: rgb(var(--color-secondary)); }
  .item-menu-input {
    min-height: 44px; padding: 0 .75rem; border-radius: .625rem; border: 1px solid rgb(var(--color-control-border));
    background: rgb(var(--color-surface)); color: inherit; font: inherit;
  }
  .item-menu-row { display: flex; justify-content: flex-end; gap: .5rem; }
</style>
