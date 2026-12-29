<script lang="ts">
  /**
   * The whole item: quick actions, the agent work on it, key facts, its source, attached work, the
   * note (editable when the list declares how), its history and the list's declared sections. A side
   * sheet on a wide screen, a bottom sheet on a phone (full height when the item has a page of its own).
   */
  import Check from 'lucide-svelte/icons/check';
  import Clock from 'lucide-svelte/icons/clock';
  import Pencil from 'lucide-svelte/icons/pencil';
  import UserRoundPlus from 'lucide-svelte/icons/user-round-plus';
  import MessageCircle from 'lucide-svelte/icons/message-circle';
  import ExternalLink from 'lucide-svelte/icons/external-link';
  import Trash2 from 'lucide-svelte/icons/trash-2';
  import BookmarkCheck from 'lucide-svelte/icons/bookmark-check';
  import RotateCcw from 'lucide-svelte/icons/rotate-ccw';
  import Scale from 'lucide-svelte/icons/scale';
  import Ellipsis from 'lucide-svelte/icons/ellipsis';
  import Move from 'lucide-svelte/icons/move';
  import Play from 'lucide-svelte/icons/play';
  import type { Snippet } from 'svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Maximize2 from 'lucide-svelte/icons/maximize-2';
  import ItemMenu, { type MenuEntry } from './ItemMenu.svelte';
  import { namedIcon } from '$lib/components/rich/rich-icons';
  import type { ItemCopy } from '$lib/items/copy';
  import type { ItemSlotName, ItemView } from '$lib/items/types';
  import type { KeyResolver } from '$lib/rich/keymap';

  export interface HistoryEntry { at: string; actor: string; text: string }

  let {
    open, item, copy, fields = [], note = null, history = [], labels = {}, onpick, onsavenote, onclose, work, runs, keys,
    sections, notes, full = false, onpage, onmoveto, onstart,
  }: {
    /** Opens Move to… for the item; absent when it cannot move. */
    onmoveto?: (anchor: HTMLElement) => void;
    /** Starts other work beside the work that waits: in the menu, since the work shows its own next step. */
    onstart?: (anchor: HTMLElement) => void;
    /** The list's declared sections, rendered for the open item. */
    sections?: Snippet;
    /** The item's notes and the field that adds one. */
    notes?: Snippet;
    /** On a phone the sheet takes the whole screen (the item's page there). */
    full?: boolean;
    /** Opens the item's own page. */
    onpage?: () => void;
    /** The document's keys: `back` (Vim's h) closes the detail, back to the row it came from. */
    keys?: KeyResolver;
    open: boolean;
    item: ItemView | null;
    copy: ItemCopy;
    fields?: Array<{ label: string; value: string }>;
    /** The row's note, and whether saving it is possible. */
    note?: { value: string; editable: boolean } | null;
    history?: HistoryEntry[];
    labels?: Partial<Record<ItemSlotName, string>>;
    onpick: (slot: ItemSlotName, anchor: HTMLElement) => void;
    onsavenote: (text: string) => void;
    onclose: () => void;
    work?: Snippet<[string[]]>;
    /** The agent work on the item, with the way to start more. */
    runs?: Snippet;
  } = $props();

  const ICONS = { done: Check, snooze: Clock, edit: Pencil, decide: Scale, delegate: UserRoundPlus, ask: MessageCircle, open: ExternalLink, track: BookmarkCheck, reopen: RotateCcw, drop: Trash2 };
  const QUICK: ItemSlotName[] = ['done', 'reopen', 'snooze', 'track', 'delegate', 'ask', 'edit', 'open', 'drop'];
  let wide = $state(typeof window !== 'undefined' && window.innerWidth >= 720);
  let draft = $state('');
  let noteKey = '';
  $effect(() => {
    // A new item (or a changed saved note) starts the draft from the row.
    const key = `${item?.key}\u0000${note?.value ?? ''}`;
    if (open && key !== noteKey) { noteKey = key; draft = note?.value ?? ''; }
    if (open) wide = window.innerWidth >= 720;
  });
  const KindIcon = $derived(namedIcon(item?.kind?.icon));
  const quick = $derived(QUICK.filter((slot) => item?.slots.includes(slot)));
  // One action row (HIG): the primary first (finishing the item), then up to three secondary actions
  // of the same size, then ⋯ with the rest and the destructive one.
  interface DetailAction extends Omit<MenuEntry, 'run'> { slot?: ItemSlotName; testid?: string; popup?: 'menu' | 'dialog'; run: (anchor: HTMLElement) => void }
  const VISIBLE_SECONDARY = 3;
  const slotAction = (slot: ItemSlotName): DetailAction => ({
    id: slot, slot, label: labels[slot] ?? copy[slot], Icon: ICONS[slot as keyof typeof ICONS] ?? Check, run: (anchor) => onpick(slot, anchor),
    popup: slot === 'snooze' || slot === 'decide' ? 'menu' : undefined,
  });
  const others = $derived.by((): DetailAction[] => [
    ...(['reopen', 'snooze', 'track', 'delegate'] as ItemSlotName[]).filter((slot) => quick.includes(slot)).map(slotAction),
    ...(onmoveto ? [{ id: 'move', label: copy.moveToMenu, Icon: Move, run: onmoveto, testid: 'item-detail-move', popup: 'menu' as const }] : []),
    ...(['ask', 'edit', 'open'] as ItemSlotName[]).filter((slot) => quick.includes(slot)).map(slotAction),
  ]);
  const primary = $derived(quick.includes('done') ? slotAction('done') : others[0] ?? null);
  const rest = $derived(others.filter((action) => action.id !== primary?.id));
  const secondary = $derived(rest.slice(0, VISIBLE_SECONDARY));
  const overflow = $derived([...rest.slice(VISIBLE_SECONDARY),
    ...(onstart ? [{ id: 'work', label: copy.startWork, Icon: Play, run: onstart, popup: 'dialog' as const }] : []),
    ...(quick.includes('drop') ? [slotAction('drop')] : [])]);
  let overflowButton = $state<HTMLElement | null>(null);
  let overflowOpen = $state(false);
  $effect(() => { if (!open) overflowOpen = false; });
  function keydown(event: KeyboardEvent) {
    if (!open || !keys || event.defaultPrevented) return;
    if (!(event.target instanceof Element) || !event.target.closest('.item-detail-panel')) return;
    const match = keys.resolve(event);
    if (match?.kind === 'command' && match.command === 'back') { event.preventDefault(); onclose(); }
  }
