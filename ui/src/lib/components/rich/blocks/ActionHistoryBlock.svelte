<script lang="ts">
  /**
   * `action_history`: what the reader did here recently, newest first, with Undo where the
   * action declares an inverse that can still run, else why it cannot.
   */
  import Undo2 from 'lucide-svelte/icons/undo-2';
  import Button from '$lib/components/ui/Button.svelte';
  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import ToastViewport from '$lib/components/ToastViewport.svelte';
  import RichEmptyState from '../RichEmptyState.svelte';
  import { getActionsContext, type ActionRun, type PendingAction } from '../actions';
  import { getRichViewerContext } from '../viewer-context';
  import { resolveNumberFormat } from '$lib/rich-value-format';
  import { timeZone } from '$lib/rich-chart-time';
  import { addUndoBar } from '$lib/stores/toasts';
  import { statusPresentation } from '$lib/status';
  import { shortWhen } from '$lib/items/clock';
  import { itemCopy, type ItemLanguage } from '$lib/items/copy';
  import type { RichBlock } from '$lib/rich-deliverable';

  let { block }: { block: RichBlock } = $props();
  const actions = getActionsContext();
  const actionState = actions?.state;
  const viewer = getRichViewerContext();
  const language: ItemLanguage = $derived(viewer?.language()
    ?? (resolveNumberFormat(viewer?.numberFormat(), undefined).locale?.toLowerCase().startsWith('cs') ? 'cs' : 'en'));
  const copy = $derived(itemCopy(language));
  const zone = $derived(timeZone(viewer?.timezone()));
  const limit = $derived(Math.min(50, Math.max(1, Number(block.limit) || 10)));
  const only = $derived(Array.isArray(block.actions) ? block.actions.map(String) : undefined);
  const definitions = $derived(($actionState?.definitions && Object.keys($actionState.definitions).length ? $actionState.definitions : viewer?.actions()) ?? {});

  let runs = $state<ActionRun[]>([]);
  let cursor = $state<string | null>(null);
  let loading = $state(false);
  let loaded = $state(false);
  let error = $state('');
  let undoing = $state<string | null>(null);
  let generation = 0;

  async function load(more = false) {
    const runtime = actions?.runtime;
    if (!runtime) return;
    const epoch = ++generation;
    loading = true;
    try {
      const page = await runtime.history({ mine: true, limit, cursor: more ? cursor ?? undefined : undefined, action: only });
      if (epoch !== generation) return;
      runs = more ? [...runs, ...page.items.filter((run) => !runs.some((known) => known.run_id === run.run_id))] : page.items;
      cursor = page.next_cursor ?? null;
      error = '';
      loaded = true;
    } catch (failure) {
      if (epoch === generation) error = (failure as Error).message;
    } finally {
      if (epoch === generation) loading = false;
    }
  }
  // Reload the first page when the runtime appears and whenever a run is added or changes state.
  const signature = $derived(($actionState?.items ?? []).map((run) => `${run.run_id}:${run.status}`).join());
  $effect(() => {
    void signature; void $actionState?.canAct;
    void load();
  });

  const STATES: Record<string, 'completed' | 'running' | 'failed' | 'cancelled'> = {
    completed: 'completed', queued: 'running', running: 'running', waiting: 'running', failed: 'failed', error: 'failed',
    rejected: 'failed', denied: 'failed', cancelled: 'cancelled',
  };
  function stateLabel(run: ActionRun) {
    const state = STATES[run.status] ?? 'running';
    return state === 'completed' ? (run.undo_of ? copy.undone : copy.completed) : state === 'failed' ? copy.failed : state === 'cancelled' ? copy.cancelled : copy.running;
  }
  function when(run: ActionRun) {
    const at = Date.parse(run.created_at);
    return Number.isFinite(at) ? shortWhen(at, Date.now(), zone, language) : '';
  }
  /** Resolves with the inverse's outcome once the runtime settled it (completed and shown, or failed). */
  function settled(pendingId: string): Promise<PendingAction | null> {
    return new Promise((resolve) => {
      if (!actionState) { resolve(null); return; }
      let stop = () => {};
      let done = false;
      stop = actionState.subscribe((value) => {
        const item = value.pending.find((entry) => entry.id === pendingId);
        if (done || (item && item.phase !== 'saved' && item.phase !== 'failed')) return;
        done = true;
        queueMicrotask(() => stop());
        resolve(item ?? null);
      });
      if (done) stop();
    });
  }
  async function undo(run: ActionRun) {
    const runtime = actions?.runtime;
    if (!runtime || !run.undo) return;
    undoing = run.run_id;
    const label = run.item_label ?? '';
    const fail = (message: string, retry: boolean) => addUndoBar(`${label ? `${label}. ` : ''}${message}`, {
      title: `${copy.failed}:`, variant: 'error', action: retry ? { label: copy.retry, run: () => void undo(run) } : undefined,
    });
    const pending = runtime.begin(run.undo.run, { __undo: run.run_id }, {});
    try {
      // The server takes the inverse's inputs and params from the original run.
      await runtime.run(run.undo.run, {}, {}, crypto.randomUUID(), pending, { undo_of: run.run_id });
    } catch (failure) {
      runtime.discard(pending);
      fail((failure as Error).message, true);
      undoing = null;
      return;
    }
    const outcome = await settled(pending);
    // Without an outcome (a revision reset the runtime) the reloaded history shows the run's state.
    if (outcome?.phase === 'failed' && !outcome.committed) fail(outcome.error, true);
    else if (outcome?.committed) addUndoBar(`${label ? `${label}. ` : ''}${copy.savedUnseen}`, { title: `${copy.undone}:`, variant: 'error' });
    else if (outcome) addUndoBar(label, { title: `${copy.undone}:` });
    undoing = null;
    await load();
  }
