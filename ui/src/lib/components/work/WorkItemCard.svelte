<script lang="ts">
  /**
   * One piece of work, live, where it started: who does it, its state and current step,
   * the actions the server offers (answer, approve/deny, retry, cancel, open) inline, and
   * the result once done. `compact` draws one line that expands on click; `row` draws a list
   * row (title, state and the actions on one line) for the dashboard's lists.
   */
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { goto } from '$app/navigation';
  import { actOnWorkItem, workAgents, type ShownWorkItem } from '$lib/stores/workItems';
  import { openWorkInWorkspace } from './work-opener';
  import { isWaitingAnswer, workCopy, workStateLabel, type WorkLanguage } from './work-item-view';

  let { item, now, language = 'en', compact = false, row = false, agentLabel = false, attention = null }: {
    item: ShownWorkItem; now: number; language?: WorkLanguage; compact?: boolean; row?: boolean;
    /** An action the work item cannot take inline (a credential form): its button opens it. */
    attention?: { id: string; title: string; open: (origin: HTMLElement) => void } | null;
    /** Row only: name the agent and the age under the title, as the dashboard's lists do. */
    agentLabel?: boolean;
  } = $props();

  const copy = $derived(workCopy(language));
  const status = $derived(workStateLabel(item, copy, now));
  const agent = $derived(item.agent_id ? $workAgents.get(item.agent_id) : undefined);
  let expanded = $state(false);
  const full = $derived(!compact || expanded);
  let busy = $state(false);
  let error = $state('');
  let note = $state('');

  async function act(action: 'answer' | 'approve' | 'deny' | 'retry' | 'cancel', input: { option?: string; note?: string } = {}) {
    if (busy) return;
    busy = true;
    error = '';
    try {
      await actOnWorkItem(item, action, input);
      note = '';
    } catch (failure) {
      error = `${copy.actionFailed}: ${(failure as Error).message}`;
    } finally {
      busy = false;
    }
  }
  function open() {
    if (!openWorkInWorkspace(item.open_url)) void goto(item.open_url);
  }
  const gate = $derived(item.waiting && item.waiting.kind !== 'question' && (item.actions.includes('approve') || item.actions.includes('deny')));
</script>

