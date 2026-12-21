<script lang="ts">
  import ConversationPendingInteractions from '$lib/components/chat-v2/ConversationPendingInteractions.svelte';
  import type { PendingInteractions } from '$lib/chat-v2/pending-interactions.svelte';
  import { acquireTimeline } from '$lib/chat-v2/timeline-controller.svelte';
  import type { Notification } from '$lib/types/api';
  import { conversationTimelineScope, type ChatSnapshot } from '$lib/chat-v2/types';

  let {
    conversationId,
    timelineScope,
    controllerSessionIds = [],
    onViewSession,
    onRuntimeActiveChange,
    onRuntimeChange,
    agent,
    pending = null,
    pendingBelongs = null,
  }: {
    conversationId: string;
    timelineScope?: { key: string };
    controllerSessionIds?: string[];
    onViewSession?: (sessionId: string, node?: Record<string, unknown>) => void;
    onRuntimeActiveChange?: (active: boolean) => void;
    onRuntimeChange?: (runtime: Record<string, unknown> | null) => void;
    agent?: { agent_id: string } | null;
    pending?: PendingInteractions | null;
    pendingBelongs?: ((item: Notification) => boolean) | null;
  } = $props();
  let draft = $state('');

  /** Compaction rotated the conversation: the sync stream now names the new active session. */
  function rotate(): void {
    const scope = conversationTimelineScope(conversationId);
    const { controller, release } = acquireTimeline(scope);
    controller.store.replaceFromSnapshot({
      schema_version: 2, projection_version: 'test', scope, cursor: 'cursor:rotated', server_time: '',
      conversation: { conversation_id: conversationId, agent_id: 'agent', status: 'active', active_session_id: 'session-rotated' },
      timeline: { items: [], has_more_before: false, before_cursor: null },
      state: { state_version: 1, active_turn: {}, pending: {}, active_session: {}, capabilities: [] },
      queue: { messages: [], queued_count: 0 },
      runtime: { runtime_epoch: 'fixture', runtime_revision: 1, generated_at: '', has_active_turn: false, volatile_items: [] },
    } as unknown as ChatSnapshot);
    release();
  }
</script>

{#if pending}<ConversationPendingInteractions {pending} belongs={pendingBelongs} presentation="floating" />{/if}
<input data-testid={`compact-chat-draft-${conversationId}`} bind:value={draft} />
<span data-testid="compact-chat-scope">{timelineScope?.key}</span>
<span data-testid="compact-chat-controller-sessions">{controllerSessionIds.join(',')}</span>
<span data-testid="compact-chat-agent">{agent?.agent_id ?? ''}</span>
<button onclick={() => onRuntimeActiveChange?.(false)}>Runtime idle</button>
<button onclick={() => onRuntimeChange?.({ context_usage: { session_id: 'session-root', used_tokens: 4321 } })}>Runtime context</button>
<button onclick={() => onRuntimeChange?.({ context_usage: { session_id: 'session-other', used_tokens: 9999 } })}>Runtime context for another session</button>
<button onclick={() => onRuntimeChange?.(null)}>Timeline failed</button>
<button onclick={() => onViewSession?.('session-delayed')}>View unresolved session</button>
{#each ['conversation-managed-a', 'conversation-managed-b'] as conversationId}
  <button onclick={() => onViewSession?.(`session-${conversationId}`, {
    key: `conversation:${conversationId}`, kind: 'managed', root_key: 'session:root',
    parent_key: 'session:root', session_id: `session-${conversationId}`, conversation_id: conversationId,
    agent_id: 'agent-1', title: conversationId, status: 'running',
    backing_session_ids: [`session-${conversationId}`],
  })}>View {conversationId}</button>
{/each}
<button type="button" onclick={rotate}>Rotate session</button>
<button
  type="button"
  onclick={() => onViewSession?.('session-child', {
    key: 'child',
    root_key: 'root',
    parent_key: 'root',
    kind: 'delegate',
    title: 'Child session',
    session_id: 'session-child',
    conversation_id: 'conversation-one',
    agent_id: 'agent',
    status: 'completed',
    activity_state: 'idle',
  })}
>View child session</button>
