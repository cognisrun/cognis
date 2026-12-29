<script lang="ts">
  import type { TaskDeliverableFreshness } from '$lib/types/api';
  import { onDestroy, setContext, tick, untrack } from 'svelte';
  import { failedUserMessageActionsContext, type FailedUserMessageActions } from '$lib/chat-message-actions';
  import type { FailedOutboxAction } from '$lib/chat-v2/outbox-send';
  import SurfaceTimeline from '$lib/components/chat-surface/SurfaceTimeline.svelte';
  import TaskStepOutcomeEpilogue from '$lib/components/tasks/TaskStepOutcomeEpilogue.svelte';
  import TimelineTodoDrawer from '$lib/components/timeline/TimelineTodoDrawer.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { chatV2Api, ChatV2ApiError, type ChatV2ApiClient } from '$lib/chat-v2/api';
  import { selectLatestTodoState } from '$lib/chat-v2/selectors';
  import { ChatV2Store } from '$lib/chat-v2/store.svelte';
  import { acquireTimeline, recoverTimeline, TimelineOwnershipError, TimelineProviderConflictError, type TimelineController, type TimelineRealtime } from '$lib/chat-v2/timeline-controller.svelte';
  import { isOfflineError } from '$lib/offline/cache';
  import { useSectionConnectivity } from '$lib/connectivity-section.svelte';
  import type { QueueMessage, QueueMutationResponse, RuntimeOverlaySnapshot, TimelineScope, TurnCycleState } from '$lib/chat-v2/types';
  import type { Agent, BackgroundWorkItem, StepRun, UserPreferences } from '$lib/types/api';
  import { DEFAULT_USER_PREFERENCES } from '$lib/user-preferences';
  import { userPreferences } from '$lib/stores/userPreferences';
  import { wsClient } from '$lib/ws/client';
  import type { TodoSnapshotItem } from '$lib/todos';
  import { currentCycleDelegations } from '$lib/ongoing-work';

  let {
    scope,
    agent = null,
    preferences = undefined,
    compact = false,
    userScrolledUp = $bindable(false),
    onViewSession,
    onOpenWork,
    emptyLabel = 'No events recorded yet.',
    onTodosChange,
    onOngoingWorkChange,
    onMissingStream,
    activityStatus = '',
    stepRun = null,
    deliverableFreshness,
    onRuntimeActiveChange,
    onRuntimeChange,
    hasEditableComposer = false,
    onFailedMessage,
    showQueuedMessages = true,
    showTodoDrawer = true,
    showLiveIndicator = true,
    onQueueChange,
    onInitialLoaded,
    autoBackfill = undefined,
    searchOpen = $bindable(false),
    serverSearch = undefined,
    onHandoffConversation = undefined,
    onProviderSwitchResponse = undefined,
    api = chatV2Api,
    realtime = wsClient
  } = $props<{
    scope: TimelineScope;
    agent?: Agent | null;
    preferences?: UserPreferences;
    compact?: boolean;
    userScrolledUp?: boolean;
    onViewSession?: (sessionId: string) => void | Promise<void>;
    onOpenWork?: (category: import('$lib/chat-v2/types').WorkCategory, sessionId: string, path?: string, sourceItemId?: string) => void;
    emptyLabel?: string;
    onTodosChange?: (todos: TodoSnapshotItem[]) => void;
    onOngoingWorkChange?: (work: BackgroundWorkItem[]) => void;
    onMissingStream?: (() => void) | undefined;
    activityStatus?: string;
    stepRun?: StepRun | null;
    deliverableFreshness?: Record<string, TaskDeliverableFreshness>;
    onRuntimeActiveChange?: ((active: boolean) => void) | undefined;
    /**
     * The displayed scope's runtime overlay once a load has settled, for views
     * that show its context usage. Null means the load failed or was cleared.
     */
    onRuntimeChange?: ((runtime: RuntimeOverlaySnapshot | null) => void) | undefined;
    hasEditableComposer?: boolean;
    /** Retry, discard or trim a failed message; its owner is the conversation's send pipeline. */
    onFailedMessage?: (clientMessageId: string, action: FailedOutboxAction) => Promise<void>;
    showQueuedMessages?: boolean;
    showTodoDrawer?: boolean;
    showLiveIndicator?: boolean;
    onQueueChange?: ((queue: QueueMessage[]) => void) | undefined;
    onInitialLoaded?: (() => void | Promise<void>) | undefined;
    autoBackfill?: boolean | undefined;
    searchOpen?: boolean;
    /** Find in chat also searches the conversation's whole history. */
    serverSearch?: ((query: string) => Promise<{ matches: import('$lib/types/api').ConversationFlatSearchMatch[] }>) | undefined;
    onHandoffConversation?: ((item: import('$lib/chat-v2/types').HandoffTimelineItem) => void) | undefined;
    onProviderSwitchResponse?: ((response: import('$lib/chat-v2/types').CommandV2Response) => Promise<void>) | undefined;
    api?: Pick<ChatV2ApiClient, 'snapshot' | 'sync' | 'timeline'>;
    realtime?: TimelineRealtime;
  }>();

  let store = $state.raw(new ChatV2Store());
  export function diagnosticStore() {
    return store;
  }
  let destroyed = false;

  setContext<FailedUserMessageActions>(failedUserMessageActionsContext, {
    enabled: (id) => !destroyed && hasEditableComposer && !!onFailedMessage
      && store.snapshot.admissionPlacements[id]?.status === 'failed',
    retry: (id) => changeFailedMessage(id, 'retry'),
    discard: (id) => changeFailedMessage(id, 'discard'),
    sendWithoutFailed: (id) => changeFailedMessage(id, 'send_without_failed'),
  });

  async function changeFailedMessage(clientMessageId: string, action: FailedOutboxAction): Promise<void> {
    if (destroyed || !hasEditableComposer || !onFailedMessage) return;
    await onFailedMessage(clientMessageId, action);
  }
  /** Open find in this timeline; closing it returns focus to `opener`. */
  export function openSearch(opener?: HTMLElement): Promise<HTMLInputElement | null> {
    return surface?.openFind(opener) ?? Promise.resolve(null);
  }
  export function closeSearch(): void {
    surface?.closeSearch();
  }
  /** Load and show a commented source that is outside the loaded rows. */
  export function revealCommentSource(source: import('$lib/feedback/types').FeedbackSourceRef): Promise<boolean> {
    return surface?.revealCommentSource(source) ?? Promise.resolve(false);
  }

  let timeline = $state.raw<TimelineController | null>(null);
  let identityRequired = $state(false);
  let ownerRecoveryRevision = $state(0);
  let recoveredTimeline: ReturnType<typeof acquireTimeline> | null = null;
  onDestroy(() => {
    destroyed = true;
    recoveryController?.abort();
    recoveredTimeline?.release();
    recoveredTimeline = null;
  });
  let recoveryController: AbortController | null = null;
  let loading = $state(true);
  let error = $state('');
  let loadFailure: unknown = $state.raw(null);
  // Load errors stay hidden while the global connection banner applies; on
  // restore the timeline reloads.
  const net = useSectionConnectivity({
    hasError: () => !identityRequired && Boolean(error),
    retry: () => {
      if (identityRequired) return;
      if (error) return recover();
    },
  });
  const waitingOffline = $derived(Boolean(error && net.hideErrors && !identityRequired
    && !(loadFailure instanceof ChatV2ApiError && loadFailure.code.startsWith('event_store_'))));
  const hasOlder = $derived(store.snapshot.hasMoreBefore);
  // The timeline view: render window, reading position, older history and find.
  let surface = $state<SurfaceTimeline | null>(null);
  const earlier = $derived(surface?.earlierHistory() ?? { available: false, loading: false });
  let todoDrawerOpen = $state(false);
  let initialPositionSettled = $state(false);
  let initialLoadedPending = $state(false);
  let initialLoadedScopeKey = $state<string | null>(null);
  let scopeGeneration = 0;
  let requestGeneration = 0;
  let snapshotController: AbortController | null = null;
  let items = $derived(store.visibleItems);
  const effectivePreferences = $derived(preferences ?? $userPreferences ?? DEFAULT_USER_PREFERENCES);
  const cycleStates = $derived<TurnCycleState[]>(store.cycleStates);
  const todos = $derived(selectLatestTodoState(items));
  const currentCycleWork = $derived(currentCycleDelegations(
    items,
    cycleStates,
    store.snapshot.runtime?.active_turn?.turn_id,
    scope.conversation_id ?? '',
  ));
  const queue = $derived(store.visibleQueue.messages);
  const effectiveAutoBackfill = $derived(
    autoBackfill ?? (!hasEditableComposer || store.snapshot.historyWindowReduced === true)
  );
  $effect(() => {
    const nextTodos = todos;
    untrack(() => onTodosChange?.(nextTodos));
  });
  $effect(() => {
    const nextWork = currentCycleWork;
    untrack(() => onOngoingWorkChange?.(nextWork));
  });
  $effect(() => {
    const nextQueue = queue;
    untrack(() => onQueueChange?.(nextQueue));
  });
  const displayedFreshness = $derived({ ...stepRun?.deliverable_freshness, ...deliverableFreshness });
  const runtimeActive = $derived(store.snapshot.runtime?.has_active_turn === true);
  const stepRunLive = $derived(stepRun?.status === 'running' || stepRun?.status === 'evaluating');
  const effectiveRuntimeActive = $derived(stepRun ? stepRunLive : runtimeActive);
  const live = $derived(stepRun ? stepRunLive : runtimeActive || activityStatus === 'running' || activityStatus === 'evaluating');

  export function applyQueuedMessageUpdate(
    response: QueueMutationResponse,
    message: QueueMessage,
    content: string
  ): void {
    store.updateQueuedAdmission(message.queue_id, content, message);
    store.applyQueueMutation(response);
  }

  export function applyQueuedMessageDelete(
    response: QueueMutationResponse,
    message: QueueMessage
  ): void {
    store.deleteQueuedAdmission(message.queue_id, message.client_message_id);
    store.applyQueueMutation(response);
  }

  function isAbortError(error: unknown): boolean {
    return error instanceof DOMException && error.name === 'AbortError';
  }

  function abortRequests(): void {
    recoveryController?.abort();
    snapshotController?.abort();
    snapshotController = null;
    surface?.cancelBackfill();
  }

  /** Position a newly loaded scope once its rows render: where it was last read, or at its newest rows. */
  function settleOpening(currentScope: TimelineScope, currentStore: ChatV2Store, scopeVersion: number): void {
    void surface?.settleTransition(
      currentScope.key,
      scopeVersion,
      () => scopeVersion === scopeGeneration && currentStore === store,
    );
  }

  /**
   * Open a scope: paint the cached copy right away and bring it up to date
   * with a cursor sync (which falls back to a snapshot on reset or cursor
   * mismatch). Without a cached copy, load a snapshot as before.
   */
  async function loadInitial(
    currentScope: TimelineScope,
    currentStore: ChatV2Store,
    scopeVersion: number,
    requestVersion: number,
  ): Promise<void> {
    await timeline?.hydrate();
    if (scopeVersion !== scopeGeneration || requestVersion !== requestGeneration || currentStore !== store) return;
    const cached = currentStore.snapshot;
    if (!cached.cursor) {
      await recoverFor(currentScope, currentStore, scopeVersion, requestVersion);
      return;
    }
    loading = false;
    settleOpening(currentScope, currentStore, scopeVersion);
    // Let cached rows complete their initial positioning before a slow catch-up
    // sets loading again; otherwise the entire viewport stays invisible.
    await tick();
    if (scopeVersion !== scopeGeneration || requestVersion !== requestGeneration || currentStore !== store) return;
    await sync();
  }

  async function recoverFor(
    currentScope: TimelineScope,
    currentStore: ChatV2Store,
    scopeVersion: number,
    requestVersion: number,
    forceSnapshot = false,
  ): Promise<void> {
    if (scopeVersion !== scopeGeneration || requestVersion !== requestGeneration) return;
    loading = true;
    error = '';
    loadFailure = null;
    const controller = new AbortController();
    const previousController = snapshotController;
    snapshotController = controller;
    try {
      const pending = timeline!.load({ signal: controller.signal, forceSnapshot });
      // Join before releasing our previous interest so the shared flight does
      // not transiently lose its last consumer and abort its transport.
      previousController?.abort();
      await pending;
      if (
        scopeVersion !== scopeGeneration
        || requestVersion !== requestGeneration
        || controller.signal.aborted
        || currentStore !== store
      ) return;
      if (initialLoadedScopeKey !== currentScope.key || forceSnapshot) {
        if (!initialPositionSettled) settleOpening(currentScope, currentStore, scopeVersion);
        // A refresh never moves a reader who left the newest rows.
        else if (forceSnapshot) surface?.scrollToBottom();
        initialLoadedPending = true;
      }
    } catch (caught) {
       if (scopeVersion !== scopeGeneration || requestVersion !== requestGeneration) return;
      if (controller.signal.aborted || isAbortError(caught)) return;
      // Offline with a cached copy on screen: keep it readable; the reconnect
      // resync brings it up to date.
      if (currentStore.visibleItems.length > 0 && isOfflineError(caught)) {
        if (initialLoadedScopeKey !== currentScope.key) initialLoadedPending = true;
        return;
      }
      error = caught instanceof Error ? caught.message : 'Could not load timeline.';
      loadFailure = caught;
    } finally {
       if (snapshotController === controller) {
         snapshotController = null;
         if (scopeVersion === scopeGeneration && requestVersion === requestGeneration) loading = false;
       }
    }
  }

  async function recover(): Promise<void> {
    if (loadFailure instanceof TimelineProviderConflictError) {
      ownerRecoveryRevision += 1;
      return;
    }
    if (timeline && !timeline.current) {
      const version = scopeGeneration;
      const currentScope = { ...scope };
      const controller = new AbortController();
      recoveryController?.abort();
      recoveryController = controller;
      loading = true;
      try {
        const recovered = await recoverTimeline(currentScope, api, controller.signal, timeline.owner);
        if (controller.signal.aborted || version !== scopeGeneration) {
          recovered.release();
          return;
        }
        recoveredTimeline = recovered;
        ownerRecoveryRevision += 1;
      } catch (caught) {
        if (controller.signal.aborted || version !== scopeGeneration) return;
        loadFailure = caught;
        error = caught instanceof Error ? caught.message : new TimelineOwnershipError().message;
        loading = false;
      } finally {
        if (recoveryController === controller) recoveryController = null;
      }
      return;
    }
    abortRequests();
    const requestVersion = ++requestGeneration;
    await recoverFor({ ...scope }, store, scopeGeneration, requestVersion, true);
  }

  async function sync(): Promise<void> {
    await recoverFor({ ...scope }, store, scopeGeneration, requestGeneration);
  }

  /** Resume live follow after the reader sent a message, once it renders. */
  export function followTail(): void {
    surface?.followTail();
  }

  export async function refresh(): Promise<void> {
    await recover();
  }

  const acquisitionIdentity = $derived(JSON.stringify([
    scope.key, scope.kind, scope.conversation_id ?? null, scope.session_id ?? null,
    scope.task_id ?? null, scope.step_run_id ?? null, scope.parent_session_id ?? null,
    scope.missing_stream === true,
  ]));
  const acquisitionApi = $derived(api);
  const acquisitionRealtime = $derived(realtime);

  $effect(() => {
    void ownerRecoveryRevision;
    void acquisitionIdentity;
    void acquisitionApi;
    void acquisitionRealtime;
    // Parent window publication may replace an equivalent scope object.
    // Only canonical identity or explicit owner recovery can reset this view.
    return untrack(() => {
    abortRequests();
    const currentScope = { ...scope };
    let acquired: ReturnType<typeof acquireTimeline>;
    try {
      acquired = recoveredTimeline ?? acquireTimeline(currentScope, api);
    } catch (caught) {
      if (!(caught instanceof TimelineProviderConflictError)) throw caught;
      timeline = null;
      store = new ChatV2Store();
      identityRequired = true;
      loading = false;
      initialLoadedPending = false;
      loadFailure = caught;
      error = caught.message;
      return;
    }
    recoveredTimeline = null;
    timeline = acquired.controller;
    const currentStore = timeline.store;
    const scopeVersion = ++scopeGeneration;
    const requestVersion = ++requestGeneration;
    store = currentStore;
    loading = true;
    error = '';
    loadFailure = null;
    identityRequired = false;
    initialLoadedPending = false;
    initialLoadedScopeKey = null;
    // A new scope opens in a new window, where it was last read or at its newest rows.
    surface?.reset();
    surface?.adoptTimeline();
    surface?.beginTransition(currentScope.key, scopeVersion);
    let detached = false;
    // The timeline owns the realtime listener and the wire subscription; this
    // view only joins the loads it starts to show their progress and errors.
    const detachLive = acquired.controller.attachLive(realtime, {
      background: compact,
      onSync: () => {
        if (!detached && scopeVersion === scopeGeneration && currentStore === store) void sync();
      },
    });
    const detach = () => {
      if (detached) return;
      detached = true;
      abortRequests();
      detachLive();
      acquired.release();
    };
    const stopOwnership = acquired.controller.onInvalidated(caught => {
      if (scopeVersion !== scopeGeneration) return;
      ++requestGeneration;
      identityRequired = true;
      loadFailure = caught;
      error = caught.message;
      loading = false;
      initialLoadedPending = false;
      initialLoadedScopeKey = null;
      store = new ChatV2Store();
      detach();
    });
    void untrack(() => loadInitial(currentScope, currentStore, scopeVersion, requestVersion)).catch((caught) => {
      if (scopeVersion !== scopeGeneration || detached) return;
      // A current view must settle even when an upstream operation aborts.
      // Only obsolete generations and explicit teardown are silently ignored.
      loadFailure = caught;
      error = caught instanceof Error ? caught.message : 'Could not load timeline.';
      loading = false;
    });
    return () => {
      // Invalidate in-flight loads (cache read, snapshot) so none of them can
      // acquire a realtime subscription after this cleanup released it.
      scopeGeneration += 1;
      requestGeneration += 1;
      abortRequests();
      stopOwnership();
      detach();
    };
    });
  });

  const missingStream = $derived(store.snapshot.scope?.missing_stream === true || scope.missing_stream === true);

  $effect(() => {
    const active = effectiveRuntimeActive;
    untrack(() => onRuntimeActiveChange?.(active));
  });

  $effect(() => {
    if (loading) return;
    // A failed refresh keeps the old timeline on screen, but its runtime is no
    // longer known to be current.
    const runtime = error ? null : store.snapshot.runtime ?? null;
    untrack(() => onRuntimeChange?.(runtime));
  });

  $effect(() => {
    if (!initialLoadedPending || loading || error) return;
    const loadedScopeKey = scope.key;
    if (initialLoadedScopeKey === loadedScopeKey) {
      initialLoadedPending = false;
      return;
    }
    const scopeVersion = scopeGeneration;
    const requestVersion = requestGeneration;
    void tick().then(() => {
      if (
        loadedScopeKey !== scope.key
        || scopeVersion !== scopeGeneration
        || requestVersion !== requestGeneration
        || initialLoadedScopeKey === loadedScopeKey
        || !initialLoadedPending
        || loading
        || error
      ) return;
      initialLoadedPending = false;
      initialLoadedScopeKey = loadedScopeKey;
      untrack(() => onInitialLoaded?.());
    });
  });

