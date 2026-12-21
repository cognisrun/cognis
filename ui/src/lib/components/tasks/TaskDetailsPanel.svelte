<script lang="ts">
  import { onMount } from 'svelte';

  import { api, asApiError } from '$lib/api/client';
  import SessionLogsDrawer from '$lib/components/tasks/SessionLogsDrawer.svelte';
  import type { TaskDetailsTarget } from '$lib/stores/taskDetails';
  import type { Agent, StepRun, TaskDetail } from '$lib/types/api';

  /**
   * A task's log in place: the step that failed (else the last one), its result and transcript, in the
   * side panel on a desktop and over the whole screen on a phone. The task page stays one tap away.
   */
  let { target, onclose } = $props<{ target: TaskDetailsTarget; onclose: () => void }>();

  let detail = $state<TaskDetail | null>(null);
  let stepRun = $state<StepRun | null>(null);
  let agents = $state<Agent[]>([]);
  let status = $state<'loading' | 'ready' | 'error'>('loading');
  let problem = $state('');

  function chosen(runs: StepRun[]): StepRun | null {
    const withSession = runs.filter((run) => run.session_id || run.status === 'failed');
    const pool = withSession.length ? withSession : runs;
    return pool.findLast((run) => run.status === 'failed') ?? pool.at(-1) ?? null;
  }

  onMount(() => {
    let live = true;
    void (async () => {
      try {
        const loaded = await api.tasks.detail(target.taskId);
        const picked = chosen(loaded.step_runs);
        const hydrated = picked?.is_projection ? await api.tasks.stepRunDetail(picked.step_run_id) : picked;
        if (!live) return;
        detail = loaded;
        stepRun = hydrated;
        status = 'ready';
      } catch (caught) {
        if (!live) return;
        problem = asApiError(caught).message || 'Could not load the task.';
        status = 'error';
      }
    })();
    return () => { live = false; };
  });

  const note = $derived(status === 'loading' ? 'Loading details…'
    : status === 'error' ? `Could not load details: ${problem}`
    : target.reason ?? detail?.result_summary ?? (stepRun ? '' : 'This task recorded no steps.'));
  const heading = $derived(detail?.title ?? target.title ?? 'Task');
</script>

{#key stepRun?.step_run_id ?? status}
  <SessionLogsDrawer
    conversationId={stepRun?.conversation_id ?? stepRun?.session_id ?? ''}
    sessionId={stepRun?.session_id ?? ''}
    stepRunId={stepRun?.step_run_id ?? null}
    taskId={target.taskId}
    stepName={stepRun?.step_name ?? heading}
    {stepRun}
    initialTab="result"
    deliverableFreshness={detail?.deliverable_freshness}
    attempts={detail?.step_runs ?? []}
    {agents}
    {note}
    portalTarget={target.portalTarget ?? undefined}
    fullPageHref={`/tasks/${encodeURIComponent(target.taskId)}`}
    {onclose}
  />
{/key}
