<script lang="ts">
  /**
   * A follow-up right on the work card: what the person asked after the first answer (the latest
   * question above the answer, earlier exchanges folded under "N earlier"), and one field to ask
   * the next question. The field is the mini chat's own composer, sending through the work item
   * (`POST /work-items/{id}/send`): it continues the run's own conversation, never a new one.
   * While the agent works the field is disabled; the item's push brings the answer into the card.
   * Work that finished as a task takes no message: it offers to continue in a task chat instead.
   */
  import type { Snippet } from 'svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import SurfaceComposer from '$lib/components/chat-surface/SurfaceComposer.svelte';
  import { api } from '$lib/api/client';
  import { chatV2Api } from '$lib/chat-v2/api';
  import { holdConversation } from '$lib/chat-v2/conversation-controller.svelte';
  import { openMiniChat } from '$lib/chat/mini-chat';
  import type { ShownWorkItem } from '$lib/stores/workItems';
  import WorkResult from './WorkResult.svelte';
  import { workOpenTarget } from './work-opener';
  import { workCopy, workIsBusy, type WorkLanguage } from './work-item-view';
  import { workThread, type WorkThread } from './work-thread';

  let { item, language = 'en', title = '', field = true, children }: {
    item: ShownWorkItem;
    language?: WorkLanguage;
    /** Names the chat a task continuation opens. */
    title?: string;
    /** Whether this is the place to ask on; false shows the exchange only. */
    field?: boolean;
    /** The latest answer: it sits between the question and the field. */
    children?: Snippet;
  } = $props();

  const copy = $derived(workCopy(language));
  const target = $derived(workOpenTarget(item.open_url));
  const conversationId = $derived(item.kind === 'conversation' && target?.kind === 'conversation' ? target.id : null);
  // A work item keeps its kind, so whether it has a conversation to hold is settled when the card is made.
  // svelte-ignore state_referenced_locally
  const held = item.kind === 'conversation' ? holdConversation(() => conversationId ?? '') : null;
  const canSend = $derived(item.actions.includes('send') && !item.optimistic);
  const busy = $derived(workIsBusy(item));
  // A finished task has no conversation of its own to continue; the platform's task chat is its follow-up.
  // The server offers `continue` to the task's owner only, so a project reader never sees the button.
  const continuesAsChat = $derived(item.kind === 'task' && item.actions.includes('continue'));

  let thread = $state<WorkThread>({ earlier: [], question: null });
  let showEarlier = $state(false);
  // The item changes (state, result) whenever the conversation took a turn, so the thread reads again then.
  $effect(() => {
    const id = conversationId;
    void item.updated_at;
    if (!id) return;
    const abort = new AbortController();
    chatV2Api.snapshot(id, { signal: abort.signal }).then((snapshot) => {
      thread = workThread(snapshot.timeline.items);
    }).catch(() => { /* The thread stays as it was; the result above is still the latest answer. */ });
    return () => abort.abort();
  });

  let expanded = $state(false);
  let focusRequest = $state<string | null>(null);
  // A message that was taken (the agent works on it now) folds the composer back to its one line.
  $effect(() => { if (!canSend) expanded = false; });
  function expand() {
    expanded = true;
    focusRequest = `${Date.now()}`;
  }
  let continuing = $state(false);
  let error = $state('');
  async function continueInChat(anchor: HTMLElement) {
    if (continuing || target?.kind !== 'task') return;
    continuing = true;
    error = '';
    try {
      const chat = await api.tasks.chat(target.id);
      openMiniChat({
        href: `/chat/${encodeURIComponent(chat.conversation_id)}`, title: title || item.title,
        anchor: { rects: () => (anchor.isConnected ? [anchor.getBoundingClientRect()] : []), focus: () => (anchor.isConnected ? anchor : null) },
      });
    } catch (failure) {
      error = `${copy.actionFailed}: ${(failure as Error).message}`;
    } finally {
      continuing = false;
    }
  }
</script>

<div class="work-thread" data-testid="work-follow-up">
  {#if thread.question}
    {#if thread.earlier.length}
      <Button variant="ghost" size="sm" class="work-earlier" aria-expanded={showEarlier} data-testid="work-thread-earlier"
        onclick={() => { showEarlier = !showEarlier; }}>{copy.earlier(thread.earlier.length)}</Button>
      {#if showEarlier}
        <ol class="work-earlier-list" data-testid="work-thread-earlier-list">
          {#each thread.earlier as message (message.id)}
            <li class={`work-turn ${message.role}`}>
              {#if message.role === 'user'}<p class="work-you"><span>{copy.you}</span> {message.content}</p>
              {:else}<WorkResult result={{ summary: message.content }} {language} />{/if}
            </li>
          {/each}
        </ol>
      {/if}
    {/if}
    <p class="work-you" data-testid="work-thread-question"><span>{copy.you}</span> {thread.question.content}</p>
  {/if}
  {@render children?.()}
</div>

{#if !field}<!-- the exchange only -->
{:else if continuesAsChat}
  <Button variant="secondary" size="sm" class="work-continue" data-testid="work-continue-chat" disabled={continuing}
    onclick={(event) => void continueInChat(event.currentTarget as HTMLElement)}>{copy.continueInChat}</Button>
  {#if error}<p class="work-error" role="alert">{error}</p>{/if}
{:else if item.kind === 'conversation' || canSend}
  {#if expanded && canSend}
    <SurfaceComposer class="work-follow-composer" conversationId={conversationId ?? item.id} workItemId={item.id}
      controller={held?.controller ?? null} {focusRequest} placeholder={copy.followUpPlaceholder}
      composerAriaLabel={copy.followUp} composerTestId="work-follow-up-composer" sendAriaLabel={copy.followUp}
      drainOnOpen={false} />
  {:else}
    <Button variant="secondary" size="sm" class="work-follow-field" data-testid="work-follow-up-field" disabled={!canSend}
      aria-label={copy.followUp} onclick={expand}>{copy.followUpPlaceholder}</Button>
  {/if}
{/if}

<style>
  .work-thread { display: flex; flex-direction: column; gap: .375rem; min-width: 0; }
  .work-thread :global(.work-earlier) { align-self: flex-start; }
  .work-earlier-list { display: flex; flex-direction: column; gap: .5rem; margin: 0; padding: 0; list-style: none; }
  .work-you { margin: 0; padding: .375rem .625rem; border-radius: .75rem; overflow-wrap: anywhere; white-space: pre-wrap;
    background: color-mix(in srgb, rgb(var(--color-accent)) 14%, transparent); }
  .work-you span { font-weight: 600; margin-right: .25rem; }
  :global(.work-follow-field) { width: 100%; justify-content: flex-start; font-weight: 400; opacity: .85; }
  :global(.work-follow-composer) { padding: 0; }
  .work-error { color: rgb(var(--color-danger)); font-size: .8125rem; margin: 0; }
</style>
