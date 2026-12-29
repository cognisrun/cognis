<script lang="ts">
  /**
   * Start agent work on a board row: the declared verbs as a choice, an optional instruction (also
   * where the person authorizes the agent to post), the agent when the board allows more than one,
   * and the line of what goes along. A task verb with declared pipelines offers them, and a switch per
   * stage that the agent may do without asking (docs/specs/work-board-v2.md §4, §9); the server
   * checks both again. A popover at the row on desktop, a sheet on a phone. Loaded lazily: only a
   * document owner's board ever opens it.
   *
   * The prompt owns one start attempt: a failure keeps it open with its text, and Start again reuses
   * the idempotency key, so a start whose reply was lost returns the work it began.
   */
  import { get } from 'svelte/store';
  import { closeWorkRun, sendToWorkItem, startRowWork, workAgents, workItemsFor, type WorkOriginRef } from '$lib/stores/workItems';
  import { openWorkMiniChat, workContextLine } from './work-mini-chat';
  import { verbStatesByRow } from './work-item-view';
  import Play from 'lucide-svelte/icons/play';
  import Paperclip from 'lucide-svelte/icons/paperclip';
  import AnchoredPanel from '$lib/components/ui/AnchoredPanel.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import SegmentedControl from '$lib/components/ui/SegmentedControl.svelte';
  import Select from '$lib/components/ui/Select.svelte';
  import type { ItemCopy } from '$lib/items/copy';
  import type { ItemWork, WorkPipeline, WorkVerb } from '$lib/items/types';
  import { slotVisible } from '$lib/items/view';

  let { anchor, rowAnchor, documentId, origin, blockId, rowKey, params, row, titleColumn, columnLabel, verbs, initialVerb = null, work, copy, onclose }: {
    anchor: HTMLElement;
    /** The row now (it may have re-rendered), for a mini chat of work already under way. */
    rowAnchor: () => HTMLElement | null;
    documentId: string;
    origin: WorkOriginRef;
    blockId: string;
    rowKey: string;
    params: Record<string, unknown>;
    row: Record<string, unknown>;
    titleColumn: string;
    columnLabel: (key: string) => string;
    /** The verbs this row offers. */
    verbs: WorkVerb[];
    /** The verb the row's button chose; else the first. */
    initialVerb?: string | null;
    work: ItemWork;
    copy: ItemCopy;
    onclose: () => void;
  } = $props();
  const agents = $derived(work.agents.map((agent) => (typeof agent === 'string' ? agent : agent.id)));
  const text_ = (value: unknown) => value === null || value === undefined ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value).trim();
  const rowTitle = $derived(text_(row[work.context.title_column ?? titleColumn]));
  /** "title · fields": what the server attaches from the row (cognis/core/rich_work.py). The agent also
   * gets the item's key, which says nothing to a person. */
  const attached = $derived.by(() => {
    const fields = (work.context.fields ?? []).filter((key) => text_(row[key])).map(columnLabel);
    return [rowTitle, ...(fields.length ? [fields.join(', ')] : [])].filter(Boolean).join(' · ');
  });

  // svelte-ignore state_referenced_locally
  let verbId = $state(verbs.find((entry) => entry.id === initialVerb)?.id ?? verbs[0]?.id ?? '');
  let text = $state('');
  // svelte-ignore state_referenced_locally
  let agentChoice = $state<string | null>(null);
  /** The person's pipeline choice ('' is the verb's own workflow); null keeps the first pipeline. */
  let pipelineChoice = $state<string | null>(null);
  /** Stage IDs switched to run without asking, per pipeline (the default until changed). */
  let authorized = $state<Record<string, string[]>>({});
  const attempt = crypto.randomUUID();
  let busy = $state(false);
  let error = $state('');
  const verb = $derived(verbs.find((entry) => entry.id === verbId) ?? verbs[0]);
  // Opened for the person's own words: the sheet is only about them, without the named verbs.
  // svelte-ignore state_referenced_locally
  const requestOnly = !!verbs.find((entry) => entry.id === initialVerb)?.request;
  const needsText = $derived(!!verb?.request);
  /** Pipelines a task verb can run on this row; the first is preselected. */
  const pipelines = $derived<WorkPipeline[]>(verb?.mode === 'task'
    ? (work.pipelines ?? []).filter((entry) => slotVisible({ when: entry.when ?? undefined }, row)) : []);
  const pipelineId = $derived(
    pipelineChoice === '' && verb?.workflow ? ''
      : pipelines.find((entry) => entry.id === pipelineChoice)?.id ?? pipelines[0]?.id ?? '');
  const pipeline = $derived(pipelines.find((entry) => entry.id === pipelineId) ?? null);
  // A pipeline may name its agent; the person can still pick another allowed one.
  const agentId = $derived(agentChoice ?? (pipeline?.agent && agents.includes(pipeline.agent) ? pipeline.agent : agents[0] ?? ''));
  const pipelineOptions = $derived([
    ...pipelines.map((entry) => ({ value: entry.id, label: entry.label })),
    ...(verb?.workflow ? [{ value: '', label: copy.pipelineStandard }] : []),
  ]);
  const stagesAllowed = $derived(pipeline ? (authorized[pipeline.id] ?? pipeline.authorize_default ?? []) : []);
  function toggleStage(stageId: string, on: boolean) {
    if (!pipeline) return;
    const next = new Set(stagesAllowed);
    if (on) next.add(stageId); else next.delete(stageId);
    authorized = { ...authorized, [pipeline.id]: pipeline.stages.map((stage) => stage.id).filter((id) => next.has(id)) };
  }
  const agentOptions = $derived(agents.map((id) => ({ value: id, label: $workAgents.get(id)?.name ?? id })));

  // Repeating a verb whose run waits for a reply or is done follows that run up by default: a message into the
  // run's own conversation. The server keeps one open run per row and verb, so "Start a new one" (offered for a
  // finished conversation only) closes the finished run first and then starts the verb as usual; a run that
  // waits can only be followed up.
  const rowRuns = workItemsFor(origin);
  const rowStates = $derived(verbStatesByRow($rowRuns, origin)[rowKey] ?? {});
  const existing = $derived(rowStates[verbId]?.phase === 'followup' ? rowStates[verbId].item : null);
  // Another device or window started a turn while this sheet was open: nothing is sent until it is over,
  // so the person's choice never turns into another one.
  const rowBusy = $derived(Object.values(rowStates).some((state) => state.phase === 'busy'));
  // The run the sheet first showed for a verb: if it is closed or replaced meanwhile, the message is not
  // turned into new work or sent to another run; the person closes the sheet and decides again.
  let pinned = $state<Record<string, string>>({});
  $effect(() => { if (existing && !pinned[verbId]) pinned = { ...pinned, [verbId]: existing.id }; });
  let picked = $state<'follow' | 'new' | null>(null);
  // Another request is usually about something else than the last one.
  const choice = $derived(picked ?? (verb?.request ? 'new' : 'follow'));
  let replacing = $state(false);
  const canStartNew = $derived(!!existing && existing.kind === 'conversation' && existing.state === 'done');
  const runGone = $derived(!!pinned[verbId] && !rowBusy && !replacing && existing?.id !== pinned[verbId]);
  const replace = $derived(canStartNew && choice === 'new');
  const following = $derived((!!existing && !replace) || runGone);

  /** Names the text as written: trying it again delivers nothing twice, and writing again is a new message. */
  let submission = crypto.randomUUID();
  async function sendFollowUp(run: NonNullable<typeof existing>, body: string) {
    busy = true;
    error = '';
    try {
      await sendToWorkItem(run.id, body, submission);
      onclose();
    } catch (caught) {
      busy = false;
      error = `${copy.followUpFailed}: ${(caught as Error).message}`;
    }
  }

  async function start() {
    if (busy || !verb || rowBusy || runGone || (verb.request && !text.trim())) return;
    const chosen = verb;
    const body = text.trim();
    if (existing && !replace) { await sendFollowUp(existing, body); return; }
    const agent = agents.length > 1 ? agentId : null;
    busy = true;
    error = '';
    try {
      if (existing) {
        // The finished run is closed before the new one starts; if the close fails nothing starts.
        replacing = true;
        await closeWorkRun(existing);
      }
      const reply = await startRowWork(documentId, origin, {
        block_id: blockId, key: rowKey, verb: chosen.id, idempotency_key: attempt, params,
        ...(body ? { text: body } : {}), ...(agent ? { agent_id: agent } : {}),
        ...(pipeline ? { pipeline: pipeline.id, authorize: stagesAllowed } : {}),
      }, { title: pipeline?.label ?? (chosen.request ? body.split('\n', 1)[0].slice(0, 90) : chosen.label), agent_id: agent ?? pipeline?.agent ?? agents[0] ?? null });
      onclose();
      if (reply.created) return;
      // Work already under way for this row and verb: show it instead of starting again.
      const name = reply.work_item.agent_id ? get(workAgents).get(reply.work_item.agent_id)?.name : undefined;
      void openWorkMiniChat(reply.work_item, rowAnchor() ?? anchor,
        { title: [chosen.label, name].filter(Boolean).join(' · '), context: workContextLine(reply.work_item) });
    } catch (caught) {
      busy = false;
      replacing = false;
      error = `${copy.startFailed}: ${(caught as Error).message}`;
    }
  }
  function keydown(event: KeyboardEvent) {
    if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) { event.preventDefault(); void start(); }
  }
