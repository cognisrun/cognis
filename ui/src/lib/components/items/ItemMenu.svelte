<script lang="ts">
  /**
   * The item's menus: every gesture (long-press, ⋯), the snooze and plan presets with their
   * resolved times or days, a short decision note, and Move to… (every destination a drag offers).
   * A popover by the row on a wide screen, a bottom sheet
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
  import BookmarkCheck from 'lucide-svelte/icons/bookmark-check';
  import RotateCcw from 'lucide-svelte/icons/rotate-ccw';
  import Scale from 'lucide-svelte/icons/scale';
  import Info from 'lucide-svelte/icons/info';
  import CalendarCheck from 'lucide-svelte/icons/calendar-check';
  import CalendarClock from 'lucide-svelte/icons/calendar-clock';
  import ArrowUpToLine from 'lucide-svelte/icons/arrow-up-to-line';
  import ArrowUp from 'lucide-svelte/icons/arrow-up';
  import ArrowDown from 'lucide-svelte/icons/arrow-down';
  import Move from 'lucide-svelte/icons/move';
  import SquareKanban from 'lucide-svelte/icons/square-kanban';
  import UserRound from 'lucide-svelte/icons/user-round';
  import Bot from 'lucide-svelte/icons/bot';
  import List from 'lucide-svelte/icons/list';
  import type { MoveDestination, MoveKind } from '$lib/items/moves';
  import SignalHigh from 'lucide-svelte/icons/signal-high';
  import PriorityGlyph from './PriorityGlyph.svelte';
  import { tick } from 'svelte';
  import AnchoredPanel from '$lib/components/ui/AnchoredPanel.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { instantOf, timeZone, wallMs } from '$lib/rich-chart-time';
  import type { ItemCopy } from '$lib/items/copy';
  import type { SnoozePreset } from '$lib/items/snooze';
  import { ITEM_PRIORITIES, type ItemPriority, type ItemSlotName, type PlanPreset } from '$lib/items/types';

  export interface SnoozeChoice { preset: SnoozePreset; label: string; when: string; at: number | null }
  export interface PlanChoice { preset: PlanPreset; label: string; when: string }
  /** A menu entry that is not a slot (start work, open in full); `Icon` draws it. */
  export interface MenuEntry { id: string; label: string; Icon: typeof Check; run: () => void }

  let {
    open, mode, title, copy, anchor, slots = [], labels = {}, snooze = [], plan = [], zone = 'UTC', pickDefault = null, detail = false,
    priority = null, onpick, onsnooze, ondecide, ondetail, onplan, onpriority, ontop, onclose, moves = [], onmove, onmoveto, extra = [], last = [],
  }: {
    open: boolean;
    mode: 'menu' | 'snooze' | 'decide' | 'plan' | 'move' | 'priority';
    /** Move to…: where the row can go (`$lib/items/moves`). */
    moves?: MoveDestination[];
    onmove?: (id: string) => void;
    /** The full menu offers Move to…, which shows `moves`. */
    onmoveto?: () => void;
    /** Entries after the slots that are not slots. */
    extra?: MenuEntry[];
    /** Entries that close the menu, after everything else. */
    last?: MenuEntry[];
    /** The row's current priority, marked in the priority menu. */
    priority?: ItemPriority | null;
    /** Set a priority, or '' to clear the reader's own choice. */
    onpriority?: (value: ItemPriority | '') => void;
    title: string;
    copy: ItemCopy;
    anchor: HTMLElement | null;
    slots?: ItemSlotName[];
    /** Declared slot labels that replace the default ones. */
    labels?: Partial<Record<ItemSlotName, string>>;
    snooze?: SnoozeChoice[];
    plan?: PlanChoice[];
    zone?: string;
    pickDefault?: number | null;
    /** Offer the detail sheet in the full menu. */
    detail?: boolean;
    onpick: (slot: ItemSlotName) => void;
    onsnooze: (at: number) => void;
    ondecide: (text: string) => void;
    ondetail?: () => void;
    onplan?: (preset: PlanPreset) => void;
    /** Move the row to the top of its list (the menu's reorder entry); absent when it cannot move. */
    ontop?: () => void;
    onclose: () => void;
  } = $props();

  const ICONS = { done: Check, snooze: Clock, plan: CalendarCheck, priority: SignalHigh, edit: Pencil, decide: Scale, delegate: UserRoundPlus, ask: MessageCircle, open: ExternalLink, track: BookmarkCheck, reopen: RotateCcw, drop: Trash2 };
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
    // In the priority menu 1 to 4 pick urgent to low and 0 clears, as the entries show.
    if (mode === 'priority' && /^[0-4]$/.test(event.key)) {
      event.preventDefault();
      onpriority?.(event.key === '0' ? '' : ITEM_PRIORITIES[Number(event.key) - 1]);
      return;
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
    const entries = [...(panel?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])];
    const index = entries.indexOf(document.activeElement as HTMLElement);
    entries[(index + (event.key === 'ArrowDown' ? 1 : entries.length - 1)) % entries.length]?.focus();
    event.preventDefault();
  }
  const PLAN_ICONS = { today: CalendarCheck, this_week: CalendarRange, later: CalendarClock };
  const heading = $derived(mode === 'snooze' ? copy.snoozeTitle(title) : mode === 'plan' ? copy.planTitle(title)
    : mode === 'move' ? copy.moveToTitle(title) : mode === 'priority' ? copy.priorityTitle(title) : mode === 'decide' ? copy.decide : title);
  const MOVE_KINDS: MoveKind[] = ['group', 'plan', 'owner', 'list', 'position'];
  const moveSections = $derived(MOVE_KINDS.map((kind) => ({ kind, entries: moves.filter((entry) => entry.kind === kind) })).filter((section) => section.entries.length));
  const sectionName = (kind: MoveKind) => ({ group: copy.moveGroups, plan: copy.movePlan, owner: copy.moveOwners, list: copy.moveLists, position: copy.movePosition })[kind];
  function moveIcon(entry: MoveDestination) {
    if (entry.kind === 'owner') return entry.owner === 'agent' ? Bot : UserRound;
    if (entry.kind === 'plan') return entry.id.startsWith('day:') ? CalendarDays : PLAN_ICONS[entry.id.slice(5) as PlanPreset] ?? CalendarCheck;
    if (entry.kind === 'position') return entry.id === 'position:up' ? ArrowUp : entry.id === 'position:down' ? ArrowDown : ArrowUpToLine;
    return entry.kind === 'list' ? List : SquareKanban;
  }
  // The priority menu takes the digit keys as soon as it opens.
  $effect(() => {
    if (!open || mode !== 'priority') return;
    void tick().then(() => panel?.querySelector<HTMLElement>('[role="menuitem"]')?.focus());
  });
