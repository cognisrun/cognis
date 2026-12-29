<script lang="ts">
  /**
   * One actionable item: leading done control (square for a decision), title, a meta line
   * (kind, due, source, attached work) and the gestures the row declares. Presentation only:
   * the owner runs the actions. Usable outside Rich; colours fall back to the app tokens.
   *
   * Touch: swipe right = done, swipe left = snooze, long-press = menu, or select the row in a list
   * that selects. A row that can be moved also lifts on the long press: moving the finger on drags it
   * (and closes the menu). While rows are selected a tap toggles the row and nothing swipes. With reduced
   * motion a swipe opens the menu instead and nothing slides. Pointer: hover or focus shows the
   * actions; a row that can be moved drags from anywhere once the pointer moves (the grip shows it).
   *
   * `compact` is the card of a board column: the title wraps under the done control in the same line,
   * the more control sits small at the top right, and everything else flows at the card's width. The
   * dismiss × is not drawn; it stays in the menu (⋯, the context menu, long press). Its verbs show over the
   * card's last line on hover or keyboard focus and are in the menu too; one whose work goes on or waits for
   * the reader always shows.
   */
  import Check from 'lucide-svelte/icons/check';
  import ChevronRight from 'lucide-svelte/icons/chevron-right';
  import Clock from 'lucide-svelte/icons/clock';
  import Pencil from 'lucide-svelte/icons/pencil';
  import MessageCircle from 'lucide-svelte/icons/message-circle';
  import Ellipsis from 'lucide-svelte/icons/ellipsis';
  import X from 'lucide-svelte/icons/x';
  import ExternalLink from 'lucide-svelte/icons/external-link';
  import BookmarkCheck from 'lucide-svelte/icons/bookmark-check';
  import RotateCcw from 'lucide-svelte/icons/rotate-ccw';
  import Mail from 'lucide-svelte/icons/mail';
  import CalendarDays from 'lucide-svelte/icons/calendar-days';
  import GitPullRequest from 'lucide-svelte/icons/git-pull-request';
  import Link from 'lucide-svelte/icons/link';
  import Play from 'lucide-svelte/icons/play';
  import CalendarCheck from 'lucide-svelte/icons/calendar-check';
  import GripVertical from 'lucide-svelte/icons/grip-vertical';
  import LoaderCircle from 'lucide-svelte/icons/loader-circle';
  import type { Snippet } from 'svelte';
  import OwnerChip from './OwnerChip.svelte';
  import PriorityGlyph from './PriorityGlyph.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import RichKindIcon from '$lib/components/rich/RichKindIcon.svelte';
  import { namedIcon } from '$lib/components/rich/rich-icons';
  import { rowSwipe, type RowSwipeParams } from './row-swipe';
  import type { ItemCopy } from '$lib/items/copy';
  import type { ItemSlotName, ItemView } from '$lib/items/types';

  let {
    item, copy, focused = false, active = false, onaction, onopen, onmenu, onfocusrow, onwork, work,
    selecting = false, selected = false, onselect, ondrag, inlineVerbs = 0, compact = false, reading = false,
    opens = false, doneLabel,
  }: {
    /** The row is a finished thing to read: a tap anywhere opens it, a chevron says so, and its done gesture is
        a button with its name, since a circle would read as "finish this". */
    opens?: boolean;
    /** The list's own name for `done`. */
    doneLabel?: string;
    /** A sentence to read: nothing before it, its badge and an agent holder at its end. */
    reading?: boolean;
    /** A card in a board column: see above. */
    compact?: boolean;
    /** The row's first N verbs show as buttons that start that verb. */
    inlineVerbs?: number;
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
    /** Start agent work on this row (the play button); absent when the viewer cannot. */
    onwork?: (anchor: HTMLElement, verb?: string | null) => void;
    /** Draws attached work items; without it the row shows a neutral count. */
    work?: Snippet<[string[]]>;
    /** Rows are being selected: the leading control and a tap toggle this row. */
    selecting?: boolean;
    selected?: boolean;
    /** Toggle this row's selection; absent when the list does not select. */
    onselect?: () => void;
    /** Start dragging the row with this pointer; absent when the row cannot be moved. */
    ondrag?: (event: PointerEvent) => void;
  } = $props();

  const doneName = $derived(doneLabel ?? copy.done);
  const has = (slot: ItemSlotName) => item.slots.includes(slot);
  const SOURCE_ICONS: Record<string, typeof Mail> = { mail: Mail, email: Mail, event: CalendarDays, calendar: CalendarDays, pr: GitPullRequest, pull_request: GitPullRequest };
  // A declared source icon wins; then the source kind's; a declared one that is unknown shows the initial.
  const SourceIcon = $derived(item.source?.icon ? namedIcon(item.source.icon) : item.source?.image ? undefined : SOURCE_ICONS[item.source?.kind ?? ''] ?? Link);
  const sourceInitial = $derived((item.source?.label ?? '').trim().charAt(0).toUpperCase());
  const KindIcon = $derived(namedIcon(item.kind?.icon));
  const kindHue = $derived(item.kind?.hue ? `rgb(var(--chart-hue-${item.kind.hue}))` : null);
  const decision = $derived(item.options.length > 0);
  const menuSlots = $derived(item.slots.filter((slot) => slot !== 'decide'));
  const leadImage = $derived(!(selecting && onselect) && item.source?.lead ? item.source.image : '');
  const shownVerbs = $derived(onwork ? item.verbs.filter((verb) => !verb.request).slice(0, inlineVerbs) : []);
  // Agent work is going on this row: no verb starts or follows up a second run until it is terminal.
  const verbStates = $derived(item.verbStates ?? {});
  const verbsBusy = $derived(Object.values(verbStates).some((state) => state.phase === 'busy'));
  const standingVerbs = $derived(compact ? shownVerbs.filter((verb) => verbStates[verb.id]) : shownVerbs);
  // While work goes on nothing else can start, so nothing else is offered.
  const hoverVerbs = $derived(compact && !verbsBusy ? shownVerbs.filter((verb) => !verbStates[verb.id]) : []);

  let root = $state<HTMLElement>();
  let offset = $state(0);
  let lifted = $state(false);
  let settling = $state(false);

  // The touch gestures are the shared row-swipe layer (right = done, left = snooze, long-press = menu).
  const swipe = (): RowSwipeParams => ({
    canRight: () => !selecting && has('done'),
    canLeft: () => !selecting && has('snooze'),
    hasMenu: () => !selecting && (menuSlots.length > 0 || !!ondrag),
    onOffset: (value) => { offset = value; },
    onSettle: () => { settling = true; setTimeout(() => { settling = false; }, 180); },
    onCommit: (direction, anchor) => onaction(direction === 'right' ? 'done' : 'snooze', anchor),
    onMenu: (anchor) => onmenu(anchor),
    onPress: onselect ? () => onselect() : undefined,
    onLift: () => { lifted = !onselect; },
    // Read before the press selects: a press that adds to a selection never drags it away.
    canDrag: () => !selecting && !!ondrag,
    onDragStart: (event) => { lifted = false; ondrag?.(event); },
  });
  // A mouse or pen drags the row once it moved a few pixels with the button down; a click stays a click.
  const DRAG_SLOP = 6;
  function pointerdown(event: PointerEvent) {
    if (!ondrag || selecting || event.pointerType === 'touch' || event.button !== 0) return;
    const grip = (event.target as Element).closest('[data-item-grip]');
    if (!grip && (event.target as Element).closest('a, input, textarea, [data-item-control]')) return;
    if (grip) { event.preventDefault(); ondrag(event); return; }
    const from = { x: event.clientX, y: event.clientY };
    const move = (next: PointerEvent) => {
      if (next.pointerId !== event.pointerId) return;
      if (Math.hypot(next.clientX - from.x, next.clientY - from.y) < DRAG_SLOP) return;
      stop();
      ondrag?.(next);
    };
    const stop = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', stop);
      window.removeEventListener('pointercancel', stop);
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', stop);
    window.addEventListener('pointercancel', stop);
  }
  // The lift ends when the menu took focus away from the row.
  $effect(() => { if (!active && lifted) lifted = false; });

  function bodyClick(event: MouseEvent) {
    if ((event.target as Element).closest('a, [data-item-control]')) return;
    if (selecting && onselect) { onselect(); return; }
    onopen();
  }
  function contextmenu(event: MouseEvent) {
    if (!root || (event.target as Element).closest('a, input, textarea')) return;
    event.preventDefault();
    // Android raises contextmenu for a long press too; the press itself opens the menu or selects the row.
    if (lifted || (event as PointerEvent).pointerType === 'touch') return;
    lifted = true;
    onmenu(root);
  }
  function act(slot: ItemSlotName) {
    return (event: MouseEvent) => onaction(slot, event.currentTarget as HTMLElement);
  }
