<script lang="ts">
  import ChevronRight from 'lucide-svelte/icons/chevron-right';

  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import ExpandableRows from './ExpandableRows.svelte';
  import HomeSectionHeader from './HomeSectionHeader.svelte';
  import WorkItemCard from '$lib/components/work/WorkItemCard.svelte';
  import { actOnWorkItem, workClock, type ShownWorkItem } from '$lib/stores/workItems';
  import { goto } from '$app/navigation';
  import { asApiError } from '$lib/api/client';
  import { openWorkInWorkspace } from '$lib/components/work/work-opener';
  import { confirmAction } from '$lib/stores/confirm';
  import { addToast } from '$lib/stores/toasts';
  import RowMenuSheet, { type RowMenuOption } from './RowMenuSheet.svelte';
  import SwipeRow from './SwipeRow.svelte';
  import { finishedToday, nextScheduledRun, WORK_IN_FLIGHT_LIMIT, workInFlightItems, workSummaryLine } from '$lib/dashboard/home';
  import { desktopLists } from '$lib/dashboard/desktop-lists';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { canExpandList, listRows } from '$lib/dashboard/list-bound';
  import { HOME_HEADER_ACTION } from '$lib/dashboard/row-style';
  import type { Schedule, TaskBoard } from '$lib/types/api';

  /**
   * What is queued, running, paused or has just failed right now, as live work cards from the
   * shared work store (what waits for you is in Needs you), plus one line for what finished
   * today (from the board) and when the next schedule fires. Schedule fires stay on the board
   * and the Schedules page unless they pause or fail. On a phone the card is one line that
   * opens the same list in place.
   */
  let {
    class: className = '', work, board, schedules, loading = false, error = null,
    onNewTask, onRetry = () => undefined,
  } = $props<{
    work: ShownWorkItem[];
    /** The board, for the finished-today line only. */
    board: TaskBoard | null;
    schedules: Schedule[] | null;
    loading?: boolean;
    error?: string | null;
    onNewTask?: () => void;
    onRetry?: () => void;
  } & { class?: string }>();

  let width = $state(1024);
  const phone = $derived(width < 768);
  let phoneOpen = $state(false);
  const DESKTOP_ROWS = 5;
  let expanded = $state(false);
  const flight = $derived(workInFlightItems(work));
  const summary = $derived(workSummaryLine(finishedToday(board), nextScheduledRun(schedules)));
  // On a desktop layout the card scrolls its rows in place at once; the count says there are more than fit.
  const rows = $derived(listRows(flight.rows, WORK_IN_FLIGHT_LIMIT, expanded || $desktopLists));
  let scrolls = $state(false);
  const showCount = $derived($desktopLists && scrolls && !error);
  const extra = $derived(flight.rows.length - WORK_IN_FLIGHT_LIMIT);
  const dot: Record<string, string> = { paused: 'bg-warning', running: 'bg-info', queued: 'bg-info', failed: 'bg-danger' };

  // Swipe right opens the work; swipe left (or a long press) offers retry and cancel. Cancel is never a
  // direct swipe: it asks first.
  let menuItem = $state<ShownWorkItem | null>(null);
  const menuOptions = $derived<RowMenuOption[]>([
    ...(menuItem?.actions.includes('retry') ? [{ id: 'retry', label: 'Retry this work' }] : []),
    ...(menuItem?.actions.includes('cancel') ? [{ id: 'cancel', label: 'Stop this work…', tone: 'danger' as const }] : []),
  ]);
  const hasMenu = (item: ShownWorkItem) => item.actions.includes('retry') || item.actions.includes('cancel');
  const open = (item: ShownWorkItem) => { if (!openWorkInWorkspace(item.open_url)) void goto(item.open_url); };
  async function choose(id: string): Promise<void> {
    const item = menuItem;
    if (!item) return;
    try {
      if (id === 'cancel') {
        const confirmed = await confirmAction({
          title: 'Cancel this work?', message: `${item.title} stops where it is.`,
          confirmLabel: 'Cancel work', cancelLabel: 'Keep it running',
        });
        if (!confirmed) return;
      }
      await actOnWorkItem(item, id === 'retry' ? 'retry' : 'cancel');
    } catch (failure) {
      addToast(asApiError(failure).message || 'Could not do that.', 'error');
    }
  }
</script>

<svelte:window bind:innerWidth={width} />

