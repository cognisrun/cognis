<script lang="ts">
  import { onMount, untrack, type Snippet } from 'svelte';
  import Search from 'lucide-svelte/icons/search';
  import Button from '$lib/components/ui/Button.svelte';
  import { findTarget } from '$lib/find';
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import ManagedConversationControls from '$lib/components/ManagedConversationControls.svelte';
  import ParentChatLink from '$lib/components/chat-v2/ParentChatLink.svelte';
  import SessionLogHeader from '$lib/components/chat-v2/SessionLogHeader.svelte';
  import { performManagedAction, type ManagedAction } from '$lib/chat-v2/managed-actions';
  import type { PendingInteractions } from '$lib/chat-v2/pending-interactions.svelte';
  import type { TimelineScope, WorkCategory, WorkstreamRef } from '$lib/chat-v2/types';
  import { api } from '$lib/api/client';
  import { wsClient } from '$lib/ws/client';
  import { displaySessionStatus, isTerminalSessionStatus } from '$lib/session-status';
  import type { Agent, Conversation, Notification, TaskDeliverableFreshness } from '$lib/types/api';
  import SurfaceConversation from './SurfaceConversation.svelte';
  import type { SelectedSession } from './session-navigation.svelte';

  /**
   * A delegate, sub-session or managed conversation opened in place of its
   * conversation, on every surface: its header with the way back, its
   * read-only transcript and, for a managed conversation, its controls.
   */
  let {
    session,
    scope,
    parentConversationId,
    agent = null,
    controllerSessionIds = [],
    managedControls,
    pending = null,
    pendingBelongs = null,
    deliverableFreshness,
    search = false,
    actions: actionsSnippet,
    onBack,
    onNavigateParent,
    onOpenConversation,
    onViewSession,
    onOpenWork,
    onRuntimeActiveChange,
  }: {
    session: SelectedSession;
    /** The opened session's timeline (`SessionNavigation.scope`). */
    scope: TimelineScope;
    /** The conversation Back leads to. */
    parentConversationId: string;
    agent?: Agent | null;
    controllerSessionIds?: string[];
    managedControls: boolean;
    pending?: PendingInteractions | null;
    pendingBelongs?: ((item: Notification) => boolean) | null;
    deliverableFreshness?: Record<string, TaskDeliverableFreshness>;
    /** Offer find in the opened transcript from its header. */
    search?: boolean;
    /** Host controls in the header (find, inspector toggle). */
    actions?: Snippet;
    onBack: () => void;
    /** A managed conversation's parent link; true when the host opened that conversation. */
    onNavigateParent: (conversationId: string) => boolean;
    /** A managed action moved the work to a follow-up conversation. */
    onOpenConversation: (conversationId: string) => void | Promise<void>;
    onViewSession: (sessionId: string, node?: WorkstreamRef) => void;
    onOpenWork?: (category: WorkCategory, sessionId: string, path?: string, sourceItemId?: string) => void;
    onRuntimeActiveChange?: (active: boolean) => void;
  } = $props();

  let chat = $state<SurfaceConversation | undefined>();
  let managedConversation = $state<Conversation | null>(null);
  let managedBusy = $state<ManagedAction | null>(null);
  let managedError = $state('');
  let managedGeneration = 0;
  let managedRefresh = 0;

  const node = $derived(session.node);
  const displayName = $derived(node?.agent_display_name ?? agent?.display_name ?? agent?.name ?? node?.agent_id ?? '');
  const avatarUrl = $derived(node?.agent_avatar_url ?? agent?.avatar_url ?? null);
  const title = $derived(managedConversation?.title || session.title);
  const status = $derived(node ? displaySessionStatus(node.status, node.activity_state, false, node.execution_state) : '');
  // Only a managed conversation has its own detail and controls; a delegate shares its owner's conversation.
  const managedConversationId = $derived(managedControls && node?.kind === 'managed' ? session.conversationId : null);
  const activityStatus = $derived(node
    ? node.execution_state ?? (isTerminalSessionStatus(node.status) ? node.status : node.activity_state === 'ongoing' ? 'running' : node.status)
    : '');
  let searchHost = $state<HTMLElement | undefined>();
  const searchButton = () => searchHost?.querySelector('button') ?? undefined;

  /** Find in the opened transcript. */
  export function openSearch(opener?: HTMLElement): Promise<HTMLInputElement | null> {
    return chat?.openSearch(opener) ?? Promise.resolve(null);
  }

  /** The opened transcript's store, for the inspector's diagnostic export. */
  export function diagnosticStore() {
    return chat?.diagnosticStore() ?? null;
  }

  /** A managed conversation keeps an unsent instruction only in this view. */
  export function canPark(): boolean {
    return !managedConversationId;
  }

  $effect(() => {
    const id = managedConversationId;
    managedGeneration += 1;
    managedConversation = null;
    managedError = '';
    managedBusy = null;
    if (!id) return;
    untrack(() => { void refreshManagedConversation(); });
  });

  async function refreshManagedConversation(): Promise<void> {
    const id = managedConversationId;
    if (!id || managedBusy) return;
    const generation = managedGeneration;
    const request = ++managedRefresh;
    try {
      const detail = await api.conversations.detail(id, { includeState: false });
      if (generation === managedGeneration && request === managedRefresh && !managedBusy) managedConversation = detail;
    } catch (error) {
      if (generation === managedGeneration && request === managedRefresh) managedError = error instanceof Error ? error.message : 'Could not load managed conversation.';
    }
  }

  async function managedAction(action: ManagedAction, payload?: Record<string, unknown>): Promise<void> {
    if (!managedConversation || managedBusy) return;
    const generation = managedGeneration;
    managedRefresh += 1;
    managedBusy = action;
    managedError = '';
    try {
      const result = await performManagedAction(managedConversation, action, payload);
      if (generation !== managedGeneration || !result) return;
      managedConversation = result.conversation;
      if (result.followUpConversationId) await onOpenConversation(result.followUpConversationId);
    } catch (error) {
      if (generation === managedGeneration) managedError = error instanceof Error ? error.message : 'Managed action failed.';
    } finally {
      if (generation === managedGeneration) {
        managedBusy = null;
        void refreshManagedConversation();
      }
    }
  }

  onMount(() => wsClient.subscribe((message) => {
    if (managedConversationId && 'conversation_id' in message && message.conversation_id === managedConversationId
      && ['conversation_runtime_snapshot', 'conversation_state_delta', 'turn_started', 'turn_settled'].includes(message.type)) {
      void refreshManagedConversation();
    }
  }));

  onMount(() => () => { managedGeneration += 1; });
