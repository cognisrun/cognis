<script lang="ts">
  import { untrack } from 'svelte';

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
  import DeferredView from '$lib/components/DeferredView.svelte';
  import { api, asApiError } from '$lib/api/client';
  import { chatV2Api } from '$lib/chat-v2/api';
  import { dispatchChatComposerMessage, normalizeChatComposerInput } from '$lib/chat-v2/composer-dispatch';
  import { handoffChat } from '$lib/chat/quick-chat-entries';
  import { openQuickChat } from '$lib/chat/quick-chat';
  import { addToast } from '$lib/stores/toasts';
  import { ListeningCues } from '$lib/utils/listening-cues';
  import type { HandoffTimelineItem } from '$lib/chat-v2/types';
  import type { FeedbackSourceRef } from '$lib/feedback/types';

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
    closeSearch(): void;
    revealCommentSource(source: FeedbackSourceRef): Promise<boolean>;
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
    searchOpen = $bindable(false),
    sideThreadId = null,
    workItemId = null,
    workClosed = false,
    ongoingWork: showOngoingWork = true,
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
    /** Find in chat is open (the host header's search toggle). */
    searchOpen?: boolean;
    /** The timeline is this side thread of the conversation; the composer sends follow-ups to it. */
    sideThreadId?: string | null;
    /**
     * A read-only conversation its work item controls: the composer writes to the agent through the item,
     * and its questions are answered here as on the item.
     */
    workItemId?: string | null;
    /** The work this conversation belongs to is closed and takes no more messages. */
    workClosed?: boolean;
    /** The Ongoing work drawer; a mini chat leaves it to the full chat. */
    ongoingWork?: boolean;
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

  /**
   * True when unmounting this view loses no input. Queued sends belong to the
   * conversation controller and continue after the view is gone.
   */
  export function canPark(): boolean {
    if (!composerShown) return true;
    return composer?.canPark() ?? true;
  }
  /** Find in this transcript (the host's search control). */
  export function openSearch(opener?: HTMLElement): Promise<HTMLInputElement | null> {
    return timeline?.openSearch(opener) ?? Promise.resolve(null);
  }
  export function closeSearch(): void {
    timeline?.closeSearch();
  }
  /** Load and show a commented source that is outside the loaded rows (the comment list's revealer). */
  export function revealCommentSource(source: FeedbackSourceRef): Promise<boolean> {
    return timeline?.revealCommentSource(source) ?? Promise.resolve(false);
  }

  /** The displayed timeline's store, for the inspector's diagnostic export. */
  export function diagnosticStore() {
    return timeline?.diagnosticStore() ?? null;
  }
  const scope = $derived(timelineScope ?? conversationTimelineScope(conversationId));
  // The conversation's own timeline takes messages, answers and queue edits; a side thread only follow-ups.
  const editableScope = $derived(!readOnly && scope.kind === 'conversation');
  const composerShown = $derived(editableScope || (!readOnly && Boolean(sideThreadId)) || Boolean(workItemId));
  const ongoingWork = $derived([
    ...mergeCurrentCycleDelegations(projectedWork, currentCycleWork),
    ...$chatTaskWork.filter((item) => item.controller_conversation_id === conversationId),
  ]);
  // A child (delegate or managed conversation) shown on its own: the todos its parent's Ongoing work
  // reports for it, until its own transcript has loaded a newer list.
  const ownWork = $derived([...$backgroundWork.items, ...$chatTaskWork].find((item) => (
    scope.kind === 'session'
      ? item.kind === 'delegated_session' && item.session_id === scope.session_id
      : item.kind === 'managed_conversation' && item.target_conversation_id === conversationId
  )));
  const shownTodos = $derived<TodoSnapshotItem[]>(todos.length > 0 ? todos : ownWork?.todos ?? []);
  const drawerShown = $derived(showOngoingWork && (shownTodos.length > 0 || ongoingWork.length > 0));

  $effect(() => {
    void scope.key;
    void conversationId;
    untrack(() => {
      commandResult = null;
      ongoingWorkOpen = false;
      if (initialAutoTail) userScrolledUp = false;
    });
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

  // Shared readers do not receive the author's socket events; the owner of a work item does.
  $effect(() => {
    if (!readOnly || workItemId || !timeline) return;
    const timer = setInterval(() => {
      if (document.visibilityState === 'visible') void timeline?.refresh();
    }, 8_000);
    return () => clearInterval(timer);
  });

  // Find in chat also searches the conversation's whole history.
  function searchHistory(query: string) {
    return api.search.conversation(conversationId, { q: query, kinds: ['reasoning', 'intention', 'summary'], limit: 50 });
  }

  function startHandoff(item: HandoffTimelineItem): void {
    const source = controller.summary;
    const options = source ? handoffChat(item, source, null, () => { void timeline?.refresh(); }) : null;
    if (!options) {
      addToast('Handoff source is unavailable.', 'error');
      return;
    }
    openQuickChat(options);
  }

  // Voice conversation: the composer's headphones open it over the chat, as on the conversation page.
  let conversationModeOpen = $state(false);
  let conversationCues = $state<ListeningCues>();
  function openConversationMode(): void {
    conversationCues?.dispose();
    conversationCues = new ListeningCues();
    conversationCues.unlock();
    conversationModeOpen = true;
  }
  function closeConversationMode(): void {
    conversationModeOpen = false;
    conversationCues?.dispose();
    conversationCues = undefined;
  }
  $effect(() => () => { conversationCues?.dispose(); });

  async function sendConversationModeText(text: string): Promise<string | null> {
    if (!text.trim()) throw new Error('No active voice conversation.');
    const normalized = normalizeChatComposerInput({ content: text });
    try {
      if (normalized.kind === 'command') {
        await dispatchChatComposerMessage({ conversationId, content: text.trim() });
        return null;
      }
      return await controller.send.submit(normalized.content, normalized.chatMode);
    } catch (caught) {
      addToast(asApiError(caught).message, 'error', 4000, 'Unable to send message');
      throw caught;
    }
  }

  async function reconcileConversationModeTurn(clientMessageId: string) {
    const admission = await chatV2Api.messageAdmission(conversationId, clientMessageId);
    if (!['completed', 'failed', 'cancelled', 'absorbed'].includes(admission.status)) return null;
    await timeline?.refresh();
    const store = timeline?.diagnosticStore();
    if (!store) throw new Error('Voice response recovery is not complete.');
    return { turn_id: admission.turn_id, items: store.visibleItems };
  }

  async function stopConversationModeTurn(): Promise<boolean> {
    if (!runtimeActive) return true;
    try {
      return (await controller.send.stop()) !== null;
    } catch (caught) {
      addToast(asApiError(caught).message, 'error');
      return false;
    }
  }
</script>

<section
  class={`app-keyboard-avoiding-chat relative isolate flex h-full min-h-0 flex-col ${embedded ? 'bg-transparent' : ''}`}
  aria-label="Conversation chat"
  data-testid="compact-conversation-chat"
  data-embedded={embedded ? 'true' : 'false'}
  data-auto-tail={userScrolledUp ? 'paused' : 'following'}
  use:keyboardAvoidance
>
  <!-- The transcript; requests waiting for the user float over it, never over Ongoing work or the composer. -->
  <div class="relative flex min-h-0 min-w-0 flex-1 flex-col">
  <ScopedChatV2Timeline
    bind:this={timeline}
    bind:userScrolledUp
    bind:searchOpen
    serverSearch={scope.kind === 'conversation' ? searchHistory : undefined}
    onHandoffConversation={editableScope ? startHandoff : undefined}
    onProviderSwitchResponse={editableScope
      ? async (response) => { if (response.conversation_id === conversationId) await onCommandResponse?.(response); }
      : undefined}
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
  {#if editableScope || pending || workItemId}
  <div class="compact-chat-pending pointer-events-none absolute inset-x-3 bottom-3 top-3 z-30" data-testid="compact-chat-pending-overlay">
    <ConversationPendingInteractions pending={pending ?? controller.pending} belongs={pendingBelongs} presentation="floating" />
  </div>
  {/if}
  </div>
  {#if drawerShown}
    <!-- Ongoing work sits on the composer's own chrome, just above it. -->
    <div class="shrink-0 border-t border-separator bg-chrome/95 px-3 pt-2" data-testid="compact-chat-ongoing-work">
      <TimelineOngoingWorkDrawer todos={shownTodos} work={ongoingWork} truncated={workTruncated} bind:open={ongoingWorkOpen} {onViewSession} />
    </div>
  {/if}
  <div class="compact-chat-auxiliary shrink-0 overflow-y-auto overscroll-contain" data-testid="compact-chat-auxiliary">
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
  {#if composerShown}
  <SurfaceComposer
    bind:this={composer}
    class={`compact-chat-composer shrink-0 bg-chrome/95 px-3 ${drawerShown && !queuedMessages.length && !commandResult?.text ? 'pt-2' : 'border-t border-separator pt-3'}`}
    {conversationId}
    {sideThreadId}
    {workItemId}
    {controller}
    {agent}
    focusRequest={composerFocusRequest}
    {runtimeActive}
    {composerAriaLabel}
    {composerTestId}
    {sendAriaLabel}
    {onSent}
    {onCommandResponse}
    onOpenMode={sideThreadId || workItemId ? undefined : openConversationMode}
    onCommandResult={(response) => { commandResult = response; }}
    onFollowTail={() => timeline?.followTail()}
    onRefresh={() => timeline?.refresh() ?? Promise.resolve()}
  />
  {:else if workClosed}
  <p class="shrink-0 border-t border-separator bg-chrome/95 px-4 py-3 text-center text-sm text-muted" data-testid="work-closed-notice">
    This work is closed. Start new work from its item.
  </p>
  {/if}
</section>

{#if conversationModeOpen}
  <DeferredView load={() => import('$lib/components/ConversationMode.svelte')}
    label="Loading voice conversation…" overlay onCancel={closeConversationMode}>
    {#snippet children(loaded)}
      {@const store = timeline?.diagnosticStore() ?? null}
      <loaded.default
        open={conversationModeOpen}
        cues={conversationCues}
        cycleStates={store?.cycleStates ?? []}
        {conversationId}
        {agent}
        onclose={closeConversationMode}
        submitText={sendConversationModeText}
        reconcileTurn={reconcileConversationModeTurn}
        stopAssistant={stopConversationModeTurn}
        runtime={store?.snapshot.runtime ?? null}
        items={store?.visibleItems ?? []}
      />
    {/snippet}
  </DeferredView>
{/if}

<style>
  :global(.compact-chat-composer) {
    padding-bottom: var(--app-bottom-control-inset);
  }

  .compact-chat-auxiliary {
    max-height: min(45%, 18rem);
  }
</style>
