<script lang="ts">
  /**
   * One actionable item: leading done control (square for a decision), title, a meta line
   * (kind, due, source, attached work) and the gestures the row declares. Presentation only:
   * the owner runs the actions. Usable outside Rich; colours fall back to the app tokens.
   *
   * Touch: swipe right = done, swipe left = snooze, long-press = menu. With reduced motion a
   * swipe opens the menu instead and nothing slides. Pointer: hover or focus shows the actions.
   */
  import Check from 'lucide-svelte/icons/check';
  import Clock from 'lucide-svelte/icons/clock';
  import Pencil from 'lucide-svelte/icons/pencil';
  import MessageCircle from 'lucide-svelte/icons/message-circle';
  import Ellipsis from 'lucide-svelte/icons/ellipsis';
  import ExternalLink from 'lucide-svelte/icons/external-link';
  import Mail from 'lucide-svelte/icons/mail';
  import CalendarDays from 'lucide-svelte/icons/calendar-days';
  import GitPullRequest from 'lucide-svelte/icons/git-pull-request';
  import Link from 'lucide-svelte/icons/link';
  import type { Snippet } from 'svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import RichKindIcon from '$lib/components/rich/RichKindIcon.svelte';
  import { namedIcon } from '$lib/components/rich/rich-icons';
  import { rowSwipe, type RowSwipeParams } from './row-swipe';
  import type { ItemCopy } from '$lib/items/copy';
  import type { ItemSlotName, ItemView } from '$lib/items/types';

  let {
    item, copy, focused = false, active = false, onaction, onopen, onmenu, onfocusrow, work,
  }: {
    item: ItemView;
    copy: ItemCopy;
    /** The roving tab stop of its list. */
    focused?: boolean;
    /** Shown as the list's current row (keyboard selection). */
    active?: boolean;
    /** Run a gesture; `anchor` positions a follow-up menu, `choice` is a decision option. */
    onaction: (slot: ItemSlotName, anchor: HTMLElement, choice?: string) => void;
    onopen: () => void;
    onmenu: (anchor: HTMLElement) => void;
    onfocusrow?: () => void;
    /** Draws attached work items; without it the row shows a neutral count. */
    work?: Snippet<[string[]]>;
  } = $props();

  const has = (slot: ItemSlotName) => item.slots.includes(slot);
  const SOURCE_ICONS: Record<string, typeof Mail> = { mail: Mail, email: Mail, event: CalendarDays, calendar: CalendarDays, pr: GitPullRequest, pull_request: GitPullRequest };
  const SourceIcon = $derived(SOURCE_ICONS[item.source?.kind ?? ''] ?? Link);
  const KindIcon = $derived(namedIcon(item.kind?.icon));
  const decision = $derived(item.options.length > 0);
  const menuSlots = $derived(item.slots.filter((slot) => slot !== 'decide'));

  let root = $state<HTMLElement>();
  let offset = $state(0);
  let lifted = $state(false);
  let settling = $state(false);

  // The touch gestures are the shared row-swipe layer (right = done, left = snooze, long-press = menu).
  const swipe = (): RowSwipeParams => ({
    canRight: () => has('done'),
    canLeft: () => has('snooze'),
    hasMenu: () => menuSlots.length > 0,
    onOffset: (value) => { offset = value; },
    onSettle: () => { settling = true; setTimeout(() => { settling = false; }, 180); },
    onCommit: (direction, anchor) => onaction(direction === 'right' ? 'done' : 'snooze', anchor),
    onMenu: (anchor) => onmenu(anchor),
    onLift: () => { lifted = true; },
  });
  // The lift ends when the menu took focus away from the row.
  $effect(() => { if (!active && lifted) lifted = false; });

  function bodyClick(event: MouseEvent) {
    if ((event.target as Element).closest('a, [data-item-control]')) return;
    onopen();
  }
  function contextmenu(event: MouseEvent) {
    if (!root || (event.target as Element).closest('a, input, textarea')) return;
    event.preventDefault();
    // A touch long-press also raises contextmenu on Android; the press timer already opened the menu.
    if (lifted) return;
    lifted = true;
    onmenu(root);
  }
  function act(slot: ItemSlotName) {
    return (event: MouseEvent) => onaction(slot, event.currentTarget as HTMLElement);
  }
</script>