<article class="work-card" class:compact={!full} class:row data-work-item={item.id} data-work-state={item.optimistic ? 'starting' : item.state}
  aria-label={item.title}>
  {#if !full}
    <Button variant="ghost" size="sm" class="work-line" aria-expanded="false" title={copy.expand} onclick={() => { expanded = true; }}>
      <AgentAvatar name={agent?.name ?? item.title} avatarUrl={agent?.avatarUrl ?? null} draggable={false} class="h-5 w-5 shrink-0 rounded-md text-xs" />
      <span class="work-line-title">{item.title}</span>
      <span class="work-state tone-{status.tone}">{status.text}</span>
    </Button>
  {:else}
    <header class="work-head">
      <AgentAvatar name={agent?.name ?? item.title} avatarUrl={agent?.avatarUrl ?? null} draggable={false} class="h-7 w-7 shrink-0 rounded-lg text-xs" />
      {#if row}
        <div class="work-text" use:hscroll>{@render text()}</div>
      {:else}
        <div class="min-w-0 flex-1">{@render text()}</div>
      {/if}
      {#if row}{@render actions()}{/if}
      {#if compact}
        <Button variant="ghost" size="sm" onclick={() => { expanded = false; }}>{copy.collapse}</Button>
      {/if}
    </header>

    {#if item.state === 'waiting_for_you' && item.waiting?.prompt}
      <p class="work-prompt">{item.waiting.prompt}</p>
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

    {#if item.state === 'done' && (item.last_result?.summary || item.last_result?.deliverable_id)}
      <div class="work-result">
        {#if item.last_result?.summary}<p>{item.last_result.summary}</p>{/if}
        {#if item.last_result?.deliverable_id}
          <a class="work-chip" href={`/d/${encodeURIComponent(item.last_result.deliverable_id)}`}>{copy.result}</a>
        {/if}
      </div>
    {/if}

    {#if error}<p class="work-error" role="alert">{error}</p>{/if}

    {#if !row}{@render actions()}{/if}
  {/if}
</article>

{#snippet text()}
  {#if row}
    <Button variant="ghost" size="inline" class="work-open-title" title={copy.open} onclick={open}>{item.title}</Button>
  {:else}
    <p class="work-title">{item.title}</p>
  {/if}
  <p class="work-meta">
    <span class="work-state tone-{status.tone}" role="status">{status.text}</span>
    {#if agentLabel && agent}<span> · {agent.name}</span>{/if}
    {#if item.step && item.state !== 'done'}<span> · {copy.step} {item.step.index}/{item.step.count}: {item.step.name}</span>{/if}
  </p>
{/snippet}

{#snippet actions()}
  {#if row}
    <div class="work-actions" use:hscroll>{@render buttons()}</div>
  {:else}
    <div class="work-actions">{@render buttons()}</div>
  {/if}
{/snippet}

{#snippet buttons()}
      {#if gate && item.actions.includes('approve')}<Button size="sm" disabled={busy} onclick={() => act('approve')}>{copy.approve}</Button>{/if}
      {#if gate && item.actions.includes('deny')}<Button variant="secondary" size="sm" disabled={busy} onclick={() => act('deny')}>{copy.deny}</Button>{/if}
      {#if attention}<Button variant="secondary" size="sm" data-testid={`dashboard-attention-${attention.id}`} aria-label={`${attention.title} for ${item.title}`}
        onclick={(event) => attention.open(event.currentTarget as HTMLElement)}>{attention.title}</Button>{/if}
      {#if item.actions.includes('retry')}<Button variant="secondary" size="sm" disabled={busy} onclick={() => act('retry')}>{copy.retry}</Button>{/if}
      {#if item.actions.includes('open')}<Button variant="ghost" size="sm" onclick={open}>{copy.open}</Button>{/if}
      {#if item.actions.includes('cancel')}<Button variant="ghost" size="sm" disabled={busy} onclick={() => act('cancel')}>{copy.cancel}</Button>{/if}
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
  /* Title and meta keep one line each and scroll sideways together (use:hscroll) rather than being cut with an
     ellipsis. The actions stay in view beside them; they scroll on their own only when wider than the row. */
  .work-card.row .work-text { flex: 1 1 10rem; min-width: 0; }
  .work-card.row .work-meta, .work-card.row .work-state { white-space: nowrap; }
  .work-card.row .work-actions {
    flex-shrink: 0; flex-wrap: nowrap; max-width: 100%;
    /* Room for the buttons' focus rings, which the scroller would clip. */
    padding: 3px; margin: -3px;
  }
  .work-card :global(.work-open-title:hover) { background: transparent; }
  .work-card :global(.work-open-title) {
    display: block; width: max-content; min-height: 24px; line-height: 24px; white-space: nowrap;
    text-align: left; font-weight: 600; color: var(--work-text);
  }
  .work-card :global(.work-line) {
    display: flex; justify-content: flex-start; gap: .5rem; width: 100%; text-align: left; color: var(--work-text);
  }
  .work-line-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }
  .work-head { display: flex; align-items: flex-start; gap: .625rem; }
  .work-head .work-title { font-weight: 600; overflow-wrap: anywhere; }
  .work-meta { color: var(--work-muted); font-size: .8125rem; }
  .work-state { font-weight: 600; white-space: nowrap; }
  .tone-pending, .tone-neutral { color: var(--work-muted); }
  .tone-active { color: rgb(var(--color-accent)); }
  .tone-attention { color: rgb(var(--color-warning)); }
  .tone-success { color: rgb(var(--color-success)); }
  .tone-danger { color: rgb(var(--color-danger)); white-space: normal; }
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
  .work-result { display: flex; flex-direction: column; gap: .375rem; }
  .work-result p { overflow-wrap: anywhere; }
  .work-chip {
    align-self: flex-start; padding: .125rem .625rem; border-radius: 999px; font-weight: 600; font-size: .8125rem;
    background: color-mix(in srgb, var(--work-text) 8%, transparent); color: inherit;
  }
  .work-error { color: rgb(var(--color-danger)); font-size: .8125rem; }
</style>
