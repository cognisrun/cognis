<script lang="ts">
  /**
   * The detail of the one run a link names (`?action=<name>&run=<id>`, a failed action's notification).
   * It belongs to the document rather than to a button, so it opens for a row's button, for an action
   * the document has changed since, and for a run a later press followed.
   */
  import { onDestroy } from 'svelte';
  import ActionOutcomeDetail from './ActionOutcomeDetail.svelte';
  import ActionRunActions from '$lib/components/agent-fix/ActionRunActions.svelte';
  import { FAILED_RUN_STATUSES, failedOn, getActionsContext, type ActionRun } from './actions';
  import { getLiveContext } from './live-data';
  import { openTaskDetails } from '$lib/stores/taskDetails';

  let { documentId, action, runId, czech = false, portalTarget, onClose }: {
    documentId: string; action: string; runId: string; czech?: boolean; portalTarget?: HTMLElement; onClose: () => void;
  } = $props();
  const actions = getActionsContext();
  const state$ = actions?.state;
  const live = getLiveContext();
  let run = $state<ActionRun | null>(null);
  const label = $derived((state$ && $state$?.definitions[action]?.label) || run?.item_label || action);
  const failed = $derived(!!run && FAILED_RUN_STATUSES.has(run.status));
  function refresh(): void {
    void actions?.runtime?.reload();
    void live?.refresh?.();
  }
  // The button takes the data when it is on the page; one that is still loading takes it when it comes.
  let editing = $state(false);
  const setEdit = (edit: { run: ActionRun; reason: string } | null) => state$?.update((value) => ({ ...value, edit }));
  $effect(() => { if (editing && !(state$ && $state$?.edit)) onClose(); });
  onDestroy(() => setEdit(null));
  function technical(): void {
    if (!run?.task_id) return;
    onClose();
    openTaskDetails({ taskId: run.task_id, title: label, reason: run.error ?? '', portalTarget });
  }
</script>

<ActionOutcomeDetail kind={run?.error_source === 'document' ? 'refusal' : 'failure'} {label} {czech} {portalTarget} {onClose}
  message={!run || failed ? run?.error ?? null : ''} changed={run?.error_source === 'revision'}
  when={run && failed ? failedOn(run.completed_at ?? run.created_at, czech) : null}
  canInspect={!!(state$ && $state$?.canInspect) && failed && !!run?.task_id} onTechnical={technical}>
  {#snippet choices()}
    <ActionRunActions source={{ document_id: documentId, action, run_id: runId }} title={label} {czech} bind:run onFinished={refresh}
      onStarted={() => { editing = false; setEdit(null); }}
      onEdit={(entered: ActionRun, reason: string) => { setEdit({ run: entered, reason }); editing = true; }} />
    {#if editing}<p class="text-sm text-muted" role="status">{czech ? 'Tady údaje upravit nejde. Použij tlačítko v dokumentu.' : 'This cannot be changed here. Use the button in the document.'}</p>{/if}
  {/snippet}
</ActionOutcomeDetail>
