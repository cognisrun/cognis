<script lang="ts">
  import Bell from 'lucide-svelte/icons/bell';
  import CircleAlert from 'lucide-svelte/icons/circle-alert';
  import CircleQuestionMark from 'lucide-svelte/icons/circle-question-mark';

  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import ExpandableRows from './ExpandableRows.svelte';
  import HomeSectionHeader from './HomeSectionHeader.svelte';
  import IssueRow from './IssueRow.svelte';
  import ActionRunActions from '$lib/components/agent-fix/ActionRunActions.svelte';
  import TaskFixActions from '$lib/components/agent-fix/TaskFixActions.svelte';
  import { failedTaskOfNotification } from '$lib/agent-fix';
  import { actionRunOpenUrl, needsYouNoticeKey, needsYouRows, NEEDS_YOU_LIMIT, taskAttentionAction } from '$lib/dashboard/home';
  import { desktopLists } from '$lib/dashboard/desktop-lists';
  import { canExpandList, listRows } from '$lib/dashboard/list-bound';
  import { openNotificationHref } from '$lib/dashboard/launcher';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { inbox, markInboxRead } from '$lib/stores/inbox';
  import { formatActivityTime } from '$lib/dashboard/activity-time';
  import WorkItemCard from '$lib/components/work/WorkItemCard.svelte';
  import { actOnWorkItem, workClock, type ShownWorkItem } from '$lib/stores/workItems';
  import BlockingDialog from '$lib/components/ui/BlockingDialog.svelte';
  import { goto } from '$app/navigation';
  import { asApiError } from '$lib/api/client';
  import RowMenuSheet, { type RowMenuOption } from './RowMenuSheet.svelte';
  import RowMoreButton from './RowMoreButton.svelte';
  import SwipeRow from './SwipeRow.svelte';
  import { noticeHidden, visibleIssues } from '$lib/dashboard/notices';
  import { SNOOZE_OPTIONS, snoozeUntil, type SnoozeOption } from '$lib/dashboard/notice-snooze';
  import { dismissNotice, restoreNotice, userPreferences } from '$lib/stores/userPreferences';
  import { addToast, addUndoBar } from '$lib/stores/toasts';
  import type {
    Agent, AttentionActionSummary, Conversation, DashboardIssuesResponse, InboxItem, TaskBoardItem,
  } from '$lib/types/api';

  /**
   * Everything that waits for the person: answers and approvals, system issues
   * and unread notifications, three rows at a time with their own actions.
   * Every row can be dismissed (left swipe, or More actions); a row that waits can also be put off
   * with "Remind me later". Dismissing hides the row here and leaves the item where it lives.
   */
  let {
    class: className = '', issues = null, work = [], tasks = [], conversations = [], agents = [],
    error = null, onRetry = () => undefined, onDismiss = () => undefined, onOpenAttention,
  } = $props<{
    issues?: DashboardIssuesResponse | null;
    /** Work waiting for the person, from the shared work store. */
    work?: ShownWorkItem[];
    /** The board's tasks, for the attention forms work items cannot take inline. */
    tasks?: TaskBoardItem[];
    conversations?: Conversation[];
    agents?: Agent[];
    error?: string | null;
    onRetry?: () => void;
    onDismiss?: () => void | Promise<void>;
    onOpenAttention?: (action: AttentionActionSummary, origin: HTMLElement) => void;
  } & { class?: string }>();

  let expanded = $state(false);
  let dismissed = $state<string[]>([]);
  // Rows whose action the person tried again here: the server drops the failure at once, and the row
  // stays to say that it runs and that it went through. A new failure brings its own row.
  let retried = $state<ShownWorkItem[]>([]);
  // What the person dismissed or snoozed (any device, or an agent) stays out; the server drops its own
  // issues already, this keeps the page's own and a choice just made.
  const choices = $derived($userPreferences.display.dismissed_notices);
  const rows = $derived.by(() => {
    void $workClock;
    const now = Date.now();
    return needsYouRows({
      work: [...work.filter((item: ShownWorkItem) => !retried.some((kept) => kept.id === item.id)), ...retried],
      conversations,
      issues: visibleIssues(issues?.issues ?? [], choices, now).filter((issue) => !dismissed.includes(issue.id)),
      notifications: $inbox.items,
      // After deduplication: a dismissed row must not let the notification or chat about the same item take its place.
      hidden: (key: string) => noticeHidden('info', choices[key], now),
    });
  });

  // What a row may do. A failure and a notification can be dismissed (the item stays where it lives). A
  // question, gate or approval that waits for the person blocks work: it is answered or put off, never hidden,
  // and work that can be cancelled is cancelled on purpose, with a confirmation.
  interface RowTarget {
    key: string; title: string; dismissible: boolean; remindable: boolean;
    cancellable: ShownWorkItem | null;
  }
  let menu = $state<RowTarget | null>(null);
  let reminding = $state<RowTarget | null>(null);
  let cancelling = $state<ShownWorkItem | null>(null);
  const menuOptions = $derived<RowMenuOption[]>(menu ? [
    ...(menu.dismissible ? [{ id: 'dismiss', label: 'Dismiss' }] : []),
    ...(menu.remindable ? [{ id: 'remind', label: 'Remind me later' }] : []),
    ...(menu.cancellable ? [{ id: 'cancel', label: 'Cancel…', tone: 'danger' as const }] : []),
  ] : []);
  const targetOf = (
    key: string, title: string,
    options: { dismissible?: boolean; remindable?: boolean; cancellable?: ShownWorkItem | null } = {},
  ): RowTarget => ({
    key, title, dismissible: options.dismissible ?? false, remindable: options.remindable ?? true,
    cancellable: options.cancellable ?? null,
  });

  function dismissRow(key: string): void {
    dismissNotice(key, 'info').then(
      () => addUndoBar('Dismissed', { action: { label: 'Undo', run: () => void restoreNotice(key).catch(() => undefined) } }),
      (failure: unknown) => addToast(asApiError(failure).message || 'Could not dismiss.', 'error'),
    );
  }
  function remind(preset: SnoozeOption['id']): void {
    const target = reminding;
    if (!target) return;
    const until = snoozeUntil(preset, Date.now());
    dismissNotice(target.key, 'info', until).then(
      () => addUndoBar(`We'll remind you ${new Date(until).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' })}`, {
        action: { label: 'Undo', run: () => void restoreNotice(target.key).catch(() => undefined) },
      }),
      (failure: unknown) => addToast(asApiError(failure).message || 'Could not set the reminder.', 'error'),
    );
  }
  function chooseFromMenu(id: string): void {
    const target = menu;
    if (!target) return;
    if (id === 'dismiss') dismissRow(target.key);
    else if (id === 'remind') reminding = target;
    else if (id === 'cancel') cancelling = target.cancellable;
  }
  async function cancelWork(item: ShownWorkItem): Promise<void> {
    cancelling = null;
    try { await actOnWorkItem(item, 'cancel'); } catch (failure) {
      addToast(asApiError(failure).message || 'Could not cancel.', 'error');
    }
  }

  // A document action that did not go through: the person pressed a button in a document, so the row says
  // so in the document's terms and opens the document at that button, where the detail (Try again,
  // Technical details) is. A later press that succeeds, or any later press, replaces the row on its own.
  const failedTitle = (item: ShownWorkItem) => retried.some((kept) => kept.id === item.id) ? item.title : `${item.title} didn't go through`;
  const openFailed = (item: ShownWorkItem) => { void goto(actionRunOpenUrl(item) ?? item.open_url); };
  // The one kind a work item has no action for: a credential is entered in the board's attention form.
  // Everything else is answered through the work item's own actions.
  function attentionOf(item: ShownWorkItem): { id: string; title: string; open: (origin: HTMLElement) => void } | null {
    if (item.kind !== 'task' || item.waiting?.kind !== 'credential') return null;
    const action = taskAttentionAction(tasks.find((task: TaskBoardItem) => `task:${task.task_id}` === item.id));
    return action ? { id: action.action_id, title: action.title, open: (origin) => onOpenAttention?.(action, origin) } : null;
  }
  const visible = $derived(listRows(rows, NEEDS_YOU_LIMIT, expanded || $desktopLists));

  const agentName = (agentId: string): string => {
    const agent = agents.find((item: Agent) => item.agent_id === agentId);
    return agent?.display_name ?? agent?.name ?? agentId;
  };

  async function openNotification(item: InboxItem): Promise<void> {
    if (!item.read_at) await markInboxRead([item.notification_id]);
    void openNotificationHref(item.href);
  }
