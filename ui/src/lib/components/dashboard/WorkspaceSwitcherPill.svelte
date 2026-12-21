<script lang="ts">
  import { tick } from 'svelte';
  import { goto } from '$app/navigation';
  import X from 'lucide-svelte/icons/x';
  import Button from '$lib/components/ui/Button.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { chatWork } from '$lib/stores/chatWork';
  import { agentTint, type DockChatEntry } from '$lib/dashboard/dock';
  import type { WorkspaceWindowState } from '$lib/dashboard/workspace';
  import {
    workspaceConversationForWindow,
    workspaceWindowActivityState,
    workspaceWindowTitle,
  } from '$lib/dashboard/workspace-activity';
  import type { Agent, Conversation, TaskBoardItem } from '$lib/types/api';
  import WorkspaceDockItem, { type DockTileShape } from './WorkspaceDockItem.svelte';

  /**
   * The phone's window switcher, which stands in for the dock: a pill above the tab bar counts the open
   * windows and those waiting for the person, and opens a sheet that lists them with their live state.
   * A row opens its window the way the phone opens things; × or a swipe to the left closes it. The chats
   * kept in the dock are listed first and open their chat page.
   */
  let {
    windows,
    pinned = [],
    agents = [],
    conversations = [],
    tasks = [],
    onOpen,
    onClose,
    onShownChange,
    onEmptiedFromKeyboard,
  }: {
    windows: WorkspaceWindowState[];
    /** The chats kept in the dock. */
    pinned?: DockChatEntry[];
    agents?: Agent[];
    conversations?: Conversation[];
    tasks?: TaskBoardItem[];
    onOpen: (window: WorkspaceWindowState) => void;
    onClose: (window: WorkspaceWindowState) => void;
    /** Called after the pill appears or goes, so the page can keep its end clear of it. */
    onShownChange?: () => void;
    /** The last row was closed from the keyboard: sheet and pill are gone, so the page takes focus back. */
    onEmptiedFromKeyboard?: () => void;
  } = $props();

  const SWIPE_CLOSE = 96;
  let open = $state(false);
  let swipe = $state<{ key: string; pointerId: number; startX: number; dx: number } | null>(null);

  const rows = $derived(windows.map((window) => {
    const conversation = workspaceConversationForWindow(window, conversations);
    const agentId = window.kind === 'agent' ? window.entityId : window.agentId ?? conversation?.agent_id ?? null;
    const agent = agentId ? agents.find((item) => item.agent_id === agentId) ?? null : null;
    const task = window.kind === 'task' ? tasks.find((item) => item.task_id === window.entityId) : undefined;
    const summary = task?.progress_summary;
    const state = workspaceWindowActivityState(window, conversation, $chatWork);
    const shape: DockTileShape = window.kind === 'conversation' ? 'bubble'
      : window.kind === 'agent' ? 'agent'
        : window.kind === 'task' ? 'task'
          : window.kind === 'schedule' ? 'schedule'
            : window.kind === 'attention' ? 'attention' : 'page';
    const progress = summary && summary.todo_total > 0 ? { done: summary.todo_completed, total: summary.todo_total } : null;
    return {
      window,
      shape,
      title: workspaceWindowTitle(window, conversation),
      agent,
      topicIcon: conversation?.icon ?? null,
      state,
      progress,
      // A request (approval, question) always waits for the person.
      waiting: window.kind === 'attention' || state.attention || state.error,
      detail: window.kind === 'attention' ? 'Waits for you'
        : progress ? `${progress.done} of ${progress.total} steps${state.label ? ` · ${state.label}` : ''}` : state.label || null,
    };
  }));
  const waiting = $derived(rows.filter((row) => row.waiting).length);
  const counts = $derived([
    ...(rows.length ? [`${rows.length} open`] : []),
    ...(pinned.length ? [`${pinned.length} pinned`] : []),
  ].join(' · '));
  const summary = $derived(`${counts}${waiting ? ` · ${waiting} ${waiting === 1 ? 'waits' : 'wait'} for you` : ''}`);

  const shown = $derived(rows.length > 0 || pinned.length > 0);
  const pinnedRows = $derived(pinned.map((entry) => ({
    entry,
    title: entry.conversation.title?.trim() || (entry.agent ? agentName(entry.agent) : 'Conversation'),
  })));
  const faces = $derived([
    ...rows.map((row) => ({ key: row.window.key, shape: row.shape, agent: row.agent, title: row.title, state: row.state,
      topicIcon: row.topicIcon, documentIcon: row.window.icon ?? null })),
    ...pinnedRows.map((row) => ({ key: row.entry.key, shape: 'bubble' as DockTileShape, agent: row.entry.agent, title: row.title,
      state: row.entry.state, topicIcon: row.entry.conversation.icon ?? null, documentIcon: null })),
  ].slice(0, 3));
  $effect(() => { if (!shown) open = false; });
  $effect(() => {
    void shown;
    queueMicrotask(() => onShownChange?.());
  });

  function agentName(agent: Agent): string {
    return agent.display_name ?? agent.name;
  }

  function swipeStart(event: PointerEvent, key: string): void {
    if (event.pointerType === 'mouse') return;
    swipe = { key, pointerId: event.pointerId, startX: event.clientX, dx: 0 };
  }

  function swipeMove(event: PointerEvent): void {
    if (!swipe || swipe.pointerId !== event.pointerId) return;
    swipe = { ...swipe, dx: Math.min(0, event.clientX - swipe.startX) };
  }

  function swipeEnd(event: PointerEvent, window: WorkspaceWindowState): void {
    if (!swipe || swipe.pointerId !== event.pointerId) return;
    const closing = swipe.dx <= -SWIPE_CLOSE;
    swipe = null;
    if (closing) onClose(window);
  }

  let sheetList = $state<HTMLUListElement | null>(null);
  // Closing the focused row keeps focus in the sheet: on the next row's open button, else the previous one's.
  // The row goes when the window closes, which can be later than the click.
  let refocus: { key: string; index: number } | null = null;
  function closeRow(window: WorkspaceWindowState, index: number): void {
    refocus = sheetList?.contains(document.activeElement) ? { key: window.key, index } : null;
    onClose(window);
  }
  $effect.pre(() => {
    const keys = new Set(rows.map((row) => row.window.key));
    const gone = refocus && !keys.has(refocus.key) ? refocus : null;
    if (!gone) return;
    refocus = null;
    void tick().then(() => {
      const buttons = sheetList?.querySelectorAll<HTMLButtonElement>('.switcher-row-open');
      if (buttons?.length) buttons[Math.min(gone.index, buttons.length - 1)].focus();
      else onEmptiedFromKeyboard?.();
    });
  });

  function choose(window: WorkspaceWindowState): void {
    open = false;
    onOpen(window);
  }

  function openPinned(conversation: Conversation): void {
    open = false;
    void goto(`/chat/${encodeURIComponent(conversation.conversation_id)}`);
  }