<div class="item-row-shell" class:swiping={offset !== 0} data-item-swipe={offset > 0 ? 'done' : offset < 0 ? 'snooze' : null}>
  {#if offset > 0}<div class="item-under done" aria-hidden="true"><Check size={18} />{copy.done}</div>{/if}
  {#if offset < 0}<div class="item-under snooze" aria-hidden="true">{copy.snooze}<Clock size={18} /></div>{/if}
  <div bind:this={root} class="item-row" class:active class:lifted class:settling role="option" aria-selected={active}
    tabindex={focused ? 0 : -1} data-item-key={item.key} data-item-row
    style:transform={offset ? `translateX(${offset}px)` : null}
    use:rowSwipe={swipe()}
    onfocus={onfocusrow} oncontextmenu={contextmenu} onclick={bodyClick}
    onkeydown={(event) => { if ((event.key === 'Enter' || event.key === ' ') && event.target === root) { event.preventDefault(); onopen(); } }}>
    {#if has('done')}
      <Button variant="ghost" size="icon-mobile" class="item-check-hit" data-item-control aria-label={`${copy.done}: ${item.title}`} tabindex={-1} onclick={act('done')}>
        <span class="item-check" class:square={decision} aria-hidden="true"><Check size={14} strokeWidth={3} /></span>
      </Button>
    {:else}
      <span class="item-check-hit static" aria-hidden="true"><span class="item-check" class:square={decision}></span></span>
    {/if}
    <div class="item-body">
      <div class="item-title">{item.title}</div>
      {#if item.kind || item.due || item.source || item.work.length}
        <div class="item-meta">
          {#if item.kind}
            <span class="item-kind" style:--kind-hue={item.kind.hue ? `rgb(var(--chart-hue-${item.kind.hue}))` : null}>
              {#if KindIcon}<KindIcon size={14} aria-hidden="true" />{/if}{item.kind.label}
            </span>
          {/if}
          {#if item.due}<span class="item-due {item.due.tone}"><Clock size={14} aria-hidden="true" />{item.due.text}</span>{/if}
          {#if item.source}
            {#if item.source.url}
              <a class="item-source" href={item.source.url} target="_blank" rel="noopener noreferrer" data-item-control><SourceIcon size={14} aria-hidden="true" />{item.source.label}</a>
            {:else}<span class="item-source"><SourceIcon size={14} aria-hidden="true" />{item.source.label}</span>{/if}
          {/if}
          {#if item.work.length}
            {#if work}{@render work(item.work)}{:else}<span class="item-work" data-work-items={item.work.join(' ')}>{copy.work} · {item.work.length}</span>{/if}
          {/if}
        </div>
      {/if}
      {#if decision && has('decide')}
        <div class="item-options" data-item-control>
          {#each item.options as option, index (option)}
            <Button variant={index === 0 ? 'primary' : 'secondary'} size="sm" class="item-option" tabindex={-1}
              onclick={(event) => onaction('decide', event.currentTarget as HTMLElement, option)}>{option}</Button>
          {/each}
          <Button variant="ghost" size="sm" class="item-option" tabindex={-1} onclick={act('decide')}><Pencil size={14} aria-hidden="true" />{copy.otherChoice}</Button>
        </div>
      {/if}
    </div>
    <div class="item-trail" data-item-control>
      <span class="item-hover">
        {#if has('snooze')}<Button variant="ghost" size="icon" tabindex={-1} title={`${copy.snooze} (s)`} aria-label={copy.snooze} onclick={act('snooze')}><Clock size={17} /></Button>{/if}
        {#if has('edit')}<Button variant="ghost" size="icon" tabindex={-1} title={`${copy.edit} (e)`} aria-label={copy.edit} onclick={act('edit')}><Pencil size={17} /></Button>{/if}
        {#if has('ask')}<Button variant="ghost" size="icon" tabindex={-1} title={`${copy.ask} (a)`} aria-label={copy.ask} onclick={act('ask')}><MessageCircle size={17} /></Button>{/if}
        {#if has('open') && item.source?.url}<Button variant="ghost" size="icon" tabindex={-1} title={copy.open} aria-label={copy.open} onclick={act('open')}><ExternalLink size={17} /></Button>{/if}
      </span>
      {#if menuSlots.length}
        <Button variant="ghost" size="icon-mobile" class="item-more" tabindex={-1} aria-label={`${copy.more}: ${item.title}`} aria-haspopup="menu"
          onclick={(event) => onmenu(event.currentTarget as HTMLElement)}><Ellipsis size={18} /></Button>
      {/if}
    </div>
  </div>
</div>

<style>
  .item-row-shell {
    --item-surface: var(--rich-surface-solid, rgb(var(--color-surface)));
    --item-text: var(--rich-text, rgb(var(--color-foreground)));
    --item-muted: var(--rich-muted, rgb(var(--color-muted)));
    --item-line: var(--rich-line, rgb(var(--color-separator)));
    --item-accent: var(--rich-accent, rgb(var(--color-accent)));
    --item-success: var(--rich-tone-success-accent, rgb(var(--color-success)));
    --item-warning: var(--rich-tone-warning-fg, rgb(var(--color-warning)));
    --item-danger: var(--rich-tone-danger-fg, rgb(var(--color-danger)));
    position: relative;
    overflow: hidden;
    border-top: 1px solid var(--item-line);
  }
  .item-row-shell:first-child { border-top: 0; }
  .item-under {
    position: absolute; inset: 0; display: flex; align-items: center; gap: .5rem; padding: 0 1.25rem;
    font-weight: 700; font-size: .875rem; color: var(--item-surface);
  }
  .item-under.done { background: var(--item-success); }
  .item-under.snooze { justify-content: flex-end; background: var(--item-warning); }
  .item-row {
    position: relative; display: flex; align-items: flex-start; gap: .5rem; min-height: 3.5rem;
    padding: .375rem .25rem .375rem .25rem; background: var(--item-surface); color: var(--item-text);
    cursor: pointer; touch-action: pan-y; -webkit-touch-callout: none; outline: none;
    font-family: var(--rich-font-sans, inherit);
  }
  .item-row.settling { transition: transform 180ms ease-out; }
  .item-row.lifted { transform: scale(.98); border-radius: .75rem; box-shadow: var(--rich-shadow, var(--shadow-overlay)); transition: transform 120ms ease-out; }
  .item-row.active { background: color-mix(in srgb, var(--item-text) 5%, var(--item-surface)); }
  .item-row.active::before, .item-row:focus-visible::before {
    content: ''; position: absolute; left: 0; top: .5rem; bottom: .5rem; width: 3px; border-radius: 3px; background: var(--item-accent);
  }
  .item-row-shell :global(.item-check-hit) { flex: none; display: inline-grid; place-items: center; width: 44px; height: 44px; padding: 0; }
  .item-check-hit.static { cursor: default; }
  /* Pixels, not rem: the app's root font is 14px and a touch target is 44 CSS pixels. */
  .item-trail :global(.item-more) { width: 44px; height: 44px; }
  .item-check {
    display: grid; place-items: center; width: 1.375rem; height: 1.375rem; border-radius: 50%;
    border: 2px solid color-mix(in srgb, var(--item-muted) 70%, transparent); color: transparent; transition: background 120ms, color 120ms;
  }
  .item-check.square { border-radius: .4rem; }
  .item-row-shell :global(.item-check-hit:hover .item-check) { border-color: var(--item-success); color: var(--item-success); }
  .item-body { flex: 1; min-width: 0; padding: .55rem 0; }
  .item-title { font-size: .9375rem; line-height: 1.35; font-weight: 550; overflow-wrap: anywhere; }
  .item-meta { display: flex; flex-wrap: wrap; align-items: center; gap: .25rem .625rem; margin-top: .2rem; color: var(--item-muted); font-size: .8125rem; }
  .item-meta > * { display: inline-flex; align-items: center; gap: .25rem; min-width: 0; }
  .item-kind { color: var(--kind-hue, var(--item-muted)); }
  .item-due.late { color: var(--item-danger); font-weight: 600; }
  .item-due.today { color: var(--item-warning); font-weight: 600; }
  .item-source { color: inherit; text-decoration: none; max-width: 16rem; }
  a.item-source:hover { text-decoration: underline; }
  .item-work { padding: .1rem .5rem; border-radius: 999px; background: color-mix(in srgb, var(--item-text) 7%, transparent); font-weight: 600; }
  .item-options { display: flex; flex-wrap: wrap; gap: .375rem; margin-top: .5rem; }
  .item-options :global(.item-option) { gap: .3rem; }
  @media (pointer: coarse) {
    .item-options :global(.item-option) { min-height: 44px; }
    .item-row { -webkit-user-select: none; user-select: none; }
  }
  .item-trail { flex: none; display: flex; align-items: center; align-self: center; }
  .item-hover { display: none; }
  @media (hover: hover) and (pointer: fine) {
    .item-row:hover .item-hover, .item-row.active .item-hover, .item-row:focus-within .item-hover { display: inline-flex; }
  }
  @media (prefers-reduced-motion: reduce) {
    .item-row.settling, .item-row.lifted { transition: none; }
    .item-row.lifted { transform: none; }
  }
</style>