</script>

{#snippet more(target: RowTarget)}
  <RowMoreButton label={`More actions for ${target.title}`} onclick={() => { menu = target; }} />
{/snippet}

{#if error || rows.length}
  <section class={`min-w-0 ${className}`} aria-label="Needs you" data-testid="dashboard-needs-you">
    <HomeSectionHeader title="Needs you" count={rows.length} />
    {#if error}
      <div class="mb-2 rounded-2xl border border-warning-border bg-warning-subtle p-3 text-sm text-warning" role="alert" data-testid="dashboard-issues-error">
        Could not load system issues: {error}
        <Button class="ml-2" size="sm" variant="secondary" onclick={onRetry}>Try again</Button>
      </div>
    {/if}
    {#if rows.length}
      <Card class="min-w-0 overflow-hidden" >
        <ExpandableRows bind:expanded canExpand={canExpandList(rows.length, NEEDS_YOU_LIMIT)} label="Everything that needs you"
          testId="dashboard-needs-you-more" rows={4} moreLabel={`Show ${rows.length - NEEDS_YOU_LIMIT} more`}>
        <ul class="divide-y divide-separator" data-testid="dashboard-issues-list" aria-label="Needs you">
          {#each visible as row (row.key)}
            {#if row.kind === 'issue'}
              <IssueRow issue={row.issue} {onRetry} {onDismiss} onDismissed={(id: string) => { dismissed = [...dismissed, id]; }} />
            {:else if row.kind === 'work' && row.item.state === 'failed'}
              {@const failed = row.item as ShownWorkItem}
              {@const target = targetOf(needsYouNoticeKey(row) ?? '', failedTitle(failed), { dismissible: true, remindable: false })}
              <li class="group/row flex min-w-0 items-center bg-surface" data-testid={`dashboard-needs-you-${row.key}`}>
                <div class="min-w-0 flex-1">
                <SwipeRow left={{ label: 'Dismiss', tone: 'warning' }}
                  onleft={() => dismissRow(target.key)} onmenu={() => { menu = target; }}>
                  <Button variant="ghost" size="inline" class="flex h-auto w-full min-w-0 items-center justify-start gap-3 rounded-none px-3 py-2.5 text-left font-normal"
                    data-work-item={failed.id} data-work-state="failed" aria-label={failedTitle(failed)} onclick={() => openFailed(failed)}>
                    <span class="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-inset text-warning" aria-hidden="true"><CircleAlert class="h-4 w-4" /></span>
                    <span class="min-w-0 flex-1" use:hscroll>
                      <span class="block whitespace-nowrap text-sm font-medium text-strong">{failedTitle(failed)}</span>
                      {#if failed.origin?.label}<span class="block whitespace-nowrap text-xs text-muted">{failed.origin.label}</span>{/if}
                    </span>
                  </Button>
                </SwipeRow>
                {#if failed.action_run}
                  <div class="px-3 pb-2.5 pl-14"><ActionRunActions source={failed.action_run} title={failed.title}
                    onStarted={() => { retried = [...retried.filter((kept) => kept.id !== failed.id), failed]; }}
                    onFinished={(run) => { if (run.status !== 'completed') retried = retried.filter((kept) => kept.id !== failed.id); }} /></div>
                {/if}
                </div>
                {@render more(target)}
              </li>
            {:else if row.kind === 'work'}
              {@const target = targetOf(needsYouNoticeKey(row) ?? '', row.item.title, { cancellable: row.item.actions.includes('cancel') ? row.item as ShownWorkItem : null })}
              {@const attention = attentionOf(row.item)}
              <li class="group/row flex min-w-0 items-center bg-surface" data-testid={`dashboard-needs-you-${row.key}`}>
                <div class="min-w-0 flex-1">
                <SwipeRow right={attention ? { label: attention.title, tone: 'accent' } : null} left={{ label: 'Remind me later', tone: 'warning' }}
                  onright={(anchor) => attention?.open(anchor)}
                  onleft={() => { reminding = target; }} onmenu={() => { menu = target; }}>
                  <WorkItemCard item={row.item} now={$workClock} row agentLabel attention={attentionOf(row.item)} />
                </SwipeRow>
                </div>
                {@render more(target)}
              </li>
            {:else if row.kind === 'notification'}
              {@const target = targetOf(needsYouNoticeKey(row) ?? '', row.item.title, { dismissible: true })}
              <li class="group/row flex min-w-0 items-center bg-surface" data-testid={`dashboard-notification-${row.item.notification_id}`}>
              <div class="min-w-0 flex-1">
              <SwipeRow left={{ label: 'Dismiss', tone: 'warning' }}
                onleft={() => dismissRow(target.key)} onmenu={() => { menu = target; }}>
              <Button variant="ghost" size="inline" class="flex h-auto w-full min-w-0 items-center justify-start gap-3 rounded-none px-3 py-2.5 text-left font-normal"
                aria-label={row.item.title} onclick={() => void openNotification(row.item)}>
                <span class="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-inset text-accent" aria-hidden="true"><Bell class="h-4 w-4" /></span>
                <span class="min-w-0 flex-1" use:hscroll>
                  <span class="block whitespace-nowrap text-sm font-medium text-strong">{row.item.title}</span>
                  <span class="block whitespace-nowrap text-xs text-muted">{row.item.body}</span>
                </span>
              </Button>
              </SwipeRow>
              {#if failedTaskOfNotification(row.item)}
                <div class="px-3 pb-2.5 pl-14"><TaskFixActions taskId={failedTaskOfNotification(row.item) ?? ''} title={row.item.title} /></div>
              {/if}
              </div>
              {@render more(target)}
              </li>
            {:else}
              {@const target = targetOf(needsYouNoticeKey(row) ?? '', row.title)}
              <li class="group/row flex min-w-0 items-center bg-surface" data-testid={`dashboard-needs-you-${row.key}`}>
              <div class="min-w-0 flex-1">
              <SwipeRow right={{ label: row.action.title, tone: 'accent' }} left={{ label: 'Remind me later', tone: 'warning' }}
                onright={(anchor) => onOpenAttention?.(row.action, anchor)} onleft={() => { reminding = target; }} onmenu={() => { menu = target; }}>
              <div class="flex min-w-0 items-center gap-3 px-3 py-2.5">
                <span class="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-inset text-accent" aria-hidden="true"><CircleQuestionMark class="h-4 w-4" /></span>
                <div class="min-w-0 flex-1" use:hscroll>
                  <p class="whitespace-nowrap text-sm font-medium text-strong">{row.title}</p>
                  <p class="whitespace-nowrap text-xs text-muted">
                    {agentName(row.meta.agent_id)} · {formatActivityTime(row.meta.last_message_at)}
                  </p>
                </div>
                <Button
                  size="sm"
                  variant="secondary"
                  class="shrink-0"
                  aria-label={`${row.action.title} for ${row.title}`}
                  data-testid={`dashboard-attention-${row.action.action_id}`}
                  onclick={(event) => onOpenAttention?.(row.action, event.currentTarget as HTMLElement)}
                >{row.action.title}</Button>
              </div>
              </SwipeRow>
              </div>
              {@render more(target)}
              </li>
            {/if}
          {/each}
        </ul>
        </ExpandableRows>
      </Card>
    {/if}
  </section>
{/if}

{#if cancelling}
  {@const item = cancelling}
  <BlockingDialog label="Cancel this work?" onClose={() => { cancelling = null; }}>
    {#snippet header()}<h2 class="text-lg font-semibold">Cancel this work?</h2>{/snippet}
    {#snippet children()}<p class="text-sm text-secondary">{item.title} stops and what it was waiting for is dropped.</p>{/snippet}
    {#snippet footer()}
      <Button variant="secondary" onclick={() => { cancelling = null; }}>Keep it</Button>
      <Button variant="danger" onclick={() => void cancelWork(item)}>Cancel work</Button>
    {/snippet}
  </BlockingDialog>
{/if}

<RowMenuSheet open={menu !== null} label="More actions" subtitle={menu?.title ?? null}
  options={menuOptions} onSelect={chooseFromMenu} onClose={() => { menu = null; }} />
<RowMenuSheet open={reminding !== null} label="Remind me later" subtitle={reminding?.title ?? null}
  options={SNOOZE_OPTIONS} onSelect={(id) => remind(id as SnoozeOption['id'])} onClose={() => { reminding = null; }} />