</script>

{#snippet header()}
  <h2 class="min-w-0 flex-1 truncate text-sm font-semibold text-strong">{copy.startWorkOn(rowTitle)}</h2>
{/snippet}

<AnchoredPanel open label={copy.startWorkOn(rowTitle)} anchor={() => (anchor.isConnected ? [anchor.getBoundingClientRect()] : [])}
  onClose={onclose} {header} width={440} initialFocus="textarea" returnFocus={() => (anchor.isConnected ? anchor : null)}
  portalTarget={anchor.closest<HTMLElement>('[role="dialog"][aria-modal="true"]') ?? undefined} testId="start-work">
  <form class="start-work" onsubmit={(event) => { event.preventDefault(); void start(); }}>
    {#if verbs.length > 1 && !requestOnly}
      <SegmentedControl label={copy.startWork} value={verbId} options={verbs.map((entry) => ({ value: entry.id, label: entry.label }))}
        disabled={busy} onchange={(value) => { verbId = value; }} />
    {/if}
    {#if canStartNew}
      <SegmentedControl label={copy.followUp} value={choice}
        options={[{ value: 'follow', label: copy.followUpOn }, { value: 'new', label: copy.startNewRun }]}
        disabled={busy} onchange={(value) => { picked = value === 'new' ? 'new' : 'follow'; }} />
      {#if choice === 'new'}<p class="start-work-hint">{copy.newRunHint}</p>{/if}
    {:else if following}
      <p class="start-work-hint" data-testid="start-work-follow-up">{runGone ? copy.runClosed : copy.followUpOn}</p>
    {/if}
    {#if !following && pipelineOptions.length > 1}
      <div class="start-work-row" data-testid="start-work-pipeline">
        <span>{copy.pipeline}</span>
        <Select label={copy.pipeline} value={pipelineId} options={pipelineOptions} disabled={busy} onchange={(value) => { pipelineChoice = value; }} />
      </div>
    {/if}
    {#if pipeline && !following}
      <fieldset class="start-work-stages" data-testid="start-work-stages">
        <legend>{copy.authorize}</legend>
        <p class="start-work-hint">{copy.authorizeHint}</p>
        <ul>
          {#each pipeline.stages as stage (stage.id)}
            {@const allowed = stage.authorizable !== false}
            <li>
              <label for={`start-work-stage-${stage.id}`}>
                <span class="min-w-0">{stage.label}</span>
                {#if !allowed}<span class="start-work-hint">{copy.alwaysAsks}</span>{/if}
              </label>
              <input id={`start-work-stage-${stage.id}`} class="start-work-switch" type="checkbox" role="switch"
                checked={allowed && stagesAllowed.includes(stage.id)} disabled={busy || !allowed}
                onchange={(event) => toggleStage(stage.id, event.currentTarget.checked)} />
            </li>
          {/each}
        </ul>
      </fieldset>
    {/if}
    <label class="start-work-field">
      <span class="sr-only">{copy.instructions}</span>
      <textarea bind:value={text} oninput={() => { submission = crypto.randomUUID(); }} onkeydown={keydown} rows="4" maxlength={4000} disabled={busy} required={needsText}
        placeholder={needsText ? copy.requestPlaceholder : copy.instructionsPlaceholder}
        data-testid="start-work-text"></textarea>
    </label>
    {#if attached && !following}
      <p class="start-work-attached" data-testid="start-work-attached">
        <Paperclip size={14} aria-hidden="true" /><span class="min-w-0"><span class="font-semibold">{copy.attached}:</span> {attached}</span>
      </p>
    {/if}
    {#if error}<p class="start-work-error" role="alert">{error}</p>{/if}
    <div class="start-work-footer">
      {#if agents.length > 1 && !following}
        <Select label={copy.agent} value={agentId} options={agentOptions} disabled={busy} onchange={(value) => { agentChoice = value; }} />
      {/if}
      <span class="flex-1"></span>
      <Button variant="ghost" size="sm" onclick={onclose}>{copy.cancel}</Button>
      <Button type="submit" size="sm" disabled={busy || !verb || rowBusy || runGone || ((following || needsText) && !text.trim())} data-testid="start-work-submit">
        {#if following}{copy.followUpSend}{:else}<Play size={14} aria-hidden="true" />{verbs.length > 1 && verb && !verb.request ? verb.label : copy.start}{/if}
      </Button>
    </div>
  </form>
</AnchoredPanel>

<style>
  .start-work { display: flex; flex-direction: column; gap: .75rem; }
  .start-work-field textarea {
    display: block; width: 100%; min-height: 6.5rem; resize: vertical; padding: .5rem .625rem; border-radius: .625rem;
    font: inherit; font-size: .875rem; line-height: 1.4; color: rgb(var(--color-foreground));
    background: rgb(var(--color-surface)); border: 1px solid rgb(var(--color-control-border));
  }
  .start-work-field textarea:focus-visible { outline: 2px solid rgb(var(--color-accent)); outline-offset: 1px; }
  .start-work-attached {
    display: flex; align-items: flex-start; gap: .375rem; margin: 0; color: rgb(var(--color-muted)); font-size: .8125rem;
    overflow-wrap: anywhere;
  }
  .start-work-attached :global(svg) { flex: none; margin-top: .15rem; }
  .start-work-error { margin: 0; color: rgb(var(--color-danger)); font-size: .8125rem; }
  .start-work-row { display: flex; align-items: center; justify-content: space-between; gap: .75rem; font-size: .875rem; color: rgb(var(--color-foreground)); }
  .start-work-stages { margin: 0; padding: 0; border: 0; min-width: 0; }
  .start-work-stages legend { padding: 0; font-size: .8125rem; font-weight: 600; color: rgb(var(--color-foreground)); }
  .start-work-stages ul {
    margin: .375rem 0 0; padding: 0 .75rem; list-style: none; border-radius: .625rem; background: rgb(var(--color-surface));
    border: 1px solid rgb(var(--color-control-border));
  }
  .start-work-stages li { display: flex; align-items: center; gap: .75rem; min-height: 44px; font-size: .875rem; }
  .start-work-stages li + li { border-top: 1px solid rgb(var(--color-control-border)); }
  .start-work-stages label { display: flex; flex: 1; min-width: 0; flex-direction: column; color: rgb(var(--color-foreground)); }
  .start-work-hint { margin: .125rem 0 0; color: rgb(var(--color-muted)); font-size: .75rem; }
  /* A system switch: a 51 × 31 track with a 44 px hit area. */
  .start-work-switch {
    appearance: none; flex: none; position: relative; width: 51px; height: 31px; margin: 0; border-radius: 999px;
    background: rgb(var(--color-foreground) / .16); cursor: pointer; transition: background-color .2s;
  }
  .start-work-switch::before {
    content: ''; position: absolute; top: 2px; left: 2px; width: 27px; height: 27px; border-radius: 50%;
    background: rgb(var(--color-surface)); box-shadow: 0 1px 3px rgb(var(--color-foreground) / .25); transition: transform .2s;
  }
  .start-work-switch::after { content: ''; position: absolute; inset: -6.5px -3px; }
  .start-work-switch:checked { background: rgb(var(--color-success)); }
  .start-work-switch:checked::before { transform: translateX(20px); }
  .start-work-switch:focus-visible { outline: 2px solid rgb(var(--color-accent)); outline-offset: 2px; }
  .start-work-switch:disabled { opacity: .5; cursor: default; }
  @media (prefers-reduced-motion: reduce) { .start-work-switch, .start-work-switch::before { transition: none; } }
  .start-work-footer { display: flex; flex-wrap: wrap; align-items: center; gap: .5rem; }
  .start-work-footer :global(button[type="submit"]) { gap: .375rem; }
</style>