</script>

<section
  class="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-transparent"
  style="padding-bottom: var(--app-bottom-control-inset);"
  data-testid="child-chat-view" data-find-container
>
  <SessionLogHeader {title} testId="child-header">
    {#snippet leading()}
      <ParentChatLink conversationId={parentConversationId} {onBack} />
    {/snippet}
    {#snippet metadata()}
      {#if node}
        <div class="flex min-w-0 items-center gap-1 text-xs text-muted">
          <AgentAvatar name={displayName} {avatarUrl} class="h-4 w-4 shrink-0" />
          <span class="truncate text-foreground">{displayName}</span>
          <span aria-hidden="true">·</span><span class="shrink-0">{status}</span>
        </div>
      {/if}
    {/snippet}
    {#snippet actions()}
      {#if search}
        <span class="inline-flex" bind:this={searchHost}
          use:findTarget={{ primary: true, identity: () => scope.key, open: () => openSearch(searchButton()) }}>
          <Button variant="ghost" size="inline"
            class="touch-target-compact rounded-lg border border-control-border text-muted hover:bg-surface-hover hover:text-foreground"
            aria-label="Search in conversation" title="Search in conversation"
            onclick={() => { void openSearch(searchButton()); }}>
            <Search class="h-4 w-4" />
          </Button>
        </span>
      {/if}
      {#if actionsSnippet}{@render actionsSnippet()}{/if}
    {/snippet}
  </SessionLogHeader>
  <div class="min-h-0 flex-1">
    <SurfaceConversation
      bind:this={chat}
      conversationId={scope.conversation_id ?? session.conversationId}
      timelineScope={scope}
      {controllerSessionIds}
      {agent}
      readOnly
      showLiveIndicator={node?.kind !== 'managed'}
      {activityStatus}
      {deliverableFreshness}
      emptyLabel="No events recorded yet."
      embedded
      initialAutoTail
      {onViewSession}
      {onOpenWork}
      {pending}
      {pendingBelongs}
      onRuntimeActiveChange={(active) => {
        onRuntimeActiveChange?.(active);
        void refreshManagedConversation();
      }}
    />
  </div>
  {#if managedConversation}
    <footer class="shrink-0 p-3" data-testid="child-footer">
      <ManagedConversationControls conversation={managedConversation} busy={managedBusy} error={managedError}
        onNavigateParent={onNavigateParent}
        onStop={() => { void managedAction('stop', { reason: 'Stopped by user from managed conversation UI' }); }}
        onSend={(message) => { void managedAction('send', { message, wait: false }); }}
        onTerminate={() => { void managedAction('close'); }}
        onTakeControl={() => { void managedAction('take-control'); }} />
    </footer>
  {:else if managedError}
    <p role="alert" class="shrink-0 px-3 py-2 text-xs text-danger">{managedError}</p>
  {/if}
</section>