</script>

<div
  class="relative flex min-h-0 min-w-0 flex-1 flex-col"
  data-scope-key={store.snapshot.scopeKey ?? scope.key}
  data-cursor={store.snapshot.cursor ?? ''}
  data-has-older={hasOlder ? 'true' : 'false'}
  data-freshness={timeline?.reconciled ? 'current' : 'reconciling'}
>
  {#if missingStream}
    <div class="m-4 rounded-xl border border-warning-border bg-warning-subtle p-4 text-sm text-warning">
      This stream is not available yet.
      {#if onMissingStream}<button class="ml-2 underline" type="button" onclick={onMissingStream}>Refresh</button>{/if}
    </div>
  {/if}
  {#if !compact && (store.snapshot.syncStatus === 'gapped' || (store.snapshot.cursor && !timeline?.reconciled && timeline?.phase === 'error'))}
    <div class="flex items-center justify-between px-4 py-2 text-xs text-muted" data-testid="scoped-timeline-status-row">
      <span role="status">{store.snapshot.syncStatus === 'gapped'
        ? 'Reconnecting…'
        : store.snapshot.cursor && !timeline?.reconciled && timeline?.phase === 'error'
          ? 'Cached · refresh unavailable'
          : ''}</span>
      <Button size="sm" variant="ghost" onclick={recover} disabled={loading}>Retry connection</Button>
    </div>
  {/if}
  {#if earlier.available}
    <div class="shrink-0 px-4 text-center">
      <Button size="sm" variant="ghost" onclick={() => void surface?.loadEarlier()} disabled={loading || earlier.loading}>
        {earlier.loading ? 'Loading earlier history…' : 'Load earlier history'}
      </Button>
    </div>
  {/if}
  <SurfaceTimeline
    bind:this={surface}
    bind:userScrolledUp
    bind:positionSettled={initialPositionSettled}
    bind:searchOpen
    {serverSearch}
    {onHandoffConversation}
    {onProviderSwitchResponse}
    {store}
    timeline={() => timeline}
    {items}
    {scope}
    generation={() => scopeGeneration}
    ready={!loading && !error && (effectiveAutoBackfill || items.length === 0)}
    holdRows={waitingOffline || Boolean(error) || items.length === 0}
    {agent}
    {compact}
    preferences={effectivePreferences}
    deliverableFreshness={displayedFreshness}
    {loading}
    {error}
    live={!hasEditableComposer && showLiveIndicator && live}
    liveLabel={activityStatus === 'evaluating' ? 'Evaluator is reviewing…' : 'Turn running'}
    searchPlaceholder={scope.kind === 'conversation' ? undefined : 'Search loaded subsession history'}
    followPausedLabel="Resume live follow"
    testId="scoped-timeline-viewport"
    class={`relative min-h-0 flex-1 overflow-y-auto overflow-x-hidden overscroll-contain px-2.5 py-1.5 sm:p-4 ${items.length > 0 && !initialPositionSettled && !error ? 'invisible' : ''}`}
    {onViewSession}
    {onOpenWork}
  >
    {#snippet empty()}
      {#if waitingOffline}
        <div class="py-6 text-sm text-muted" role="status">Timeline unavailable. Waiting for connection.</div>
      {:else if error}
        <div class="py-6 text-sm text-danger" role="alert">
          <p>{error}</p>
          <Button class="mt-3" size="sm" variant="secondary" onclick={recover} disabled={loading}>
            Try again
          </Button>
        </div>
      {:else if loading}
        <div class="py-6 text-sm text-muted">Loading timeline…</div>
      {:else if hasOlder}
        <div class="py-6 text-sm text-muted" role="status">Loading earlier timeline history.</div>
      {:else if !(scope.kind === 'task_step' && stepRun) && emptyLabel}
        <div class="py-6 text-sm text-muted">{emptyLabel}</div>
      {/if}
    {/snippet}
    {#snippet footer()}
      {#if scope.kind === 'task_step' && stepRun}
        <TaskStepOutcomeEpilogue {stepRun} deliverableFreshness={displayedFreshness}
          timelineDeliverableIds={items.flatMap(item => item.kind === 'assistant_deliverable' ? [item.deliverable_id] : [])} />
      {/if}
    {/snippet}
  </SurfaceTimeline>
  {#if showTodoDrawer && todos.length > 0}
    <div class="shrink-0 border-t border-separator px-4 py-3">
      <TimelineTodoDrawer {todos} bind:open={todoDrawerOpen} />
    </div>
  {/if}
  {#if showQueuedMessages && queue.length > 0}
    <div class="shrink-0 border-t border-separator px-4 py-2" data-testid="scoped-timeline-queue">
      <p class="text-[10px] font-semibold uppercase tracking-wider text-quiet">Queued</p>
      {#each queue as queued (queued.queue_id)}
        <p class="mt-1 truncate text-xs text-secondary" data-testid={`scoped-queued-message-${queued.queue_id}`}>{queued.content}</p>
      {/each}
    </div>
  {/if}
</div>
