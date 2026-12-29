<script lang="ts">
  /**
   * What a person can do about a document button that did not go through, outside the button: in Needs
   * you, in a notification and in the document a notification opens. "Try again" runs the same data in
   * one tap; the row then says that it runs and how it ended. "Ask <agent> to fix it" is the same
   * request the button's own detail sends.
   */
  import { onDestroy, onMount } from 'svelte';
  import AgentFixActions from './AgentFixActions.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { actionRunOfNotification, newestAttempt, retryRun, type ActionRunRef } from '$lib/action-retry';
  import { fixRequestText, loadActionFix, sendActionFix, type ActionFix } from '$lib/agent-fix';
  import { FAILED_RUN_STATUSES, actionRunFinished, repeatQuestion, type ActionRun } from '$lib/components/rich/actions';
  import { conversationOpener, elementAnchor } from '$lib/feedback/conversation-opener';
  import type { InboxItem } from '$lib/types/api';

  let { source, title, czech = false, run = $bindable(null), onStarted, onFinished, onEdit }: {
    /** The run, or the notification that tells about it. Read once. */
    source: ActionRunRef | InboxItem;
    title: string;
    czech?: boolean;
    /** The newest attempt, for a surface that says more about it. */
    run?: ActionRun | null;
    onStarted?: () => void;
    onFinished?: (run: ActionRun) => void;
    /** Offers to change what was entered; also taken when the same data cannot run any more. */
    onEdit?: (run: ActionRun, reason: string) => void;
  } = $props();

  const POLL_MS = 3000;
  let documentId = '';
  let fix = $state<ActionFix | null>(null);
  let busy = $state(false);
  let error = $state('');
  let question = $state('');
  let followed = $state(false);
  let root = $state<HTMLElement>();
  let gone = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const openConversation = conversationOpener();
  const failed = $derived(!!run && FAILED_RUN_STATUSES.has(run.status));
  const active = $derived(!!run && !actionRunFinished(run.status));

  onMount(async () => {
    try {
      const target = 'run_id' in source ? source : await actionRunOfNotification(source);
      if (!target) return;
      documentId = target.document_id;
      show(await newestAttempt(documentId, target.run_id));
    } catch { /* The document or its run is not available: the row stays a plain link. */ }
  });
  onDestroy(() => { gone = true; clearTimeout(timer); });

  function show(next: ActionRun): void {
    if (gone) return;
    const ended = followed && actionRunFinished(next.status);
    run = next;
    if (FAILED_RUN_STATUSES.has(next.status)) {
      fix = null;
      void readFix(next.run_id);
    } else fix = null;
    if (ended) { followed = false; onFinished?.(next); }
    follow();
  }
  /** The agent request of one run; an answer for a run no longer shown is dropped. */
  async function readFix(runId: string): Promise<void> {
    const value = await loadActionFix(documentId, runId).catch(() => null);
    if (run?.run_id === runId && (value || fix?.state !== 'working')) fix = value;
  }
  // While the action runs or the agent works on it, the row follows.
  function follow(): void {
    clearTimeout(timer);
    if (gone || !run || !(active || fix?.state === 'working')) return;
    timer = setTimeout(async () => {
      const current = run!;
      try {
        if (actionRunFinished(current.status)) await readFix(current.run_id);
        else { show(await newestAttempt(documentId, current.run_id)); return; }
      } catch { /* The next read tries again. */ }
      follow();
    }, POLL_MS);
  }
  $effect(() => { if (fix?.state === 'working') follow(); });

  async function again(confirmed: boolean): Promise<void> {
    if (busy || !run) return;
    busy = true; error = ''; question = '';
    try {
      const started = await retryRun(documentId, run, confirmed);
      followed = true; onStarted?.();
      show(started);
    } catch (value) {
      question = repeatQuestion(value);
      if (!question) {
        error = value instanceof Error ? value.message : 'Could not start it.';
        if ((value as { code?: string }).code === 'invalid_inputs') onEdit?.(run, error);
      }
    } finally { busy = false; }
  }
  async function ask(): Promise<void> {
    if (busy || !run) return;
    busy = true; error = '';
    const runId = run.run_id;
    try {
      const sent = await sendActionFix(documentId, runId, fixRequestText(czech));
      if (run?.run_id === runId) fix = sent;
    }
    catch (value) { error = value instanceof Error ? value.message : 'Could not send.'; }
    finally { busy = false; }
  }
  function discuss(): void {
    if (!fix?.conversation_id || !openConversation) return;
    openConversation({
      conversationId: fix.conversation_id, anchor: elementAnchor(() => root), title, context: `${title}: ${fixRequestText(czech)}`,
    });
  }
</script>

{#if run}
  <div bind:this={root} class="flex w-full flex-col gap-2" data-testid="action-run-actions" data-status={run.status}>
    {#if active}<p class="text-sm text-secondary" role="status">{czech ? 'Běží…' : 'Running…'}</p>
    {:else if !failed}<p class="text-sm text-secondary" role="status">{czech ? 'Hotovo' : 'Done'}</p>
    {:else}
      {#if question}<p class="text-sm text-strong" role="alert">{question}</p>{/if}
      <div class="flex flex-wrap items-center gap-2">
        {#if run.can_retry}
          <Button size="sm" variant="secondary" disabled={busy} onclick={() => void again(!!question)}>
            {question ? (czech ? 'Spustit znovu' : 'Run it again') : (czech ? 'Zkusit znovu' : 'Try again')}
          </Button>
          {#if onEdit && Object.keys(run.inputs).length}
            <Button size="sm" variant="ghost" disabled={busy} onclick={() => onEdit?.(run!, '')}>{czech ? 'Upravit údaje' : 'Change what I entered'}</Button>
          {/if}
        {/if}
        {#if fix}
          <AgentFixActions agent={fix.agent_name ?? (czech ? 'agent' : 'the agent')} state={fix.state} canSend={fix.can_send} {czech} {busy}
            onFix={() => void ask()} onDiscuss={fix.conversation_id && openConversation ? discuss : undefined} />
        {/if}
      </div>
      {#if error}<p class="text-sm text-danger" role="alert">{error}</p>{/if}
    {/if}
  </div>
{/if}