</script>

{#if shown}
  <div class="switcher-pill-anchor">
  <Button
    variant={null}
    size={null}
    class="switcher-pill"
    data-testid="workspace-switcher-pill"
    aria-haspopup="dialog"
    aria-expanded={open}
    aria-label={summary}
    onclick={() => { open = true; }}
  >
    <span class="switcher-pill-faces" aria-hidden="true">
      {#each faces as face (face.key)}
        <span class="switcher-pill-face">
          <WorkspaceDockItem
            shape={face.shape}
            name={face.agent ? agentName(face.agent) : face.title}
            avatarUrl={face.agent?.avatar_url ?? null}
            state={face.state}
            tint={face.agent ? agentTint(face.agent.agent_id) : null}
            topic={face.shape === 'bubble' ? { title: face.title, icon: face.topicIcon } : null}
            documentIcon={face.documentIcon}
          />
        </span>
      {/each}
    </span>
    <span class="switcher-pill-text">
      {counts}{#if waiting}<span class="switcher-pill-waiting">{' · '}{waiting} {waiting === 1 ? 'waits' : 'wait'} for you</span>{/if}
    </span>
  </Button>
  </div>
{/if}

<Sheet {open} onClose={() => { open = false; }} label="Open windows" maxHeight="80dvh">
  {#snippet header()}
    <div class="flex items-baseline justify-between gap-3">
      <h2 class="text-lg font-semibold text-foreground">Open</h2>
      <span class="text-sm text-secondary">{rows.length} {rows.length === 1 ? 'window' : 'windows'}</span>
    </div>
  {/snippet}
  {#if pinnedRows.length}
    <h3 class="pb-2 text-sm font-medium text-secondary">Pinned chats</h3>
    <ul class="switcher-rows" data-testid="workspace-switcher-pinned">
      {#each pinnedRows as row (row.entry.key)}
        <li class="switcher-row-slot" data-testid={`workspace-switcher-pinned-${row.entry.conversation.conversation_id}`}>
          <div class="switcher-row">
            <Button variant={null} size={null} class="switcher-row-open" onclick={() => openPinned(row.entry.conversation)}>
              <span class="switcher-row-face">
                <WorkspaceDockItem
                  shape="bubble"
                  name={row.entry.agent ? agentName(row.entry.agent) : row.title}
                  avatarUrl={row.entry.agent?.avatar_url ?? null}
                  state={row.entry.state}
                  tint={row.entry.agent ? agentTint(row.entry.agent.agent_id) : null}
                  topic={{ title: row.title, icon: row.entry.conversation.icon ?? null }}
                  owner={row.entry.agent ? { name: agentName(row.entry.agent), avatarUrl: row.entry.agent.avatar_url ?? null } : null}
                />
              </span>
              <span class="min-w-0 flex-1 text-left">
                <span class="block truncate text-base font-medium text-foreground">{row.title}</span>
                {#if row.entry.state.label && row.entry.state.label !== 'No new activity'}
                  <span class="block truncate text-xs text-secondary">{row.entry.state.label}</span>
                {/if}
              </span>
            </Button>
          </div>
        </li>
      {/each}
    </ul>
    {#if rows.length}<h3 class="pb-2 text-sm font-medium text-secondary">Windows</h3>{/if}
  {/if}
  <ul class="switcher-rows" data-testid="workspace-switcher-sheet" bind:this={sheetList}>
    {#each rows as row, index (row.window.key)}
      {@const offset = swipe?.key === row.window.key ? swipe.dx : 0}
      <li class="switcher-row-slot" class:swiping={offset < 0} data-testid={`workspace-switcher-row-${row.window.key}`} data-waiting={row.waiting || undefined}>
        <span class="switcher-row-close-under" aria-hidden="true" style:opacity={offset < 0 ? Math.min(1, -offset / SWIPE_CLOSE) : 0}>Close</span>
        <!-- The swipe is a touch shortcut for the row's Close button. -->
        <div
          role="group"
          aria-label={row.title}
          class="switcher-row"
          style:transform={offset ? `translateX(${offset}px)` : undefined}
          onpointerdown={(event) => swipeStart(event, row.window.key)}
          onpointermove={swipeMove}
          onpointerup={(event) => swipeEnd(event, row.window)}
          onpointercancel={() => { swipe = null; }}
        >
          <Button variant={null} size={null} class="switcher-row-open" onclick={() => choose(row.window)}>
            <span class="switcher-row-face">
              <WorkspaceDockItem
                shape={row.shape}
                name={row.agent ? agentName(row.agent) : row.title}
                avatarUrl={row.agent?.avatar_url ?? null}
                state={row.state}
                tint={row.agent ? agentTint(row.agent.agent_id) : null}
                topic={row.shape === 'bubble' ? { title: row.title, icon: row.topicIcon } : null}
                owner={row.agent && (row.shape === 'bubble' || row.shape === 'task') ? { name: agentName(row.agent), avatarUrl: row.agent.avatar_url ?? null } : null}
                progress={row.progress ? (row.progress.done / row.progress.total) * 100 : null}
                documentIcon={row.window.icon ?? null}
              />
            </span>
            <span class="min-w-0 flex-1 text-left">
              <span class="block truncate text-base font-medium text-foreground">{row.title}</span>
              {#if row.detail}
                <span class="block truncate text-xs" class:text-warning={row.waiting} class:text-secondary={!row.waiting}>{row.detail}</span>
              {/if}
              {#if row.progress}
                <span class="switcher-row-progress" aria-hidden="true"><span style:width={`${(row.progress.done / row.progress.total) * 100}%`}></span></span>
              {/if}
            </span>
          </Button>
          <Button
            variant="ghost"
            size="icon-mobile"
            class="shrink-0"
            aria-label={`Close ${row.title}`}
            data-testid={`workspace-switcher-close-${row.window.key}`}
            onclick={() => closeRow(row.window, index)}
          >
            <X class="h-4 w-4" aria-hidden="true" />
          </Button>
        </div>
      </li>
    {/each}
  </ul>
</Sheet>

<style>
  .switcher-pill-anchor :global(.switcher-pill) {
    position: fixed; left: 50%; bottom: calc(var(--app-shell-bottom-offset, 0px) + 0.75rem); z-index: 55;
    transform: translateX(-50%);
    display: flex; align-items: center; gap: 10px; max-width: calc(100vw - 32px);
    padding: 6px 16px 6px 6px; border-radius: 999px;
    background: rgb(var(--color-chrome) / 0.94); border: 1px solid rgb(var(--color-separator));
    box-shadow: var(--shadow-overlay);
    backdrop-filter: blur(12px);
    color: rgb(var(--color-foreground)); font-size: 14px; font-weight: 500; white-space: nowrap;
  }
  .switcher-pill-anchor :global(.switcher-pill:focus-visible) { outline: 2px solid rgb(var(--color-accent)); outline-offset: 2px; }
  .switcher-pill-anchor :global(.switcher-pill:active) { transform: translateX(-50%) scale(0.98); }
  .switcher-pill-faces { display: flex; }
  .switcher-pill-face { display: block; transform: scale(0.72); margin: -6px -8px -6px -6px; }
  .switcher-pill-face:first-child { margin-left: -4px; }
  .switcher-pill-text { overflow: hidden; text-overflow: ellipsis; }
  .switcher-pill-waiting { color: rgb(var(--color-warning)); }
  .switcher-rows { display: grid; gap: 8px; padding-bottom: 8px; }
  .switcher-row-slot { position: relative; overflow: hidden; border-radius: 16px; }
  /* The red Close shows only under a row being swiped, so it never fringes a row's rounded edge. */
  .switcher-row-slot.swiping { background: rgb(var(--color-danger)); }
  .switcher-row-close-under {
    position: absolute; inset: 0 20px 0 auto; display: flex; align-items: center; color: rgb(var(--color-on-accent)); font-weight: 600;
  }
  .switcher-row {
    position: relative; display: flex; align-items: center; gap: 4px; padding: 8px 8px 8px 12px;
    border: 1px solid rgb(var(--color-separator)); border-radius: 16px; background: rgb(var(--color-surface));
    touch-action: pan-y; transition: transform 160ms ease-out;
  }
  .switcher-row :global(.switcher-row-open) { display: flex; justify-content: flex-start; border-radius: 12px; min-width: 0; flex: 1; align-items: center; gap: 12px; text-align: left; }
  .switcher-row-face { flex: none; padding: 4px; }
  .switcher-row-progress {
    display: block; width: 140px; height: 4px; margin-top: 6px; border-radius: 2px; overflow: hidden;
    background: rgb(var(--color-foreground) / 0.12);
  }
  .switcher-row-progress > span { display: block; height: 100%; background: rgb(var(--color-success)); }
  @media (prefers-reduced-motion: reduce) { .switcher-row { transition: none; } }
</style>
