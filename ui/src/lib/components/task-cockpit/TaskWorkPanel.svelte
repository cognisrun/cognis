<script module lang="ts">
  import type TaskWorkPanelBody from './TaskWorkPanelBody.svelte';
  let request: Promise<typeof TaskWorkPanelBody> | null = null;
  function loadPanel(): Promise<typeof TaskWorkPanelBody> {
    return request ??= import('./TaskWorkPanelBody.svelte')
      .then(module => module.default)
      .catch(error => { request = null; throw error; });
  }
</script>

<script lang="ts">
  import { onMount, untrack, type ComponentProps } from 'svelte';
  import TaskDeliverableResult from './TaskDeliverableResult.svelte';
  // showLatestStepOutput: only the task creator can load step documents
  // through the step-run endpoint, so other readers keep the placeholder.
  let { showLatestStepOutput = false, ...props }: Omit<ComponentProps<typeof TaskWorkPanelBody>, 'hideResult'>
    & { showLatestStepOutput?: boolean } = $props();
  const view = $derived(props.view ?? 'all');
  const inline = $derived(props.finalDeliverable
    && (!props.canonicalDeliverableId || props.finalDeliverable.deliverable_id === props.canonicalDeliverableId)
    ? props.finalDeliverable : null);
  // A branching workflow has no single step that owns the task result, so
  // until one is published show the newest current step document, labelled
  // with its step, instead of an empty placeholder. A failed or cancelled
  // task marks its step documents as partial output; show those too, with
  // that label.
  const latestStepOutput = $derived.by(() => {
    if (!showLatestStepOutput) return null;
    const freshnessOf = (run: (typeof props.stepRuns)[number]) => (
      run.deliverable_id ? run.deliverable_freshness?.[run.deliverable_id] ?? null : null
    );
    const candidates = props.stepRuns.filter((run) => {
      const freshness = freshnessOf(run);
      return run.superseded_by_step_run_id === null && (freshness?.state === 'current'
        || (freshness?.state === 'stale'
          && (freshness.replacement_status === 'failed' || freshness.replacement_status === 'cancelled')));
    });
    const run = candidates.reduce<(typeof candidates)[number] | null>((latest, item) => (
      !latest || (item.completed_at ?? item.updated_at ?? '') > (latest.completed_at ?? latest.updated_at ?? '')
        ? item : latest
    ), null);
    if (!run?.deliverable_id) return null;
    const document = run.deliverables.find((item) => item.deliverable_id === run.deliverable_id);
    return {
      deliverable_id: run.deliverable_id,
      step_run_id: run.step_run_id,
      format: document?.format ?? 'markdown',
      title: document?.title ?? null,
      content: '',
      heading: `Latest step output · ${run.step_name}`,
      task_freshness: freshnessOf(run),
    };
  });
  const result = $derived(props.outputPresentation?.deliverable_id
    ? {
      deliverable_id: props.outputPresentation.deliverable_id,
      step_run_id: props.outputPresentation.step_run_id,
      format: props.outputPresentation.format,
      title: props.outputPresentation.title,
      content: '',
      task_freshness: props.outputPresentation.freshness,
    }
    : props.outputPresentation === undefined ? inline : latestStepOutput);
  const showInline = $derived(view !== 'activity' && result !== null);
  const needsActivity = $derived(view !== 'deliverable' || !result);
  let Panel = $state.raw<typeof TaskWorkPanelBody | null>(null);
  let error = $state(false);
  let mounted = $state(false);
  let loading = false;
  async function load(): Promise<void> {
    if (Panel || loading) return;
    loading = true;
    error = false;
    try {
      const component = await loadPanel();
      if (mounted) Panel = component;
    } catch {
      if (mounted) error = true;
    } finally {
      loading = false;
    }
  }
  onMount(() => {
    mounted = true;
    return () => { mounted = false; };
  });
  $effect(() => {
    if (mounted && needsActivity) untrack(() => void load());
  });
</script>

{#if showInline && result}
  <TaskDeliverableResult {result} inline={inline?.deliverable_id === result.deliverable_id ? inline : null} stepRunId={result.step_run_id}
    taskFreshness={result.task_freshness}
    heading={'heading' in result ? result.heading : undefined}
    collapsedByDefault={props.deliverableCollapsedByDefault ?? true}
    loadDeliverableForStepRun={props.loadDeliverableForStepRun} />
{/if}
{#if needsActivity}
  {#if Panel}
    <Panel {...props} hideResult={showInline} />
  {:else if error}
    <div role="alert" class="text-sm text-secondary">
      <p>Could not load task activity.</p>
      <button type="button" class="text-accent" onclick={load}>Try again</button>
    </div>
  {:else}
    <p role="status" class="text-sm text-muted">Loading task activity…</p>
  {/if}
{/if}
