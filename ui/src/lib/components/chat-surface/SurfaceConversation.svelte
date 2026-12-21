<script lang="ts">
  import { onDestroy, untrack } from 'svelte';

  import { keyboardAvoidance } from '$lib/actions/keyboard-avoidance';
  import { getFeedbackContext, provideFeedbackContext } from '$lib/feedback/context';
  import ProviderUnavailableNotices from '$lib/components/ProviderUnavailableNotices.svelte';
  import ConversationPendingInteractions from '$lib/components/chat-v2/ConversationPendingInteractions.svelte';
  import QueuedMessagesPanel from '$lib/components/chat-v2/QueuedMessagesPanel.svelte';
  import ScopedChatV2Timeline from '$lib/components/chat-v2/ScopedChatV2Timeline.svelte';
  import TimelineOngoingWorkDrawer from '$lib/components/timeline/TimelineOngoingWorkDrawer.svelte';
  import SurfaceComposer from '$lib/components/chat-surface/SurfaceComposer.svelte';
  import { backgroundWork } from '$lib/stores/backgroundWork';
  import { chatTaskWork } from '$lib/stores/chatWork';
  import { holdConversation } from '$lib/chat-v2/conversation-controller.svelte';
  import { conversationTimelineScope, type CommandV2Response, type QueueMessage, type QueueMutationResponse, type RuntimeOverlaySnapshot, type TimelineScope, type WorkstreamRef } from '$lib/chat-v2/types';
  import type { Agent, BackgroundWorkItem, TaskDeliverableFreshness } from '$lib/types/api';
  import type { TodoSnapshotItem } from '$lib/todos';
  import { directChildBackgroundWork, mergeCurrentCycleDelegations } from '$lib/ongoing-work';

  /**
   * Small reusable native chat for a plain conversation, used by the Control
   * Center entity modal, agent quick chat, pinned chats and task control. The
   * conversation controller owns the summary, runtime and send pipeline; the
   * shared composer owns the input and its submission boundary; this view
   * owns the layout.
   */

  interface ScopedTimelineView {
    followTail(): void;
    applyQueuedMessageUpdate(response: QueueMutationResponse, message: QueueMessage, content: string): void;
    applyQueuedMessageDelete(response: QueueMutationResponse, message: QueueMessage): void;
    refresh(): Promise<void>;
    openSearch(opener?: HTMLElement): Promise<HTMLInputElement | null>;
    diagnosticStore(): import('$lib/chat-v2/store.svelte').ChatV2Store | null;
  }

  let {
    conversationId,
    agent = null,
    emptyLabel = 'Start the conversation.',
    embedded = false,
    initialAutoTail = true,
    onSent,
    onCommandResponse,
    onRuntimeActiveChange,
    onRuntimeChange,
    onInitialLoaded,
    composerFocusRequest = null,
    timelineScope,
    controllerSessionIds = [],
    onViewSession,
    readOnly = false,
    showLiveIndicator = true,
    composerAriaLabel = 'Conversation message',
    composerTestId = 'compact-chat-composer',
    sendAriaLabel = 'Send message',
    stepRun = null,
    activityStatus,
    deliverableFreshness,
    onOpenWork,
    pending = null,
    pendingBelongs = null,
  } = $props<{
    conversationId: string;
    agent?: Agent | null;
    emptyLabel?: string;
    embedded?: boolean;
    initialAutoTail?: boolean;
    onSent?: () => void | Promise<void>;
    onCommandResponse?: (response: CommandV2Response) => void | Promise<void>;
    onRuntimeActiveChange?: (active: boolean) => void;
    onRuntimeChange?: (runtime: RuntimeOverlaySnapshot | null) => void;
    onInitialLoaded?: () => void | Promise<void>;
    composerFocusRequest?: string | null;
    timelineScope?: TimelineScope;
    controllerSessionIds?: string[];
    onViewSession?: (sessionId: string, node?: WorkstreamRef) => void;
    readOnly?: boolean;
    showLiveIndicator?: boolean;
    composerAriaLabel?: string;
    composerTestId?: string;
    sendAriaLabel?: string;
    stepRun?: import('$lib/types/api').StepRun | null;
    /** The displayed run's status when the host knows it (an opened delegate's execution state). */
    activityStatus?: string;
    deliverableFreshness?: Record<string, TaskDeliverableFreshness>;
    onOpenWork?: (category: import('$lib/chat-v2/types').WorkCategory, sessionId: string, path?: string, sourceItemId?: string) => void;
    /** A transcript reads its requests from a model of its own (a task's, or the lineage's); an editable chat from the conversation's. */
    pending?: import('$lib/chat-v2/pending-interactions.svelte').PendingInteractions | null;
    pendingBelongs?: ((item: import('$lib/types/api').Notification) => boolean) | null;
  }>();

  // One controller per conversation app-wide, however many views show it.
  const held = holdConversation(() => conversationId);
  const controller = $derived(held.controller);

  const enclosingFeedback = getFeedbackContext();
  provideFeedbackContext({ get context(): import('$lib/feedback/types').FeedbackContext {
    return enclosingFeedback.context.kind === 'chat' ? enclosingFeedback.context
      : { kind: 'chat', conversation_id: conversationId };
  } });
  let timeline = $state<ScopedTimelineView | null>(null);
  let composer = $state<SurfaceComposer | undefined>();
  let runtimeActive = $state(false);
  let userScrolledUp = $state(false);
  let queuedMessages = $state<QueueMessage[]>([]);
  let commandResult = $state<CommandV2Response | null>(null);
  let todos = $state<TodoSnapshotItem[]>([]);
  let currentCycleWork = $state<BackgroundWorkItem[]>([]);
  // The window-wide background work read, narrowed to this chat's direct children.
  const projectedWork = $derived(directChildBackgroundWork(
    $backgroundWork.items.filter((item) => item.controller_conversation_id === conversationId),
    new Set(controllerSessionIds),
  ));
  const workTruncated = $derived($backgroundWork.truncated);
  let ongoingWorkOpen = $state(false);
  let composerElement = $state<HTMLElement | null>(null);
  let composerHeight = $state(0);
  let auxiliaryElement = $state<HTMLElement | null>(null);
  let auxiliaryHeight = $state(0);
  let layoutObserver: ResizeObserver | null = null;

  /**
   * True when unmounting this view loses no input. Queued sends belong to the
   * conversation controller and continue after the view is gone.
   */
  export function canPark(): boolean {
    if (!editableScope) return true;
    return composer?.canPark() ?? true;
  }
  /** Find in this transcript (the host's search control). */
  export function openSearch(opener?: HTMLElement): Promise<HTMLInputElement | null> {
    return timeline?.openSearch(opener) ?? Promise.resolve(null);
  }

  /** The displayed timeline's store, for the inspector's diagnostic export. */
  export function diagnosticStore() {
    return timeline?.diagnosticStore() ?? null;
  }
  const scope = $derived(timelineScope ?? conversationTimelineScope(conversationId));
  const editableScope = $derived(!readOnly && scope.kind === 'conversation');
  const ongoingWork = $derived([
    ...mergeCurrentCycleDelegations(projectedWork, currentCycleWork),
    ...$chatTaskWork.filter((item) => item.controller_conversation_id === conversationId),
  ]);

  $effect(() => {
    void scope.key;
    void conversationId;
    untrack(() => {
      commandResult = null;
      ongoingWorkOpen = false;
      if (initialAutoTail) userScrolledUp = false;
    });
  });

  $effect(() => {
    layoutObserver?.disconnect();
    layoutObserver = null;
    if (!composerElement) return;
    const publish = () => {
      const nextComposer = Math.max(0, Math.round(composerElement?.getBoundingClientRect().height ?? 0));
      const nextAuxiliary = Math.max(0, Math.round(auxiliaryElement?.getBoundingClientRect().height ?? 0));
      if (nextComposer !== composerHeight) composerHeight = nextComposer;
      if (nextAuxiliary !== auxiliaryHeight) auxiliaryHeight = nextAuxiliary;
    };
    publish();
    layoutObserver = new ResizeObserver(publish);
    layoutObserver.observe(composerElement);
    if (auxiliaryElement) layoutObserver.observe(auxiliaryElement);
    return () => {
      layoutObserver?.disconnect();
      layoutObserver = null;
    };
  });

  async function handleInitialLoaded(): Promise<void> {
    // A load after the timeline's explicit recovery rebinds the conversation too.
    held.recover();
    if (editableScope) await controller.send.resume();
    await onInitialLoaded?.();
  }

  function setRuntimeActive(active: boolean): void {
    runtimeActive = active;
    onRuntimeActiveChange?.(active);
  }

  // Shared readers do not receive the author's socket events.
  $effect(() => {
    if (!readOnly || !timeline) return;
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') void timeline?.refresh();
    }, 8_000);
    return () => clearInterval(timer);
  });

  onDestroy(() => {
    layoutObserver?.disconnect();
  });