{#snippet list()}
  {#if rows.length}
    <ExpandableRows bind:expanded bind:overflowing={scrolls} canExpand={canExpandList(flight.rows.length, WORK_IN_FLIGHT_LIMIT)} label="All work in flight"
      testId="dashboard-tasks-more" rows={DESKTOP_ROWS} moreLabel={`Show ${extra} more`}>
      <ul class="divide-y divide-separator" data-testid="dashboard-tasks-running-list" aria-label="Work in flight">
        {#each rows as item (item.id)}
          <li class="min-w-0" data-testid={`dashboard-task-row-${item.id}`}>
            <SwipeRow right={{ label: 'Open work', tone: 'accent' }} left={hasMenu(item) ? { label: 'Work actions', tone: 'warning' } : null}
              onright={() => open(item)} onleft={() => { menuItem = item; }} onmenu={hasMenu(item) ? () => { menuItem = item; } : undefined}>
              <WorkItemCard {item} now={$workClock} row agentLabel />
            </SwipeRow>
          </li>
        {/each}
      </ul>
    </ExpandableRows>
  {:else}
    <p class="px-3 py-3 text-sm text-muted">Nothing in flight.</p>
  {/if}
  {#if summary}
    <p class="border-t border-separator px-3 py-2.5 text-sm text-muted" data-testid="dashboard-work-summary">{summary}</p>
  {/if}
{/snippet}

<RowMenuSheet open={menuItem !== null && menuOptions.length > 0} label="Work actions" subtitle={menuItem?.title ?? null}
  options={menuOptions} onSelect={(id) => void choose(id)} onClose={() => { menuItem = null; }} />

<section class={`min-w-0 ${className}`} aria-label="Work in flight" data-testid="dashboard-tasks-section">
  {#if phone}
    <!-- Phone: one line with the counts; it opens the list in place. -->
    <Card class="min-w-0 overflow-hidden">
      <Button variant="ghost" size="inline" class="flex min-h-11 w-full min-w-0 items-center justify-start gap-3 rounded-none px-3 py-2 text-left text-sm"
        aria-expanded={phoneOpen} data-testid="dashboard-work-strip" onclick={() => { phoneOpen = !phoneOpen; }}>
        <span class="font-semibold text-strong">Work</span>
        {#if error}
          <span class="min-w-0 whitespace-nowrap text-warning" use:hscroll>Could not load tasks</span>
        {:else if loading}
          <span class="text-muted">Loading…</span>
        {:else if flight.rows.length === 0}
          <span class="min-w-0 whitespace-nowrap text-muted" use:hscroll>{summary ?? 'Nothing in flight'}</span>
        {:else}
          <span class="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5">
            {#each ['paused', 'running', 'queued', 'failed'] as const as state (state)}
              {#if flight.counts[state] > 0}
                <span class="inline-flex items-center gap-1.5 text-secondary">
                  <span class={`h-2 w-2 rounded-full ${dot[state]}`} aria-hidden="true"></span>
                  {flight.counts[state]} {state}
                </span>
              {/if}
            {/each}
          </span>
        {/if}
        <ChevronRight class={`ml-auto h-4 w-4 shrink-0 text-quiet transition-transform ${phoneOpen ? 'rotate-90' : ''}`} aria-hidden="true" />
      </Button>
      {#if phoneOpen}
        <div class="border-t border-separator">
          {#if error}
            <p class="px-3 py-3 text-sm text-warning" role="alert" data-testid="dashboard-tasks-error">
              Could not load tasks: {error}
              <Button class="ml-2" size="sm" variant="secondary" onclick={onRetry}>Try again</Button>
            </p>
          {:else}
            {@render list()}
          {/if}
          <div class="flex min-h-11 items-center justify-between border-t border-separator px-3 text-sm">
            {#if onNewTask}
              <Button variant="link" size="inline" class="min-h-11" data-testid="dashboard-tasks-new" onclick={onNewTask}>New task</Button>
            {:else}<span></span>{/if}
            <a href="/tasks" class="inline-flex min-h-11 items-center text-accent hover:text-accent-hover" data-testid="dashboard-tasks-see-all">Board</a>
          </div>
        </div>
      {/if}
    </Card>
  {:else}
    <HomeSectionHeader title="Work in flight" count={showCount ? flight.rows.length : null} href="/tasks" linkLabel="Board" linkTestId="dashboard-tasks-see-all">
      {#if onNewTask}
        <Button variant="link" size="inline" class={`ml-auto mr-3 ${HOME_HEADER_ACTION}`} data-testid="dashboard-tasks-new" onclick={onNewTask}>New task</Button>
      {/if}
    </HomeSectionHeader>
    {#if error}
      <p class="rounded-2xl border border-warning-border bg-warning-subtle p-3 text-sm text-warning" role="alert" data-testid="dashboard-tasks-error">
        Could not load tasks: {error}
        <Button class="ml-2" size="sm" variant="secondary" onclick={onRetry}>Try again</Button>
      </p>
    {:else if loading}
      <p class="text-sm text-quiet">Loading tasks…</p>
    {:else}
      <Card class="min-w-0 overflow-hidden">
        {@render list()}
      </Card>
    {/if}
  {/if}
</section>
