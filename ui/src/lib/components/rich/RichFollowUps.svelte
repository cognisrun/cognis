<script module lang="ts">
  // The same revision can move between inline and fullscreen roots mid-request.
  const attempts = new WeakMap<AbortSignal, Map<string, FollowUpSend>>();
</script>
<script lang="ts">
  import { getContext, onMount } from 'svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { documentCoordination, StaleDocumentError, type DocumentLease } from '$lib/document-coordination';
  import { getFeedbackSurface, CHAT_FEEDBACK_OUTBOX, type LoadFeedbackOutbox } from '$lib/feedback/context';
  import { FollowUpSend, followUpProducer } from '$lib/feedback/follow-up';
  import { feedbackApi } from '$lib/feedback/api';
  import type { ResolvedFeedbackSource } from '$lib/feedback/types';
  import type { RichFollowUp } from '$lib/rich-deliverable';
  import WorkAnchor from '$lib/components/work/WorkAnchor.svelte';
  import { insertOptimisticWork, type ShownWorkItem } from '$lib/stores/workItems';
  import { conversationOpener, elementAnchor } from '$lib/feedback/conversation-opener';
  import { ACTION_OVERLAY_TARGET } from './actions';

  let { revision, items }: { revision: string; items: RichFollowUp[] } = $props();
  const surface = getFeedbackSurface();
  const loadOutbox = getContext<LoadFeedbackOutbox | undefined>(CHAT_FEEDBACK_OUTBOX);
  const overlayTarget = getContext<(() => HTMLElement | null) | undefined>(ACTION_OVERLAY_TARGET);
  const bound = $derived(surface?.binding?.source);
  let source = $state.raw<ResolvedFeedbackSource | null>(null);
  let scope: Map<string, FollowUpSend>;
  let identity: string;
  let producer = $state('');
  let busy = $state(false);
  let notice = $state('');
  let pending = $state.raw<FollowUpSend | null>(null);
  let lastSend = 0;
  let online = $state(navigator.onLine);
  let section = $state<HTMLElement>();
  const openConversation = conversationOpener();

  onMount(() => { if (online && surface?.available) void surface.prepare?.(); });
  $effect(() => {
    producer = '';
    if (!bound || !online || !surface?.prepare || (bound.context.kind === 'chat' && !loadOutbox)) return;
    let lease: DocumentLease;
    // Without a verified account there is nothing to offer; that is not a screen failure.
    try { lease = documentCoordination().capture(); }
    catch (error) { if (error instanceof StaleDocumentError) return; throw error; }
    let active = true;
    const hide = () => { producer = ''; active = false; };
    lease.signal.addEventListener('abort', hide);
    const resolve = async () => {
      const current = bound.source.kind === 'document' && bound.source.content_ref === revision
        ? bound : await feedbackApi.resolve({ kind: 'document', content_ref: revision }, bound.context);
      if (!active) return;
      const id = await followUpProducer(current, revision);
      if (!active || !id) return;
      const registry = attempts.get(lease.signal) ?? new Map<string, FollowUpSend>();
      attempts.set(lease.signal, registry);
      const key = JSON.stringify([current.lineage_id || revision, id, current.context.kind]);
      const recovered = registry.get(key) ?? await FollowUpSend.recover(current, id,
        items.map(item => item.comment), loadOutbox);
      if (!active) return;
      source = current;
      scope = registry;
      identity = key;
      const restored = registry.get(key) ?? recovered;
      if (restored) registry.set(key, restored);
      pending = restored;
      producer = id;
    };
    void resolve().catch(hide);
    return () => { active = false; lease.signal.removeEventListener('abort', hide); };
  });

  async function send(item?: RichFollowUp) {
    if (busy || !producer || !source || (item && (pending || Date.now() - lastSend < 500))) return;
    if (item) pending = scope.get(identity) ?? new FollowUpSend(source, producer, item.comment, loadOutbox, items.indexOf(item));
    const action = pending;
    if (!action) return;
    const key = identity, registry = scope;
    registry.set(key, action);
    lastSend = Date.now();
    busy = true;
    notice = action.checking ? 'Checking delivery…' : 'Sending…';
    try {
      const result = await action.send();
      if (result.delivery === 'accepted' || result.delivery === 'rejected') registry.delete(key);
      if (identity !== key) return;
      if (result.delivery === 'accepted') {
        notice = result.work === 'queued' ? 'Follow-up queued.' : 'Follow-up sent.';
        pending = null;
        showStarted(action, result.admission);
        // The conversation it went to opens next to the buttons: the person stays in the document.
        if (result.admission?.kind === 'conversation_turn' && openConversation) {
          openConversation({
            conversationId: result.admission.conversation_id,
            anchor: elementAnchor(() => section, overlayTarget),
            title: items[action.index]?.label ?? 'Follow-up',
            context: action.comment,
          });
        }
      } else if (result.delivery === 'rejected') {
        notice = 'Comment saved but not sent. Review it in Comments.';
        pending = null;
      } else notice = 'Delivery not confirmed.';
    } catch (error) {
      if ((error as { code?: string }).code === 'source_head_changed') {
        registry.delete(key);
        pending = null;
        notice = 'Not sent: a newer version exists.';
      } else notice = action.checking ? 'Delivery not confirmed. Check delivery or open Comments.'
        : action.saved ? 'Comment saved but not sent.' : 'Could not confirm the comment. Check Comments.';
    } finally { busy = false; }
  }

  // Work a follow-up starts sits under the follow-ups, anchored to the comment thread it opened.
  const workOrigin = $derived(source?.lineage_id ? { type: 'document' as const, id: source.lineage_id } : null);
  const startedHere = (item: ShownWorkItem) => !!item.origin?.anchor && !item.origin.anchor.startsWith('action:');
  function showStarted(action: FollowUpSend, admission: { kind: string; task_id?: string } | null | undefined) {
    const thread = action.threadId;
    if (!workOrigin || !thread) return;
    const label = items[action.index]?.label ?? action.comment;
    const id = admission?.kind === 'task_attempt' && admission.task_id ? `task:${admission.task_id}` : `pending:${thread}`;
    insertOptimisticWork({ ...workOrigin, anchor: thread }, { id, title: label });
  }
</script>

<svelte:window ononline={() => { online = true; void surface?.prepare?.(); }} onoffline={() => { online = false; }} />
{#if producer && (items.length || pending || notice)}
  <section bind:this={section} class="mt-5 print:hidden" aria-label="Send a follow-up">
    <p class="mb-2 text-sm text-secondary">Send a follow-up</p>
    <div class="flex flex-wrap gap-2">
      {#each items as item}
        <Button variant="secondary" style="min-height:44px" class="h-auto max-w-full whitespace-normal py-2"
          title={item.comment} disabled={busy || !!pending} onclick={() => send(item)}>
          <span class="min-w-0 [overflow-wrap:anywhere]">{item.label}
            {#if !item.comment.toLowerCase().startsWith(item.label.toLowerCase())}
              <span class="block text-xs font-normal text-secondary">{item.comment}</span>
            {/if}
          </span>
        </Button>
      {/each}
    </div>
    <p role="status" class="text-sm text-secondary">{notice}</p>
    <WorkAnchor origin={workOrigin} match={startedHere} label="Follow-up work" />
    {#if pending && !busy}
      <Button variant="ghost" style="min-height:44px" onclick={() => send()}>{pending.checking ? 'Check delivery' : 'Retry'}</Button>
    {/if}
  </section>
{/if}
