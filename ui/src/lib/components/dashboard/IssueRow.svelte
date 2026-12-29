<script lang="ts">
  import { openHrefInWorkspace } from '$lib/dashboard/launcher';
  import AlertTriangle from 'lucide-svelte/icons/triangle-alert';

  import Button from '$lib/components/ui/Button.svelte';
  import ExecutorRuntimeDiagnostics from '$lib/components/executors/ExecutorRuntimeDiagnostics.svelte';
  import { api, asApiError } from '$lib/api/client';
  import { auth } from '$lib/stores/auth';
  import { confirmAction } from '$lib/stores/confirm';
  import { loadProviderMonitor } from '$lib/provider-monitor';
  import type { DashboardIssue } from '$lib/types/api';
  import X from 'lucide-svelte/icons/x';
  import SwipeRow from './SwipeRow.svelte';
  import TaskFixActions from '$lib/components/agent-fix/TaskFixActions.svelte';
  import { noticeKey } from '$lib/dashboard/notices';
  import { dismissNotice, restoreNotice } from '$lib/stores/userPreferences';
  import { addUndoBar } from '$lib/stores/toasts';

  /** One system issue in Needs you, with the actions the issue offers. */
  let { issue, onRetry = () => undefined, onDismiss = () => undefined, onDismissed = () => undefined } = $props<{
    issue: DashboardIssue;
    /** Reloads the data a diagnostics action changed. */
    onRetry?: () => void;
    /** Reloads the issue list after a server-side change. */
    onDismiss?: () => void | Promise<void>;
    /** The incident is gone; the section stops listing it. */
    onDismissed?: (id: string) => void;
  }>();

  let dismissing = $state(false);
  let leaving = $state(false);
  let expanded = $state(false);
  let busy = $state(false);
  let error = $state<string | null>(null);
  const canMutate = $derived(Boolean($auth.user && $auth.user.role !== 'viewer'));
  // A schedule's or app's incident is dismissed against that incident (it returns with the next one); every
  // other notice is dismissed for the person and returns when it gets worse.
  const incidentDismiss = $derived(Boolean(issue.dismiss_token)
    && (issue.resource.type === 'schedule' || issue.resource.type === 'app'));
  const dismissible = $derived(canMutate);
  const tone = $derived(issue.severity === 'critical' ? 'text-danger' : issue.severity === 'warning' ? 'text-warning' : 'text-accent');

  async function retryTask(): Promise<void> {
    if (!canMutate || busy || !issue.task_id || !issue.task_retry_available) return;
    busy = true;
    error = null;
    const actor = $auth.user?.email;
    try {
      const confirmed = await confirmAction({
        title: 'Retry failed task?',
        message: 'This starts a fresh run. Actions completed by the previous run may execute again. The schedule remains unchanged.',
        confirmLabel: 'Retry task',
      });
      if (!confirmed || actor !== $auth.user?.email || !canMutate) return;
      const result = await api.tasks.rerun(issue.task_id);
      if (actor === $auth.user?.email) await openHrefInWorkspace(`/tasks/${encodeURIComponent(result.task_id)}`);
    } catch (caught) {
      error = asApiError(caught).message || 'Could not retry the task.';
    } finally {
      busy = false;
    }
  }

  async function refreshProvider(): Promise<void> {
    if (!canMutate || busy || issue.resource.type !== 'llm_provider') return;
    busy = true;
    error = null;
    const actor = $auth.user?.email;
    try {
      await loadProviderMonitor(issue.resource.id, true);
      if (actor === $auth.user?.email) await onDismiss();
    } catch (caught) {
      error = asApiError(caught).message || 'Could not refresh provider status.';
    } finally {
      busy = false;
    }
  }

  async function dismiss(): Promise<void> {
    if (!dismissible || dismissing) return;
    dismissing = true;
    error = null;
    try {
      if (incidentDismiss && issue.dismiss_token) {
        if (issue.resource.type === 'app') await api.dashboard.dismissAppIssue(issue.resource.id, issue.dismiss_token);
        else await api.dashboard.dismissScheduleIssue(issue.resource.id, issue.dismiss_token);
      }
      leaving = true;
      if (!(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false)) {
        await new Promise((resolve) => window.setTimeout(resolve, 140));
      }
      if (incidentDismiss) {
        onDismissed(issue.id);
        await onDismiss();
      } else {
        const key = noticeKey(issue);
        await dismissNotice(key, issue.severity);
        addUndoBar(`Dismissed ${issue.title}`, {
          action: { label: 'Undo', run: () => void restoreNotice(key).catch(() => undefined) },
        });
      }
    } catch (caught) {
      const failure = asApiError(caught);
      if (issue.resource.type === 'app' && (failure.code === 'stale_incident' || failure.code === 'not_found')) {
        // The list is older than the app's current state: read it again and show what is current, without a message.
        await onDismiss();
      } else if (failure.code === 'stale_incident') {
        error = 'The issue changed since you last looked. The list is refreshed.';
        await onDismiss();
      } else {
        error = failure.message || 'Could not dismiss the issue.';
      }
    } finally {
      dismissing = false;
      leaving = false;
    }
  }