</script>

<ToastViewport local />
<section class="rich-action-history" data-rich-block-type="action_history" aria-busy={loading}>
  {#if block.title}<h4>{block.title}</h4>{/if}
  {#if block.description}<p class="history-description">{block.description}</p>{/if}
  {#if error}<p class="history-error" role="alert">{error}</p>{/if}
  {#if loaded && !runs.length}
    <RichEmptyState empty={block.empty} fallback={copy.historyEmpty} />
  {:else if runs.length}
    <ol class="history-list">
      {#each runs as run (run.run_id)}
        <li class="history-row" data-run-id={run.run_id} data-run-status={run.status}>
          <span class="history-time">{when(run)}</span>
          <span class="history-what">
            <span class="history-action">{definitions[run.action]?.label ?? run.action}</span>
            {#if run.item_label}<span class="history-item">{run.item_label}</span>{/if}
          </span>
          <span class="history-state"><StatusBadge status={STATES[run.status] ?? 'running'} presentation={{ ...statusPresentation(STATES[run.status] ?? 'running'), label: stateLabel(run) }} /></span>
          <span class="history-undo">
            {#if run.undo?.available}
              <Button variant="secondary" size="sm" class="history-undo-button" disabled={undoing !== null} onclick={() => undo(run)}>
                <Undo2 size={15} aria-hidden="true" />{copy.undo}
              </Button>
            {:else if run.undo?.reason}
              <span class="history-reason">{copy.undoGone[run.undo.reason]}</span>
            {/if}
          </span>
        </li>
      {/each}
    </ol>
    {#if cursor}
      <div class="history-more"><Button variant="ghost" size="sm" disabled={loading} onclick={() => load(true)}>{copy.loadMore}</Button></div>
    {/if}
  {/if}
</section>

<style>
  .rich-action-history { display: flex; flex-direction: column; gap: var(--rich-space-2, .5rem); font-family: var(--rich-font-sans, inherit); color: var(--rich-text); }
  h4 { margin: 0; }
  .history-description { margin: 0; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm, .875rem); }
  .history-error { margin: 0; color: var(--rich-tone-danger-fg); font-size: var(--rich-fs-sm, .875rem); }
  .history-list {
    margin: 0; padding: 0; list-style: none; overflow: hidden; border-radius: var(--rich-radius-card, .875rem);
    background: var(--rich-surface-solid); box-shadow: var(--rich-shadow-surface);
  }
  .history-row {
    display: grid; grid-template-columns: 4.5rem minmax(0, 1fr) auto auto; align-items: center; gap: .75rem;
    min-height: 3.25rem; padding: .375rem .75rem; border-top: 1px solid var(--rich-line);
  }
  .history-row:first-child { border-top: 0; }
  .history-time { color: var(--rich-muted); font-size: var(--rich-fs-xs, .75rem); font-variant-numeric: tabular-nums; }
  .history-what { display: flex; flex-direction: column; min-width: 0; }
  .history-action { font-weight: var(--rich-fw-semibold, 600); font-size: var(--rich-fs-sm, .875rem); }
  .history-item { color: var(--rich-text-secondary); font-size: var(--rich-fs-sm, .875rem); overflow-wrap: anywhere; }
  .history-reason { color: var(--rich-muted); font-size: var(--rich-fs-xs, .75rem); }
  .history-undo :global(.history-undo-button) { gap: .3rem; min-height: 44px; }
  .history-more { display: flex; justify-content: center; }
  .history-more :global(button) { min-height: 44px; }
  @media (max-width: 560px) {
    .history-row { grid-template-columns: minmax(0, 1fr) auto; grid-template-areas: 'what undo' 'meta undo'; row-gap: .125rem; }
    .history-what { grid-area: what; }
    .history-time { grid-area: meta; }
    .history-state { display: none; }
    .history-undo { grid-area: undo; }
  }
</style>
