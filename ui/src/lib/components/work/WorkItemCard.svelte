<script lang="ts">
  /**
   * One piece of work, live, where it started: who does it, its state and current step,
   * the actions the server offers (answer, approve/deny, retry, cancel, open) inline, and
   * the result once done. `compact` draws one line that expands on click; `row` draws a list
   * row for the dashboard's lists: the row itself opens the work, so it has no Open or Cancel
   * button (the list owns those as secondary actions); only the answers the work waits for stay inline.
   * With `ontoggle` it is one entry of an item's timeline: the host decides which entries are open, and a
   * closed one says what was done, by whom, how it ended and when.
   */
  import ChevronDown from 'lucide-svelte/icons/chevron-down';
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import TodoProgressPopover from '$lib/components/TodoProgressPopover.svelte';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { visibleTodos } from '$lib/todos';
  import { goto } from '$app/navigation';
  import { actOnWorkItem, workAgents, type ShownWorkItem } from '$lib/stores/workItems';
  import type { WorkItemActionInput } from '$lib/types/api';
  import { openWorkInWorkspace } from './work-opener';
  import WorkResult from './WorkResult.svelte';
  import WorkStageStrip from './WorkStageStrip.svelte';
  import { isWaitingAnswer, workCopy, workCostLabel, workIsBusy, workKindLabel, workStatus, type WorkLanguage } from './work-item-view';

  let { item, now, language = 'en', compact = false, row = false, agentLabel = false, attention = null, onopen, thread = false,
    title = item.title, when = '', ontoggle, field = true, whole = false, seen = null }: {
    item: ShownWorkItem; now: number; language?: WorkLanguage; compact?: boolean; row?: boolean;
    /** Follow-up on the card: the latest question above the answer, and a field to ask the next one. */
    thread?: boolean;
    /** What was done, where the item's name is already above it ("Investigate"). */
    title?: string;
    /** Timeline entry: when it ended, and opening or closing it; an entry that must stay open passes no `ontoggle`. */
    when?: string;
    ontoggle?: () => void;
    /** With `thread`: the field for the next question. */
    field?: boolean;
    /** The whole result: the host scrolls. */
    whole?: boolean;
    /** The result still waits to be read: marks it as seen. */
    seen?: { label: string; run: () => void } | null;
    /** Open the work here instead of its page or window (a board row's mini chat). */
    onopen?: (anchor: HTMLElement) => void;
    /** An action the work item cannot take inline (a credential form): its button opens it. */
    attention?: { id: string; title: string; open: (origin: HTMLElement) => void } | null;
    /** Row only: name the agent and the age under the title, as the dashboard's lists do. */
    agentLabel?: boolean;
  } = $props();

  const copy = $derived(workCopy(language));
  const agent = $derived(item.agent_id ? $workAgents.get(item.agent_id) : undefined);
  const status = $derived(workStatus(item, copy, now, !!seen));
  const kind = $derived(workKindLabel(item, copy));
  const cost = $derived(workCostLabel(item.cost_usd, language));
  const todos = $derived(visibleTodos((item.todos ?? []).map((todo) => ({ ...todo, priority: 'medium' }))));
  // One line that changes in place: the todo the agent works on now.
  const doing = $derived(workIsBusy(item) ? todos.findIndex((todo) => todo.status === 'in_progress') : -1);
  let expanded = $state(false);
  const full = $derived(!compact || expanded);
  let busy = $state(false);
  let error = $state('');
  let note = $state('');

  async function act(action: 'answer' | 'approve' | 'deny' | 'retry' | 'cancel', input: WorkItemActionInput = {}) {
    if (busy) return;
    busy = true;
    error = '';
    try {
      await actOnWorkItem(item, action, input);
      note = '';
      draftEdit = null;
    } catch (failure) {
      error = `${copy.actionFailed}: ${(failure as Error).message}`;
    } finally {
      busy = false;
    }
  }
  function openFrom(from: HTMLElement) {
    if (onopen) { onopen(from); return; }
    if (!openWorkInWorkspace(item.open_url)) void goto(item.open_url);
  }
  function open(event: MouseEvent) { openFrom(event.currentTarget as HTMLElement); }
  // The follow-up (and the composer behind it) loads only for a card that asks for it.
  let FollowUp = $state<typeof import('./WorkFollowUp.svelte').default | null>(null);
  $effect(() => {
    if (thread && !FollowUp) void import('./WorkFollowUp.svelte').then((module) => { FollowUp = module.default; });
  });
  // The answer of a run that is working again (after a follow-up) is the previous one: it leaves until the new one lands.
  const result = $derived(item.last_result && !workIsBusy(item)
    && (item.last_result.summary || item.last_result.deliverable_id || item.last_result.attachments?.length) ? item.last_result : null);
  /** The first words of how it ended, for a closed entry. */
  const gist = $derived((status.reason || result?.summary || result?.deliverable_title || '').replace(/[*_`#>]+/g, '').replace(/\s+/g, ' ').trim().slice(0, 160));
  const gate = $derived(item.waiting && item.waiting.kind !== 'question' && (item.actions.includes('approve') || item.actions.includes('deny')));
  // A gate's draft: Post sends the shown text, Edit draft changes it first. The edit
  // belongs to the draft it was made on; a new draft (another pause) starts over.
  const draft = $derived(gate && item.waiting?.kind === 'gate' ? (item.waiting.draft ?? null) : null);
  // Post and Discard name the draft shown (draft_sha256), so a newer draft is a conflict.
  let draftEdit = $state<{ sha256: string; text: string } | null>(null);
  const editing = $derived(Boolean(draft && draftEdit && draftEdit.sha256 === draft.sha256));
  const draftChanged = $derived(Boolean(draft && editing && draftEdit && draftEdit.text !== draft.text));
  function post() {
    if (!draft) return;
    void act('approve', {
      draft_sha256: draft.sha256,
      ...(draftChanged && draftEdit ? { draft_text: draftEdit.text } : {}),
    });
  }
</script>

<article class="work-card" class:compact={!full} class:row data-work-item={item.id} data-work-state={item.optimistic ? 'starting' : item.state}
  aria-label={item.title}>
  {#if !full && ontoggle}
    <Button variant="ghost" size="inline" class="work-row-open work-entry-line" aria-expanded="false" onclick={ontoggle}>
      <AgentAvatar name={agent?.name ?? item.title} avatarUrl={agent?.avatarUrl ?? null} draggable={false} class="h-7 w-7 shrink-0 rounded-lg text-xs" />
      <span class="work-text">
        <span class="work-title">{title}</span>
        <span class="work-meta"><span class="work-state tone-{status.tone}">{status.text}</span>{[agent?.name, when].filter(Boolean).map((part) => ` · ${part}`).join('')}</span>
        {#if gist}<span class="work-meta work-gist">{gist}</span>{/if}
      </span>
      <ChevronDown size={16} aria-hidden="true" class="work-chevron" />
    </Button>
  {:else if !full}
    <Button variant="ghost" size="sm" class="work-line" aria-expanded="false" title={copy.expand} onclick={() => { expanded = true; }}>
      <AgentAvatar name={agent?.name ?? item.title} avatarUrl={agent?.avatarUrl ?? null} draggable={false} class="h-5 w-5 shrink-0 rounded-md text-xs" />
      <span class="work-line-title">{item.title}</span>
      <span class="work-state tone-{status.tone}" class:strong={status.id === 'waiting'}>{status.text}</span>
    </Button>
  {:else}
    <header class="work-head">
      {#if row}
        <Button variant="ghost" size="inline" class="work-row-open" aria-label={item.title} onclick={open}>
          <AgentAvatar name={agent?.name ?? item.title} avatarUrl={agent?.avatarUrl ?? null} draggable={false} class="h-7 w-7 shrink-0 rounded-lg text-xs" />
          <span class="work-text">{@render text()}</span>
        </Button>
        {#if todos.length}
          <TodoProgressPopover {todos} size="sm" class="shrink-0 text-success" label={`${item.title} todo progress`} />
        {/if}
        {@render actions()}
      {:else}
        <AgentAvatar name={agent?.name ?? item.title} avatarUrl={agent?.avatarUrl ?? null} draggable={false} class="h-7 w-7 shrink-0 rounded-lg text-xs" />
        <div class="min-w-0 flex-1">{@render text()}</div>
      {/if}
      {#if ontoggle}
        <Button variant="ghost" size="icon-mobile" class="work-entry-close" aria-expanded="true" aria-label={`${copy.collapse}: ${title}`} onclick={ontoggle}><ChevronDown size={16} aria-hidden="true" /></Button>
      {:else if compact}
        <Button variant="ghost" size="sm" onclick={() => { expanded = false; }}>{copy.collapse}</Button>
      {/if}
    </header>

    {#if item.stages?.length}<WorkStageStrip stages={item.stages} {copy} />{/if}
    {#if (item.state === 'waiting_for_you' || item.waiting?.kind === 'watch') && item.waiting?.prompt}
      <p class="work-prompt">{item.waiting.prompt}</p>
    {/if}
    {#if draft}
      <div class="work-draft" data-testid="work-draft">
        <span class="work-draft-label">{copy.draft}{#if draftChanged} · {copy.draftEdited}{/if}</span>
        {#if editing && draftEdit}
          <textarea class="work-input work-draft-text" bind:value={draftEdit.text} aria-label={copy.draft} disabled={busy}></textarea>
          {#if draftChanged}
            <Button variant="ghost" size="sm" disabled={busy} onclick={() => { if (draftEdit && draft) draftEdit = { ...draftEdit, text: draft.text }; }}>{copy.resetDraft}</Button>
          {/if}
        {:else}
          <p class="work-draft-text">{draft.text}</p>
        {/if}
      </div>
    {/if}
    {#if isWaitingAnswer(item)}
      <form class="work-answer" onsubmit={(event) => { event.preventDefault(); if (note.trim()) void act('answer', { note: note.trim() }); }}>
        {#if item.waiting?.options.length}
          <div class="work-options">
            {#each item.waiting.options as option (option)}
              <Button variant="secondary" size="sm" disabled={busy} onclick={() => act('answer', { option })}>{option}</Button>
            {/each}
          </div>
        {/if}
        <div class="work-reply">
          <input class="work-input" bind:value={note} placeholder={copy.answerPlaceholder} aria-label={copy.answer} disabled={busy} maxlength={4000} />
          <Button type="submit" size="sm" disabled={busy || !note.trim()}>{copy.send}</Button>
        </div>
      </form>
    {/if}

    {#if thread && FollowUp}
      <FollowUp {item} {language} {title} {field}>{@render answer()}</FollowUp>
    {:else}
      {@render answer()}
    {/if}

    {#if error}<p class="work-error" role="alert">{error}</p>{/if}

    {#if !row}{@render actions()}{/if}
  {/if}
</article>

{#snippet answer()}
  {#if result}<WorkResult {result} {language} onopen={openFrom} {whole} label={`${copy.result}: ${title}`} />{/if}
{/snippet}

{#snippet text()}
  <span class={row ? 'work-title work-title-row' : 'work-title'}>{title}</span>
  <span class="work-meta">
    <span class="work-state tone-{status.tone}" class:strong={status.id === 'waiting'} role={row ? undefined : 'status'}>{status.text}</span>{#if status.reason}<span class="work-reason">: {status.reason}</span>{/if}
    {#if agentLabel && agent}<span> · {agent.name}</span>{/if}
    {#if item.step && item.state !== 'done'}<span> · {copy.step} {item.step.index}/{item.step.count}: {item.step.name}</span>{/if}
    {#if when}<span> · {when}</span>{/if}
    {#if row}<span class="work-kind" data-testid="work-kind"> · {kind}</span>{/if}
    {#if cost}<span data-testid="work-cost"> · <abbr title={copy.costEstimate}>{cost}</abbr></span>{/if}
  </span>
  {#if !row && doing >= 0}<span class="work-meta work-gist" data-testid="work-doing">{doing + 1}/{todos.length} {todos[doing].content}</span>{/if}
{/snippet}

{#snippet actions()}
  {#if row}
    <div class="work-actions" use:hscroll>{@render buttons()}</div>
  {:else}
    <div class="work-actions">{@render buttons()}</div>
  {/if}
{/snippet}

{#snippet buttons()}
      {#if draft}
        {#if item.actions.includes('approve')}<Button size="sm" disabled={busy} onclick={post}>{copy.post}</Button>{/if}
        {#if draft.editable && !editing && item.actions.includes('approve')}
          <Button variant="secondary" size="sm" disabled={busy} onclick={() => { draftEdit = { sha256: draft.sha256, text: draft.text }; }}>{copy.editDraft}</Button>
        {/if}
        {#if item.actions.includes('deny')}<Button variant="secondary" size="sm" disabled={busy} onclick={() => act('deny', { draft_sha256: draft.sha256 })}>{copy.discard}</Button>{/if}
      {:else}
        {#if gate && item.actions.includes('approve')}<Button size="sm" disabled={busy} onclick={() => act('approve')}>{copy.approve}</Button>{/if}
        {#if gate && item.actions.includes('deny')}<Button variant="secondary" size="sm" disabled={busy} onclick={() => act('deny')}>{copy.deny}</Button>{/if}
      {/if}
      {#if attention}<Button variant="secondary" size="sm" data-testid={`dashboard-attention-${attention.id}`} aria-label={`${attention.title} for ${item.title}`}
        onclick={(event) => attention.open(event.currentTarget as HTMLElement)}>{attention.title}</Button>{/if}
      <!-- A row opens on tap; Retry, Cancel and Open full page are the list's secondary actions. -->
      {#if !row}
        {#if seen}<Button variant="secondary" size="sm" onclick={seen.run}>{seen.label}</Button>{/if}
        {#if item.actions.includes('retry')}<Button variant="secondary" size="sm" disabled={busy} onclick={() => act('retry')}>{copy.retry}</Button>{/if}
        {#if item.actions.includes('open')}<Button variant="ghost" size="sm" onclick={open}>{!onopen ? copy.open : item.kind === 'task' ? copy.openTask : copy.openConversation}</Button>{/if}
        {#if item.actions.includes('cancel')}<Button variant="ghost" size="sm" disabled={busy} onclick={() => act('cancel')}>{copy.cancel}</Button>{/if}
      {/if}
{/snippet}

<style>
  .work-card {
    --work-text: var(--rich-text, rgb(var(--color-foreground)));
    --work-muted: var(--rich-muted, rgb(var(--color-muted)));
    display: flex; flex-direction: column; gap: .5rem;
    padding: .625rem .75rem; border-radius: .75rem;
    background: color-mix(in srgb, var(--work-text) 4%, transparent);
    border: 1px solid color-mix(in srgb, var(--work-text) 10%, transparent);
    color: var(--work-text); font-size: .875rem;
  }
  .work-card.compact { padding: 0; background: transparent; border-color: transparent; }
  .work-card.row { padding: .625rem .75rem; border-radius: 0; background: transparent; border-color: transparent; }
  .work-card.row:hover { background: color-mix(in srgb, var(--work-text) 5%, transparent); }
  .work-card.row .work-head { align-items: center; flex-wrap: wrap; row-gap: .375rem; }
  /* The whole row opens the work: one button holds avatar, title (up to two lines) and the quiet meta line. */
  .work-card :global(.work-row-open) {
    display: flex; flex: 1 1 10rem; min-width: 0; align-items: center; justify-content: flex-start; gap: .625rem;
    text-align: left; color: var(--work-text); font-weight: 400;
  }
  .work-card :global(.work-row-open:hover) { background: transparent; }
  .work-card.row .work-text { display: flex; flex: 1; flex-direction: column; min-width: 0; }
  .work-card.row .work-title-row {
    display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2; overflow: hidden;
    overflow-wrap: anywhere; font-weight: 600;
  }
  .work-kind { color: var(--work-muted); font-weight: 400; }
  .work-card.row .work-actions {
    flex-shrink: 0; flex-wrap: nowrap; max-width: 100%;
    /* Room for the buttons' focus rings, which the scroller would clip. */
    padding: 3px; margin: -3px;
  }
  .work-card :global(.work-line) {
    display: flex; justify-content: flex-start; gap: .5rem; width: 100%; text-align: left; color: var(--work-text);
  }
  .work-line-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }
  .work-head { display: flex; align-items: flex-start; gap: .625rem; }
  .work-head .work-title { font-weight: 600; overflow-wrap: anywhere; }
  .work-title { display: block; }
  .work-text { flex: 1; min-width: 0; }
  .work-card :global(.work-entry-line) { flex: none; width: 100%; min-height: 44px; padding: .375rem .75rem; white-space: normal; }
  .work-gist { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .work-card :global(.work-chevron) { flex: none; color: var(--work-muted); }
  .work-card :global(.work-entry-close) { flex: none; margin: -.5rem -.5rem -.5rem 0; transform: rotate(180deg); }
  .work-meta { display: block; color: var(--work-muted); font-size: .8125rem; }
  .work-state { font-weight: 500; white-space: nowrap; }
  /* Work that waits for the person stands out from work that runs or is over. */
  .work-state.strong { font-weight: 650; }
  .work-reason { overflow-wrap: anywhere; }
  .tone-neutral { color: var(--work-muted); }
  .tone-active { color: rgb(var(--color-accent)); }
  .tone-attention { color: rgb(var(--color-warning)); }
  .tone-success { color: rgb(var(--color-success)); }
  .tone-danger { color: rgb(var(--color-danger)); }
  .work-prompt { overflow-wrap: anywhere; }
  .work-answer { display: flex; flex-direction: column; gap: .5rem; }
  .work-options, .work-actions { display: flex; flex-wrap: wrap; gap: .375rem; }
  .work-actions:empty { display: none; }
  .work-reply { display: flex; gap: .375rem; }
  .work-input {
    flex: 1; min-width: 0; min-height: 2rem; padding: .25rem .625rem; border-radius: .5rem; font: inherit;
    background: var(--rich-surface-solid, rgb(var(--color-surface))); color: inherit;
    border: 1px solid color-mix(in srgb, var(--work-text) 16%, transparent);
  }
  .work-error { color: rgb(var(--color-danger)); font-size: .8125rem; }
  .work-draft { display: flex; flex-direction: column; align-items: flex-start; gap: .375rem; }
  .work-draft-label { color: var(--work-muted); font-size: .75rem; font-weight: 600; }
  .work-draft-text {
    align-self: stretch; max-height: 16rem; overflow-y: auto; white-space: pre-wrap; overflow-wrap: anywhere;
    padding: .5rem .625rem; border-radius: .5rem;
    background: color-mix(in srgb, var(--work-text) 4%, transparent);
  }
  textarea.work-draft-text { min-height: 8rem; resize: vertical; }
</style>