</script>

<section
  class={`app-keyboard-avoiding-chat relative flex h-full min-h-0 flex-col ${embedded ? 'bg-transparent' : ''}`}
  aria-label="Conversation chat"
  data-testid="compact-conversation-chat"
  data-embedded={embedded ? 'true' : 'false'}
  data-auto-tail={userScrolledUp ? 'paused' : 'following'}
  use:keyboardAvoidance
>
  <ScopedChatV2Timeline
    bind:this={timeline}
    bind:userScrolledUp
    {scope}
    {agent}
    {stepRun}
    {deliverableFreshness}
    activityStatus={activityStatus ?? stepRun?.status ?? ''}
    hasEditableComposer={editableScope}
    onFailedMessage={(id, action) => controller.send.changeFailed(id, action)}
    {showLiveIndicator}
    showQueuedMessages={false}
    showTodoDrawer={false}
    emptyLabel={emptyLabel}
    onRuntimeActiveChange={setRuntimeActive}
    {onRuntimeChange}
    onInitialLoaded={handleInitialLoaded}
    {onViewSession}
    {onOpenWork}
    onTodosChange={(next) => { todos = next; }}
    onOngoingWorkChange={(next) => { currentCycleWork = next; }}
    onQueueChange={(queue) => {
      queuedMessages = queue;
    }}
  />
  {#if todos.length || ongoingWork.length}
    <div class="shrink-0 border-t border-separator px-4 py-3" data-testid="compact-chat-ongoing-work">
      <TimelineOngoingWorkDrawer {todos} work={ongoingWork} truncated={workTruncated} bind:open={ongoingWorkOpen} {onViewSession} />
    </div>
  {/if}
  {#if editableScope || pending}
  <div
    class="compact-chat-pending pointer-events-none absolute inset-x-3 z-30"
    data-testid="compact-chat-pending-overlay"
    style={`bottom:${composerHeight + auxiliaryHeight + 12}px;height:calc(100% - ${composerHeight + auxiliaryHeight + 24}px)`}
  >
    <ConversationPendingInteractions pending={pending ?? controller.pending} belongs={pendingBelongs} presentation="floating" />
  </div>
  {/if}
  <div bind:this={auxiliaryElement} class="compact-chat-auxiliary shrink-0 overflow-y-auto overscroll-contain" data-testid="compact-chat-auxiliary">
    <ProviderUnavailableNotices compact />
    {#if commandResult?.text}
      <div class="border-t border-separator bg-inset/70 px-4 py-3 text-sm text-foreground" data-testid="compact-command-result">
        {commandResult.text}
      </div>
    {/if}
    {#if editableScope}
    <QueuedMessagesPanel
      {conversationId}
      messages={queuedMessages}
      compact
      onMutation={(response, mutation) => {
        if (mutation.kind === 'update') {
          timeline?.applyQueuedMessageUpdate(response, mutation.message, mutation.content);
        } else {
          timeline?.applyQueuedMessageDelete(response, mutation.message);
        }
      }}
    />
    {/if}
  </div>
  {#if editableScope}
  <SurfaceComposer
    bind:this={composer}
    bind:element={composerElement}
    class="compact-chat-composer shrink-0 border-t border-separator bg-chrome/95 px-3 pt-3"
    {conversationId}
    {controller}
    {agent}
    focusRequest={composerFocusRequest}
    {runtimeActive}
    {composerAriaLabel}
    {composerTestId}
    {sendAriaLabel}
    {onSent}
    {onCommandResponse}
    onCommandResult={(response) => { commandResult = response; }}
    onFollowTail={() => timeline?.followTail()}
    onRefresh={() => timeline?.refresh() ?? Promise.resolve()}
  />
  {/if}
</section>

<style>
  :global(.compact-chat-composer) {
    padding-bottom: var(--app-bottom-control-inset);
  }

  .compact-chat-auxiliary {
    max-height: min(45%, 18rem);
  }
</style>