</script>

{#snippet entries(list: MenuEntry[])}
  {#each list as entry (entry.id)}
    <Button variant="ghost" role="menuitem" class="item-menu-entry" data-item-entry={entry.id} onclick={entry.run}>
      <entry.Icon size={18} aria-hidden="true" /><span class="item-menu-text">{entry.label}</span>
    </Button>
  {/each}
{/snippet}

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
        {#if mode === 'move'}
          {#each moveSections as section, index (section.kind)}
            {#if index}<div class="item-menu-sep" role="separator"></div>{/if}
            <p class="item-menu-section" aria-hidden="true">{sectionName(section.kind)}</p>
            {#each section.entries as entry (entry.id)}
              {@const Icon = moveIcon(entry)}
              <Button variant="ghost" role="menuitem" class="item-menu-entry" data-move-target={entry.id} onclick={() => onmove?.(entry.id)}>
                <Icon size={18} aria-hidden="true" /><span class="item-menu-text">{entry.label}</span>{#if entry.detail}<span class="item-menu-when">{entry.detail}</span>{/if}
              </Button>
            {/each}
          {/each}
        {:else if mode === 'priority'}
          {#each ITEM_PRIORITIES as value, index (value)}
            <Button variant="ghost" role="menuitem" class="item-menu-entry" data-priority-choice={value} aria-checked={priority === value}
              onclick={() => onpriority?.(value)}>
              <PriorityGlyph priority={value} label={copy.priorities[value]} /><span class="item-menu-text">{copy.priorities[value]}</span>
              {#if priority === value}<Check size={16} aria-hidden="true" />{/if}<kbd class="item-menu-key">{index + 1}</kbd>
            </Button>
          {/each}
          <div class="item-menu-sep" role="separator"></div>
          <Button variant="ghost" role="menuitem" class="item-menu-entry" data-priority-choice="" onclick={() => onpriority?.('')}>
            <PriorityGlyph priority={null} label={copy.priorityClear} /><span class="item-menu-text">{copy.priorityClear}</span><kbd class="item-menu-key">0</kbd>
          </Button>
        {:else if mode === 'plan'}
          {#each plan as choice (choice.preset)}
            {@const Icon = PLAN_ICONS[choice.preset]}
            <Button variant="ghost" role="menuitem" class="item-menu-entry" data-plan-preset={choice.preset} onclick={() => onplan?.(choice.preset)}>
              <Icon size={18} aria-hidden="true" /><span class="item-menu-text">{choice.label}</span>{#if choice.when}<span class="item-menu-when">{choice.when}</span>{/if}
            </Button>
          {/each}
        {:else if mode === 'snooze'}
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
          {@render entries(extra)}
          {#if onmoveto}
            <Button variant="ghost" role="menuitem" class="item-menu-entry" data-item-move-to onclick={onmoveto}><Move size={18} aria-hidden="true" /><span class="item-menu-text">{copy.moveToMenu}</span><kbd class="item-menu-key">m</kbd></Button>
          {/if}
          {#if ontop}
            <Button variant="ghost" role="menuitem" class="item-menu-entry" data-item-move-top onclick={ontop}><ArrowUpToLine size={18} aria-hidden="true" /><span class="item-menu-text">{copy.moveTop}</span></Button>
          {/if}
          {#if (detail && ondetail) || last.length}<div class="item-menu-sep" role="separator"></div>{/if}
          {#if detail && ondetail}
            <Button variant="ghost" role="menuitem" class="item-menu-entry" onclick={ondetail}><Info size={18} aria-hidden="true" /><span class="item-menu-text">{copy.details}</span></Button>
          {/if}
          {@render entries(last)}
        {/if}
      </div>
    {/if}
  </div>
</AnchoredPanel>

<style>
  .item-menu-title { margin: 0; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .item-menu { display: flex; flex-direction: column; margin: -.25rem; }
  .item-menu :global(.item-menu-entry) {
    width: 100%; min-height: 44px; justify-content: flex-start; gap: .75rem; padding: 0 .625rem;
    color: inherit; font-size: .9375rem; font-weight: 450;
  }
  .item-menu :global(.item-menu-entry.danger) { color: rgb(var(--color-danger)); }
  .item-menu-text { flex: 1; text-align: left; }
  .item-menu-key { min-width: 1.25rem; padding: 0 .3rem; border-radius: .3rem; border: 1px solid rgb(var(--color-separator)); color: rgb(var(--color-muted)); font: inherit; font-size: .75rem; text-align: center; }
  @media (pointer: coarse) { .item-menu-key { display: none; } }
  .item-menu-when { color: rgb(var(--color-muted)); font-size: .8125rem; font-variant-numeric: tabular-nums; }
  .item-menu-section { margin: .375rem .625rem .125rem; color: rgb(var(--color-muted)); font-size: .75rem; font-weight: 600; }
  .item-menu-sep { height: 1px; margin: .25rem .5rem; background: rgb(var(--color-separator)); }
  .item-menu-form { display: flex; flex-direction: column; gap: .5rem; padding: .25rem; }
  .item-menu-label { font-size: .875rem; font-weight: 550; color: rgb(var(--color-secondary)); }
  .item-menu-input {
    min-height: 44px; padding: 0 .75rem; border-radius: .625rem; border: 1px solid rgb(var(--color-control-border));
    background: rgb(var(--color-surface)); color: inherit; font: inherit;
  }
  .item-menu-row { display: flex; justify-content: flex-end; gap: .5rem; }
</style>