</script>

{#snippet lead()}
  {#if selecting && onselect}
    <Button variant="ghost" size="icon-mobile" class="item-check-hit" data-item-control data-item-select aria-label={copy.selectRow(item.title)}
      aria-pressed={selected} tabindex={-1} onclick={onselect}>
      <span class="item-select" class:on={selected} aria-hidden="true">{#if selected}<Check size={14} strokeWidth={3} />{/if}</span>
    </Button>
  {:else if has('done') && !opens}
    <Button variant="ghost" size="icon-mobile" class="item-check-hit" data-item-control aria-label={`${doneName}: ${item.title}`} tabindex={-1} onclick={act('done')}>
      <span class="item-check" class:square={decision} aria-hidden="true"><Check size={14} strokeWidth={3} /></span>
    </Button>
  {:else if leadImage}
    <!-- A list of sources or people leads with each one's picture. -->
    <span class="item-check-hit static" aria-hidden="true"><img class="item-lead-image" src={leadImage} alt="" width="28" height="28" loading="lazy" referrerpolicy="no-referrer" /></span>
  {:else if item.source?.lead}
    <span class="item-check-hit static" aria-hidden="true"><span class="item-lead-tile">{#if SourceIcon}<SourceIcon size={16} />{:else}{item.title.trim().charAt(0).toUpperCase()}{/if}</span></span>
  {:else if !opens}
    <span class="item-check-hit static" aria-hidden="true"><span class="item-check" class:square={decision}></span></span>
  {/if}
{/snippet}

{#snippet verbButton(verb: ItemView['verbs'][number])}
  {@const phase = verbStates[verb.id]?.phase}
  <Button variant="secondary" size="sm" class="item-option" tabindex={-1} data-item-verb={verb.id}
    disabled={verbsBusy} aria-busy={phase === 'busy' ? 'true' : undefined} data-verb-phase={phase}
    aria-label={`${phase === 'busy' ? copy.verbRunning(verb.label) : verb.label}: ${item.title}`}
    onclick={() => { if (root && !verbsBusy) onwork?.(root, verb.id); }}>
    {#if phase === 'busy'}<LoaderCircle size={14} class="animate-spin motion-reduce:animate-none" aria-hidden="true" />{/if}
    {phase === 'followup' ? copy.followUp : verb.label}
  </Button>
{/snippet}

<div class="item-row-shell" class:compact class:reading class:swiping={offset !== 0} style:--trail-count={compact ? (onwork && !shownVerbs.length ? 1 : 0) + (menuSlots.length || ondrag ? 1 : 0) : null} data-item-swipe={offset > 0 ? 'done' : offset < 0 ? 'snooze' : null}>
  {#if offset > 0}<div class="item-under done" aria-hidden="true"><Check size={18} />{doneName}</div>{/if}
  {#if offset < 0}<div class="item-under snooze" aria-hidden="true">{copy.snooze}<Clock size={18} /></div>{/if}
  <div bind:this={root} class="item-row" class:active class:lifted class:settling class:selected role="option"
    aria-selected={onselect ? selected : active} aria-current={onselect && active ? 'true' : undefined}
    tabindex={focused ? 0 : -1} data-item-key={item.key} data-item-row data-selected={selected || null}
    style:transform={offset ? `translateX(${offset}px)` : null}
    use:rowSwipe={swipe()}
    onfocus={onfocusrow} oncontextmenu={contextmenu} onclick={bodyClick} onpointerdown={pointerdown}
    onkeydown={(event) => { if ((event.key === 'Enter' || event.key === ' ') && event.target === root) { event.preventDefault(); onopen(); } }}>
    {#if ondrag}
      <span class="item-grip" data-item-control data-item-grip aria-hidden="true" title={copy.reorder}><GripVertical size={16} /></span>
    {/if}
    {#if !compact && !reading}{@render lead()}{/if}
    <div class="item-body" class:muted={item.muted}>
      <div class="item-head">
        {#if compact}{@render lead()}{/if}
        {#if item.priority || has('priority')}<PriorityGlyph priority={item.priority} label={item.priority ? `${copy.priority}: ${copy.priorities[item.priority]}` : copy.noPriority} />{/if}
        {#if item.kind && KindIcon}
          <span class="item-kind-icon" style:--kind-hue={kindHue} title={item.kind.label}><KindIcon size={16} aria-label={item.kind.label} /></span>
        {/if}
        <div class="item-title">{item.title}</div>
      </div>
      {#if item.note}<div class="item-note">{item.note}</div>{/if}
      {#if reading ? item.source : item.badge || item.kind || item.due || item.source || item.work.length || item.holder?.name}
        <div class="item-meta">
          {#if item.badge}<span class="item-badge">{item.badge}</span>
          {:else if item.kind}
            <span class="item-kind" style:--kind-hue={kindHue}>
              {#if KindIcon}<KindIcon size={14} aria-hidden="true" />{/if}{item.kind.label}
            </span>
          {/if}
          {#if item.source}
            {#snippet mark()}
              {#if leadImage || (item.source?.lead && !selecting)}<!-- already the row's leading picture -->
              {:else if item.source?.image}<img class="item-source-image" src={item.source.image} alt="" width="14" height="14" loading="lazy" referrerpolicy="no-referrer" />
              {:else if SourceIcon}<SourceIcon size={14} aria-hidden="true" />
              {:else}<span class="item-source-initial" aria-hidden="true">{sourceInitial}</span>{/if}
            {/snippet}
            {#if item.source.url && !opens}
              <a class="item-source" href={item.source.url} target="_blank" rel="noopener noreferrer" data-item-control title={compact ? item.source.label : undefined}>{@render mark()}{item.source.label}</a>
            {:else}<span class="item-source" title={compact ? item.source.label : undefined}>{@render mark()}{item.source.label}</span>{/if}
          {/if}
          {#if item.holder}<OwnerChip holder={item.holder} {copy} />{/if}
          {#if item.due}<span class="item-due {item.due.tone}"><Clock size={14} aria-hidden="true" />{item.due.text}</span>{/if}
          {#if item.work.length}
            {#if work}{@render work(item.work)}{:else}<span class="item-work" data-work-items={item.work.join(' ')}>{copy.work} · {item.work.length}</span>{/if}
          {/if}
        </div>
      {/if}
      {#if standingVerbs.length && !selecting}
        <div class="item-options" data-item-control>{#each standingVerbs as verb (verb.id)}{@render verbButton(verb)}{/each}</div>
      {/if}
      {#if hoverVerbs.length && !selecting}
        <div class="item-verbs" data-item-control>{#each hoverVerbs as verb (verb.id)}{@render verbButton(verb)}{/each}</div>
      {/if}
      {#if opens && has('done') && !selecting}
        <div class="item-options" data-item-control>
          <Button variant="secondary" size="sm" class="item-option" tabindex={-1} data-item-done aria-label={`${doneName}: ${item.title}`} onclick={act('done')}><Check size={14} aria-hidden="true" />{doneName}</Button>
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
    {#if reading}
      <span class="item-facts">{#if item.holder?.name}<OwnerChip holder={item.holder} {copy} />{/if}{item.badge}<ChevronRight size={16} aria-hidden="true" /></span>
    {:else}
    <div class="item-trail" data-item-control>
      <span class="item-hover">
        {#if has('snooze')}<Button variant="ghost" size="icon" tabindex={-1} title={`${copy.snooze} (s)`} aria-label={copy.snooze} onclick={act('snooze')}><Clock size={17} /></Button>{/if}
        {#if has('track')}<Button variant="ghost" size="icon" tabindex={-1} title={copy.track} aria-label={copy.track} onclick={act('track')}><BookmarkCheck size={17} /></Button>{/if}
        {#if has('reopen')}<Button variant="ghost" size="icon" tabindex={-1} title={copy.reopen} aria-label={copy.reopen} onclick={act('reopen')}><RotateCcw size={17} /></Button>{/if}
        {#if has('plan')}<Button variant="ghost" size="icon" tabindex={-1} title={`${copy.plan} (t, w)`} aria-label={copy.plan} onclick={act('plan')}><CalendarCheck size={17} /></Button>{/if}
        {#if has('edit')}<Button variant="ghost" size="icon" tabindex={-1} title={copy.edit} aria-label={copy.edit} onclick={act('edit')}><Pencil size={17} /></Button>{/if}
        {#if has('ask')}<Button variant="ghost" size="icon" tabindex={-1} title={`${copy.ask} (a)`} aria-label={copy.ask} onclick={act('ask')}><MessageCircle size={17} /></Button>{/if}
        {#if has('open') && item.source?.url}<Button variant="ghost" size="icon" tabindex={-1} title={copy.open} aria-label={copy.open} onclick={act('open')}><ExternalLink size={17} /></Button>{/if}
      </span>
      {#if onwork && !shownVerbs.length}
        <Button variant="ghost" size="icon-mobile" class="item-start" tabindex={-1} title={`${copy.startWork} (d)`}
          aria-label={copy.startWorkOn(item.title)} aria-haspopup="dialog" data-item-start disabled={verbsBusy}
          onclick={() => { if (root && !verbsBusy) onwork(root); }}><Play size={17} /></Button>
      {/if}
      <!-- A row that can only be moved still has a visible way to do it: Move to… in this menu. -->
      {#if menuSlots.length || ondrag}
        <Button variant="ghost" size="icon-mobile" class="item-more" tabindex={-1} aria-label={`${copy.more}: ${item.title}`} aria-haspopup="menu"
          onclick={(event) => onmenu(event.currentTarget as HTMLElement)}><Ellipsis size={18} /></Button>
      {/if}
      <!-- Dismissing the row is the last control, pinned to the right edge (DESIGN.md). -->
      {#if has('drop') && !selecting && !compact}
        <Button variant="ghost" size="icon-mobile" class="item-dismiss" tabindex={-1} title={copy.drop}
          aria-label={`${copy.drop}: ${item.title}`} data-item-dismiss onclick={act('drop')}><X size={18} /></Button>
      {/if}
    </div>
    {#if opens}<span class="item-opens" aria-hidden="true"><ChevronRight size={18} /></span>{/if}
    {/if}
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
  .item-trail :global(.item-more), .item-trail :global(.item-start), .item-trail :global(.item-dismiss) { width: 44px; height: 44px; }
  .item-trail :global(.item-dismiss) { color: var(--item-muted); }
  /* Always there (a phone has no hover), quiet until the row is in play. */
  .item-trail :global(.item-start) { color: var(--item-muted); }
  .item-row:hover .item-trail :global(.item-start), .item-row.active .item-trail :global(.item-start),
  .item-row:focus-within .item-trail :global(.item-start) { color: var(--item-accent); }
  .item-check {
    display: grid; place-items: center; width: 1.375rem; height: 1.375rem; border-radius: 50%;
    border: 2px solid color-mix(in srgb, var(--item-muted) 70%, transparent); color: transparent; transition: background 120ms, color 120ms;
  }
  .item-check.square { border-radius: .4rem; }
  .item-select {
    display: grid; place-items: center; width: 1.375rem; height: 1.375rem; border-radius: 50%;
    border: 2px solid color-mix(in srgb, var(--item-muted) 70%, transparent); color: rgb(var(--color-on-accent));
  }
  .item-select.on { border-color: var(--item-accent); background: var(--item-accent); }
  .item-row.selected { background: color-mix(in srgb, var(--item-accent) 10%, var(--item-surface)); }
  .item-grip {
    position: absolute; left: 0; top: 0; bottom: 0; display: none; align-items: center; width: .875rem;
    color: var(--item-muted); cursor: grab; touch-action: none;
  }
  @media (hover: hover) and (pointer: fine) {
    .item-row:hover .item-grip, .item-row.active .item-grip { display: flex; }
  }
  /* The row stays in place, quiet, while its lifted copy follows the pointer. */
  .item-row-shell :global(.item-row[data-item-dragging]) { opacity: .35; }
  :global(html[data-item-dragging]), :global(html[data-item-dragging] *) { cursor: grabbing !important; user-select: none; -webkit-user-select: none; }
  .item-row-shell :global(.item-check-hit:hover .item-check) { border-color: var(--item-success); color: var(--item-success); }
  .item-body { flex: 1; min-width: 0; padding: .55rem 0; }
  .item-body.muted { opacity: .6; }
  .reading { --item-surface: transparent; }
  .reading .item-row { min-height: 44px; padding-inline: 0; }
  .reading .item-row.active::before { content: none; }
  .reading .item-title { max-width: 62ch; font-size: 1.0625rem; line-height: 1.5; font-weight: 400; }
  .reading .item-source { max-width: 62ch; }
  .item-facts { display: inline-flex; flex: none; align-items: center; gap: .25rem; min-height: 1.6rem; padding-block: .55rem; color: var(--item-muted); font-size: .8125rem; font-variant-numeric: tabular-nums; }
  @media (max-width: 639.98px) { .item-facts :global(.owner-name) { display: none; } }
  .item-head { display: flex; align-items: flex-start; gap: .375rem; }
  .item-head > :global(.priority-glyph) { margin-top: .19rem; }
  .item-kind-icon { display: inline-flex; flex: none; margin-top: .1rem; color: var(--kind-hue, var(--item-muted)); }
  .item-title { flex: 1; min-width: 0; font-size: .9375rem; line-height: 1.35; font-weight: 550; overflow-wrap: anywhere;
    display: -webkit-box; -webkit-line-clamp: 2; line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .item-badge { color: var(--item-text); font-weight: 600; }
  /* A service's own mark is drawn for a light ground: it sits on a white tile in every theme. */
  .item-source-image, .item-lead-image { background: white; object-fit: contain; box-shadow: 0 0 0 1px var(--item-line); }
  .item-source-image { width: 16px; height: 16px; padding: 1px; border-radius: 4px; }
  .item-lead-image { width: 28px; height: 28px; padding: 3px; border-radius: 7px; }
  .item-lead-tile {
    display: grid; place-items: center; width: 28px; height: 28px; border-radius: 7px; font-size: .8125rem; font-weight: 700;
    background: color-mix(in srgb, var(--item-text) 9%, transparent); color: var(--item-text);
  }
  .item-source-initial {
    display: inline-grid; place-items: center; width: 14px; height: 14px; border-radius: 50%;
    background: color-mix(in srgb, var(--item-text) 12%, transparent); color: var(--item-text); font-size: .5625rem; font-weight: 700;
  }
  .item-note { margin-top: .125rem; font-size: .875rem; line-height: 1.35; color: var(--item-text); opacity: .85; overflow-wrap: anywhere; }
  .item-meta { display: flex; flex-wrap: wrap; align-items: center; gap: .25rem .625rem; margin-top: .2rem; color: var(--item-muted); font-size: .8125rem; }
  .item-meta > * { display: inline-flex; align-items: center; gap: .25rem; min-width: 0; }
  /* The hue alone is too light for small text on a light surface. */
  .item-kind { color: color-mix(in srgb, var(--kind-hue, var(--item-muted)) 60%, var(--item-text)); }
  .item-due.late { color: var(--item-danger); font-weight: 600; }
  .item-due.today { color: var(--item-warning); font-weight: 600; }
  .item-source { color: inherit; text-decoration: none; max-width: 16rem; }
  a.item-source:hover { text-decoration: underline; }
  .item-work { padding: .1rem .5rem; border-radius: 999px; background: color-mix(in srgb, var(--item-text) 7%, transparent); font-weight: 600; }
  .item-opens { align-self: center; flex: none; display: inline-flex; padding-right: .375rem; color: var(--item-muted); }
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
  /* A card in a board column: one column of content at the card's full width. */
  .compact .item-row { min-height: 0; padding: .5rem .625rem; }
  .compact .item-body { padding: 0; }
  .compact .item-head { padding-right: calc(var(--trail-count, 0) * 1.75rem); }
  .compact .item-head :global(.item-check-hit) { width: 1.5rem; height: 1.5rem; margin: -.0625rem 0; }
  .compact .item-title { -webkit-line-clamp: 3; line-clamp: 3; }
  /* One line with an ellipsis (the full label is its title): block, so the text overflow applies. */
  .compact .item-source { display: block; max-width: 100%; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .compact .item-source :global(svg), .compact .item-source :global(img), .compact .item-source :global(.item-source-initial) { display: inline-block; vertical-align: -.2em; margin-right: .25rem; }
  .compact .item-meta :global(.owner-chip) { max-width: 100%; }
  .compact .item-trail { position: absolute; top: .25rem; right: .25rem; align-self: auto; }
  .compact .item-hover { display: none !important; }
  .compact .item-trail :global(.item-more), .compact .item-trail :global(.item-start) { width: 1.75rem; height: 1.75rem; }
  .compact .item-grip { display: none !important; }
  .compact .item-options { margin-top: .375rem; gap: .25rem; }
  /* Over the last line, so a card keeps its height when the pointer or the focus comes. */
  .item-verbs { position: absolute; right: .375rem; bottom: .3rem; display: flex; gap: .25rem; padding-left: 1.5rem;
    background: linear-gradient(to right, transparent, var(--item-surface) 1.25rem); opacity: 0; pointer-events: none; }
  .item-row:is(:focus-visible, :focus-within) .item-verbs { opacity: 1; pointer-events: auto; }
  @media (hover: hover) and (pointer: fine) { .item-row:hover .item-verbs { opacity: 1; pointer-events: auto; } }
  @media (hover: none) { .item-verbs { display: none; } }
  @media (pointer: coarse) {
    /* A touch target is 44 CSS pixels: the box grows past the glyph into the card's padding. */
    .compact .item-head { padding-right: calc(var(--trail-count, 0) * 2.25rem); }
    .compact .item-head :global(.item-check-hit) { width: 44px; height: 44px; margin: -.625rem -.5rem -.625rem -.625rem; }
    .compact .item-trail { top: 0; right: 0; }
    .compact .item-trail :global(.item-more), .compact .item-trail :global(.item-start) { width: 44px; height: 44px; }
  }
  @media (prefers-reduced-motion: reduce) {
    .item-row.settling, .item-row.lifted { transition: none; }
    .item-row.lifted { transform: none; }
  }
</style>