</script>

<li class="dashboard-issue-row min-w-0 max-w-full" data-leaving={leaving} data-testid={`dashboard-issue-${issue.id}`}>
<SwipeRow left={dismissible ? { label: 'Dismiss notice', tone: 'warning' } : null} onleft={() => void dismiss()}>
<div class="px-3 py-2.5">
  <div class="flex min-w-0 max-w-full flex-wrap items-center gap-x-3 gap-y-2">
    <span class={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-inset ${tone}`} aria-hidden="true"><AlertTriangle class="h-4 w-4" /></span>
    <div class="min-w-0 max-w-full flex-1 basis-40">
      <p class="break-words text-sm font-medium text-strong [overflow-wrap:anywhere]">{issue.title}</p>
      <p class="break-words text-xs text-muted [overflow-wrap:anywhere]">{issue.detail}</p>
    </div>
    <div class="ml-auto flex min-w-0 flex-wrap items-center justify-end gap-2">
      {#if issue.task_id}
        <Button size="sm" variant="secondary" onclick={() => void openHrefInWorkspace(`/tasks/${encodeURIComponent(issue.task_id!)}`)}>Task details</Button>
        {#if canMutate && issue.task_retry_available}
          <Button size="sm" variant="secondary" disabled={busy} onclick={() => void retryTask()}>Retry task</Button>
        {/if}
      {/if}
      {#if canMutate && issue.resource.type === 'llm_provider'}
        <Button size="sm" variant="secondary" disabled={busy} onclick={() => void refreshProvider()}>Refresh status</Button>
      {/if}
      {#if issue.resource.type === 'executor'}
        <Button size="sm" variant="ghost" aria-expanded={expanded} aria-controls={`issue-details-${issue.id}`}
          onclick={() => { expanded = !expanded; }}>{expanded ? 'Hide details' : 'Show details'}</Button>
      {/if}
      <Button size="sm" variant="secondary" data-testid={`dashboard-issue-action-${issue.id}`} onclick={() => void openHrefInWorkspace(issue.action_url)}>
        {issue.action_label ?? 'View'}
      </Button>
    </div>
    <!-- Dismiss is always the last control, pinned to the right edge (ui/DESIGN.md). 44 px target that takes no more room than the row already has. -->
    {#if dismissible}
      <Button size="icon" variant="ghost" class="-my-3 -mr-2 ml-auto h-[44px] w-[44px] shrink-0 md:h-[44px] md:w-[44px]" disabled={dismissing} aria-label={`Dismiss ${issue.title}`}
        data-testid={`dashboard-issue-dismiss-${issue.id}`} onclick={() => void dismiss()}><X class="h-4 w-4" aria-hidden="true" /></Button>
    {/if}
  </div>
  {#if canMutate && issue.task_id && issue.task_retry_available && issue.agent_id && issue.agent_name}
    <div class="mt-2">
      <TaskFixActions taskId={issue.task_id} title={issue.title} initial={{
        agent_id: issue.agent_id, agent_name: issue.agent_name,
        conversation_id: issue.agent_conversation_id ?? null, state: issue.agent_fix ?? 'none',
      }} />
    </div>
  {/if}
  {#if expanded && issue.resource.type === 'executor'}
    <div id={`issue-details-${issue.id}`} class="mt-2"><ExecutorRuntimeDiagnostics executorId={issue.resource.id} onChanged={onRetry} /></div>
  {/if}
  {#if error}<p class="mt-1 text-xs text-danger" role="alert">{error}</p>{/if}
</div>
</SwipeRow>
</li>

<style>
  @media (prefers-reduced-motion: no-preference) {
    .dashboard-issue-row {
      animation: dashboard-issue-enter 220ms cubic-bezier(0.2, 0.8, 0.2, 1);
      transition: opacity 200ms ease, transform 220ms cubic-bezier(0.2, 0.8, 0.2, 1);
    }

    .dashboard-issue-row[data-leaving='true'] {
      opacity: 0;
      transform: translateY(-8px) scale(0.97);
    }
  }

  @keyframes dashboard-issue-enter {
    from {
      opacity: 0;
      transform: translateY(-8px) scale(0.97);
    }
  }
</style>