</script>

<svelte:window onkeydown={keydown} />

<Sheet open={open && !!item} onClose={onclose} side={wide ? 'right' : 'bottom'} label={item?.title ?? copy.details} class="item-detail-panel"
  maxHeight={full && !wide ? '100dvh' : undefined}>
  {#snippet header()}
    {#if item}
      <div class="item-detail-head" data-testid="item-detail">
        <div class="item-detail-title-row">
          <h2 class="item-detail-title">{item.title}</h2>
          <!-- Opening the item in full is navigation, not an action on it: it sits by the title. -->
          {#if onpage}
            <Button variant="ghost" size="icon-mobile" class="item-detail-open-page" data-testid="item-detail-page"
              aria-label={copy.openPage} title={copy.openPage} onclick={() => onpage()}><Maximize2 size={18} aria-hidden="true" /></Button>
          {/if}
        </div>
        <div class="item-detail-meta">
          {#if item.kind}<span style:color={item.kind.hue ? `rgb(var(--chart-hue-${item.kind.hue}))` : null}>{#if KindIcon}<KindIcon size={14} aria-hidden="true" />{/if}{item.kind.label}</span>{/if}
          {#if item.due}<span class="due {item.due.tone}"><Clock size={14} aria-hidden="true" />{item.due.text}</span>{/if}
        </div>
      </div>
    {/if}
  {/snippet}
  {#if item}
    <div class="item-detail">
      {#if primary || overflow.length}
        <div class="item-detail-actions" role="toolbar" aria-label={copy.options}>
          {#each primary ? [primary, ...secondary] : secondary as action, index (action.id)}
            {@const Icon = action.Icon}
            <Button variant={index === 0 && primary ? 'primary' : 'secondary'} size="sm" class={`item-detail-action ${index === 0 && primary ? 'item-detail-primary' : ''}`}
              data-item-slot={action.slot} data-testid={action.testid} aria-haspopup={action.popup}
              onclick={(event) => action.run(event.currentTarget as HTMLElement)}><Icon size={16} aria-hidden="true" /><span class="item-detail-action-label">{action.label}</span></Button>
          {/each}
          {#if overflow.length}
            <Button variant="secondary" size="sm" class="item-detail-action item-detail-more" aria-label={copy.more} aria-haspopup="menu"
              aria-expanded={overflowOpen} data-testid="item-detail-more"
              onclick={(event) => { overflowButton = event.currentTarget as HTMLElement; overflowOpen = !overflowOpen; }}><Ellipsis size={18} aria-hidden="true" /></Button>
          {/if}
        </div>
      {/if}
      {#if runs}
        <section class="item-detail-section" aria-label={copy.runs} data-testid="item-detail-runs">
          <h3>{copy.runs}</h3>
          {@render runs()}
        </section>
      {/if}
      {#if fields.length}
        <dl class="item-detail-fields">
          {#each fields as field (field.label)}<div><dt>{field.label}</dt><dd>{field.value}</dd></div>{/each}
        </dl>
      {/if}
      {#if notes}{@render notes()}{/if}
      {#if sections}{@render sections()}{/if}
      {#if item.source}
        <section class="item-detail-section" aria-label={copy.source}>
          <h3>{copy.source}</h3>
          <p class="item-detail-source">
            {#if item.source.url}<a href={item.source.url} target="_blank" rel="noopener noreferrer">{item.source.label}<ExternalLink size={14} aria-hidden="true" /></a>
            {:else}{item.source.label}{/if}
          </p>
        </section>
      {/if}
      {#if item.work.length}
        <section class="item-detail-section" aria-label={copy.work}>
          <h3>{copy.work}</h3>
          {#if work}{@render work(item.work)}{:else}<p class="item-detail-muted" data-work-items={item.work.join(' ')}>{copy.workPending} · {item.work.length}</p>{/if}
        </section>
      {/if}
      {#if note}
        <section class="item-detail-section">
          <h3><label for="item-detail-note">{copy.note}</label></h3>
          {#if note.editable}
            <textarea id="item-detail-note" class="item-detail-note" rows="3" maxlength="4000" bind:value={draft}></textarea>
            {#if draft !== note.value}
              <div class="item-detail-note-actions"><Button size="sm" onclick={() => onsavenote(draft)}>{copy.saveNote}</Button></div>
            {/if}
          {:else}<p id="item-detail-note" class="item-detail-text">{note.value || '—'}</p>{/if}
        </section>
      {/if}
      {#if history.length}
        <section class="item-detail-section" aria-label={copy.history}>
          <h3>{copy.history}</h3>
          <ol class="item-detail-history">
            {#each history as entry, index (index)}
              <li><span class="when">{entry.at}</span><span>{entry.actor ? `${entry.actor}: ` : ''}{entry.text}</span></li>
            {/each}
          </ol>
        </section>
      {/if}
    </div>
  {/if}
</Sheet>

{#if item && overflow.length}
  <ItemMenu open={open && overflowOpen} mode="menu" title={item.title} {copy} anchor={overflowButton} {labels}
    slots={overflow.flatMap((action) => (action.slot ? [action.slot] : []))}
    extra={overflow.filter((action) => !action.slot).map((action) => ({ ...action, run: () => { overflowOpen = false; action.run(overflowButton!); } }))}
    onpick={(slot) => { overflowOpen = false; onpick(slot, overflowButton!); }}
    onsnooze={() => {}} ondecide={() => {}} onclose={() => { overflowOpen = false; }} />
{/if}

<style>
  .item-detail-head { min-width: 0; }
  .item-detail-title { margin: 0; font-size: 1.125rem; font-weight: 650; line-height: 1.3; overflow-wrap: anywhere; }
  .item-detail-meta { display: flex; flex-wrap: wrap; gap: .25rem .75rem; margin-top: .25rem; color: rgb(var(--color-muted)); font-size: .8125rem; }
  .item-detail-meta span { display: inline-flex; align-items: center; gap: .25rem; }
  .item-detail-meta .due.late { color: rgb(var(--color-danger)); font-weight: 600; }
  .item-detail-meta .due.today { color: rgb(var(--color-warning)); font-weight: 600; }
  .item-detail { display: flex; flex-direction: column; gap: 1.25rem; }
  .item-detail-title-row { display: flex; align-items: flex-start; gap: .25rem; }
  .item-detail-title-row .item-detail-title { flex: 1; min-width: 0; }
  .item-detail-title-row :global(.item-detail-open-page) { flex: none; width: 44px; height: 44px; margin: -.5rem -.5rem 0 0; }
  .item-detail-actions { display: flex; align-items: center; gap: .5rem; min-width: 0; container-type: inline-size; }
  .item-detail-actions :global(svg) { flex: none; }
  .item-detail-actions :global(.item-detail-action) { flex: 0 1 auto; min-width: 0; gap: .375rem; white-space: nowrap; }
  .item-detail-actions :global(.item-detail-primary) { flex-shrink: 0; }
  .item-detail-action-label { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
  .item-detail-actions :global(.item-detail-more) { flex: none; padding-inline: .75rem; }
  @media (max-width: 639.98px), (pointer: coarse) {
    .item-detail-actions :global(.item-detail-action) { min-height: 44px; }
  }
  /* A narrow sheet keeps the row on one line: the secondary actions show their icons only. */
  @container (max-width: 459.98px) {
    .item-detail-actions :global(.item-detail-action:not(.item-detail-primary)) { min-width: 44px; padding-inline: .625rem; }
    .item-detail-actions :global(.item-detail-action:not(.item-detail-primary) .item-detail-action-label) {
      position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap;
    }
  }
  .item-detail-fields { display: grid; gap: .5rem; margin: 0; }
  .item-detail-fields div { display: grid; grid-template-columns: minmax(6rem, 35%) 1fr; gap: .75rem; font-size: .875rem; }
  .item-detail-fields dt { color: rgb(var(--color-secondary)); font-weight: 550; }
  .item-detail-fields dd { margin: 0; overflow-wrap: anywhere; }
  .item-detail-section h3 { margin: 0 0 .375rem; font-size: .875rem; font-weight: 550; color: rgb(var(--color-secondary)); }
  .item-detail-source a { display: inline-flex; align-items: center; gap: .3rem; color: rgb(var(--color-accent)); }
  .item-detail-muted, .item-detail-text { margin: 0; color: rgb(var(--color-muted)); font-size: .875rem; white-space: pre-wrap; }
  .item-detail-note {
    width: 100%; padding: .5rem .75rem; border-radius: .625rem; border: 1px solid rgb(var(--color-control-border));
    background: rgb(var(--color-surface)); color: inherit; font: inherit; resize: vertical;
  }
  .item-detail-note-actions { display: flex; justify-content: flex-end; margin-top: .5rem; }
  .item-detail-history { display: flex; flex-direction: column; gap: .5rem; margin: 0; padding: 0; list-style: none; font-size: .875rem; }
  .item-detail-history li { display: grid; grid-template-columns: auto 1fr; gap: .75rem; }
  .item-detail-history .when { color: rgb(var(--color-muted)); font-variant-numeric: tabular-nums; }
</style>
