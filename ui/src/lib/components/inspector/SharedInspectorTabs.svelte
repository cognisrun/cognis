<script lang="ts">
  import { api } from '$lib/api/client';
  import { chatV2Api } from '$lib/chat-v2/api';
  import type { ActivityOverviewResponse, TimelineScope, WorkCategory, WorkstreamRef } from '$lib/chat-v2/types';
  import type { WorkInitialFocus } from '$lib/work/workFocus';
  import { selectedWorkSubtreeScope } from '$lib/inspectorTreeNavigation';
  import type { ChatV2Store } from '$lib/chat-v2/store.svelte';
  import InspectorOverview from '$lib/components/inspector/LazyInspectorOverview.svelte';
  import SessionDetailsContent, { type SessionDetailsData } from '$lib/components/session/SessionDetailsContent.svelte';
  import type { SessionDetailsProps } from '$lib/components/session/session-details-types';
  import TimelineDiagnosticExport from '$lib/components/chat/TimelineDiagnosticExport.svelte';
  import InspectorTabStrip from './InspectorTabStrip.svelte';
  import WorkView from '$lib/components/work/LazyWorkView.svelte';
  import {
    getActivityOverviewEntry,
    invalidateActivityOverview,
    isActivityOverviewAbort,
    requestActivityOverview,
  } from '$lib/activityOverviewCache';
  import type { Agent, ContextUsage } from '$lib/types/api';
  import { untrack, type Snippet } from 'svelte';
  import { nodeMatchesFocus } from '$lib/activityTreeState';
  import { useSectionConnectivity } from '$lib/connectivity-section.svelte';
  import ConversationUsagePanel from './ConversationUsagePanel.svelte';
  import { usageAnalyticsEnabled } from '$lib/system';
  import type { ConversationInfoTab } from '$lib/stores/conversationInfo.svelte';

  let {
    scope,
    treeScope: treeScopeProp,
    sessionId,
    agents = [],
    initialTab = 'overview',
    activeTab = $bindable<ConversationInfoTab>('overview'),
    idPrefix = 'shared-inspector',
    testIdPrefix = 'shared-inspector',
    onChange,
    onViewSession,
    contextUsage = null,
    diagnosticsFreshness = 'unavailable',
    tabStrip = true,
    narrow = true,
    lead,
    runtimeActiveSessionIds = [],
    sessionDetail,
    sessionDetails = {},
    diagnosticStore,
    onSourceFocus,
  }: {
    scope: TimelineScope;
    /** The whole work tree's scope (the conversation's) while a nested session is shown. */
    treeScope?: TimelineScope;
    sessionId: string;
    agents?: Agent[];
    initialTab?: ConversationInfoTab;
    activeTab?: ConversationInfoTab;
    idPrefix?: string;
    testIdPrefix?: string;
    onChange?: (tab: ConversationInfoTab) => void;
    onViewSession?: (sessionId: string, node?: WorkstreamRef) => void;
    contextUsage?: ContextUsage | null;
    diagnosticsFreshness?: 'idle' | 'current' | 'updating' | 'reconnecting' | 'unavailable';
    /** False when the host renders the tab strip in its own header (bound through activeTab). */
    tabStrip?: boolean;
    /** The overview's compact layout (an overlaid or narrow inspector). */
    narrow?: boolean;
    /** Host content above every tab (what the inspector describes, a way back). */
    lead?: Snippet;
    /** Sessions the host sees running live, ahead of the next overview read. */
    runtimeActiveSessionIds?: string[];
    /** Session details the host already reads; omitted, the inspector reads them itself. */
    sessionDetail?: SessionDetailsData | null;
    /** Host actions and data for the Session tab (star, archive, delete, runtime). */
    sessionDetails?: Omit<SessionDetailsProps, 'detail' | 'sessionId' | 'runtimeDetailsFooter'>;
    /** The displayed transcript's store, for the diagnostic export in the Session tab. */
    diagnosticStore?: () => ChatV2Store | null;
    /** Work's source reader takes focus (an overlaid inspector gives way to it). */
    onSourceFocus?: () => void;
  } = $props();
  const treeScope = $derived(treeScopeProp ?? scope);

  let workCategory = $state<WorkCategory | 'results'>('files');
  let workFocus = $state<WorkInitialFocus | null>(null);
  const hostSession = $derived(sessionDetail !== undefined);
  $effect(() => {
    if (!$usageAnalyticsEnabled && activeTab === 'usage') activeTab = 'overview';
  });
  let overview = $state<ActivityOverviewResponse | null>(null);
  // An opened session's overview shows its own activity inside the conversation's whole tree.
  let tree = $state<ActivityOverviewResponse | null>(null);
  const nested = $derived(treeScope.key !== scope.key);
  const shownOverview = $derived(
    overview && nested && tree ? { ...overview, workstreams: tree.workstreams } : overview,
  );
  let session = $state<SessionDetailsData | null>(null);
  let overviewLoading = $state(false);
  let sessionLoading = $state(false);
  let overviewError = $state<string | null>(null);
  let sessionError = $state<string | null>(null);
  let generation = 0;
  let overviewGeneration = 0;
  let sessionGeneration = 0;
  let overviewAbortController: AbortController | null = null;
  // Hidden while the global connection banner applies; reload on restore.
  const net = useSectionConnectivity({
    hasError: () => Boolean(overviewError || sessionError),
    retry: () => load(activeTab),
  });
  const focusedSession = $derived(
    shownOverview?.workstreams.find((node) => nodeMatchesFocus(node, sessionId)) ?? null,
  );

  /** The whole tree for a nested session; a failure keeps the session's own tree. */
  async function loadTree(signal: AbortSignal, scopeGeneration: number): Promise<void> {
    const requested = treeScope;
    if (requested.key === scope.key) return;
    const cached = getActivityOverviewEntry(requested);
    if (cached) tree = cached.value;
    if (cached?.state === 'fresh') return;
    try {
      const next = await requestActivityOverview(
        requested,
        (requestSignal) => chatV2Api.activityOverview(requested, { signal: requestSignal }),
        { signal },
      );
      if (scopeGeneration === generation && requested.key === treeScope.key) tree = next;
    } catch {
      // The opened session's own overview still renders.
    }
  }

  function refreshOverview(): void {
    invalidateActivityOverview(scope.key);
    if (nested) invalidateActivityOverview(treeScope.key);
    void load('overview');
  }

  async function load(tab = activeTab): Promise<void> {
    const scopeGeneration = generation;
    const requestGeneration = tab === 'overview'
      ? ++overviewGeneration
      : ++sessionGeneration;
    let requestController: AbortController | null = null;
    if (tab !== 'overview') {
      overviewAbortController?.abort();
      overviewAbortController = null;
    }
    const blocksActiveTab = untrack(
      () => (tab === 'overview' && !overview) || (tab === 'session' && !session),
    );
    if (blocksActiveTab) {
      if (tab === 'overview') overviewLoading = true;
      if (tab === 'session') sessionLoading = true;
    }
    if (tab === 'overview') overviewError = null;
    if (tab === 'session') sessionError = null;
    try {
      if (tab === 'overview') {
        const cached = getActivityOverviewEntry(scope);
        if (cached) {
          overview = cached.value;
          if (cached.state === 'fresh' && (!nested || getActivityOverviewEntry(treeScope)?.state === 'fresh')) {
            tree = nested ? getActivityOverviewEntry(treeScope)?.value ?? null : null;
            return;
          }
        }
        overviewAbortController?.abort();
        requestController = new AbortController();
        overviewAbortController = requestController;
        void loadTree(requestController.signal, scopeGeneration);
        const next = await requestActivityOverview(
          scope,
          (signal) => chatV2Api.activityOverview(scope, { signal }),
          { signal: requestController.signal },
        );
        if (scopeGeneration === generation && requestGeneration === overviewGeneration) overview = next;
      } else if (tab === 'session' && !session && !untrack(() => hostSession)) {
        const next = await api.sessions.intarisDetail(sessionId);
        if (scopeGeneration === generation && requestGeneration === sessionGeneration) session = next;
      }
    } catch (caught) {
      const current = scopeGeneration === generation && (
        (tab === 'overview' && requestGeneration === overviewGeneration)
        || (tab === 'session' && requestGeneration === sessionGeneration)
      );
      if (current && !isActivityOverviewAbort(caught)) {
        const message = caught instanceof Error ? caught.message : 'Could not load inspector data.';
        if (tab === 'overview') overviewError = message;
        if (tab === 'session') sessionError = message;
      }
    } finally {
      if (overviewAbortController === requestController) {
        overviewAbortController = null;
      }
      if (scopeGeneration === generation && blocksActiveTab) {
        if (tab === 'overview' && requestGeneration === overviewGeneration) overviewLoading = false;
        if (tab === 'session' && requestGeneration === sessionGeneration) sessionLoading = false;
      }
    }
  }

  function selectTab(id: ConversationInfoTab): void {
    workTarget = null;
    activeTab = id;
    onChange?.(activeTab);
  }

  // Work for a tree node other than the displayed one, valid only while the displayed scope is unchanged.
  let workTarget = $state<{ from: string; scope: TimelineScope } | null>(null);
  const workScope = $derived(workTarget?.from === scope.key ? workTarget.scope : scope);

  function nodeWorkScope(sessionId: string): TimelineScope | null {
    const node = shownOverview?.workstreams.find(item => item.session_id === sessionId
      || Boolean(item.backing_session_ids?.includes(sessionId)));
    if (!node) return null;
    if (node.key === node.root_key) return treeScope;
    return selectedWorkSubtreeScope(node.conversation_id ?? treeScope.conversation_id ?? '', node.session_id);
  }

  export function openWork(category: WorkCategory, focus: WorkInitialFocus | null = null, sessionId?: string): void {
    const target = sessionId ? nodeWorkScope(sessionId) : null;
    workTarget = target && target.key !== scope.key ? { from: scope.key, scope: target } : null;
    workCategory = category === 'deliverables' ? 'results' : category;
    workFocus = focus;
    activeTab = 'work';
    onChange?.(activeTab);
  }
  const shownSession = $derived(hostSession ? sessionDetail ?? null : session);

  $effect(() => {
    const scopeKey = scope.key;
    const treeKey = treeScope.key;
    const requestedSessionId = sessionId;
    void scopeKey;
    void treeKey;
    void requestedSessionId;
    overviewAbortController?.abort();
    overviewAbortController = null;
    overview = getActivityOverviewEntry(scope)?.value ?? null;
    tree = untrack(() => nested) ? getActivityOverviewEntry(treeScope)?.value ?? null : null;
    session = null;
    overviewLoading = false;
    sessionLoading = false;
    overviewError = null;
    sessionError = null;
    if (untrack(() => activeTab !== 'usage')) activeTab = untrack(() => initialTab);
    generation += 1;
  });

  $effect(() => {
    const tab = activeTab;
    void load(tab);
  });
  $effect(() => () => {
    generation += 1;
    overviewAbortController?.abort();
    overviewAbortController = null;
  });
  $effect(() => {
    const scopeKey = scope.key;
    const treeKey = treeScope.key;
    if (typeof window === 'undefined') return;
    const refresh = (event: Event): void => {
      const detail = (event as CustomEvent<{
        scopeKey?: string;
        overviewAdvanced?: boolean;
      }>).detail;
      // Another tab reads its own data; Overview reloads when it is shown.
      if (detail?.overviewAdvanced === false || untrack(() => activeTab) !== 'overview') return;
      const invalidated = detail?.scopeKey;
      if (!invalidated || invalidated === scopeKey || invalidated === treeKey) void load('overview');
    };
    window.addEventListener('cognis:work-invalidated', refresh);
    return () => window.removeEventListener('cognis:work-invalidated', refresh);
  });
</script>

<div class="bg-transparent" data-testid="shared-inspector-tabs">
  {#if tabStrip}<InspectorTabStrip {activeTab} {idPrefix} {testIdPrefix} onChange={selectTab} />{/if}
  <div id={`${idPrefix}-panel-${activeTab}`} class:mt-4={tabStrip} role="tabpanel" aria-labelledby={`${idPrefix}-tab-${activeTab}`}>
    {#if lead}{@render lead()}{/if}
    {#if (activeTab === 'overview' && (overviewLoading || (overviewError && net.hideErrors)) && !overview) || (activeTab === 'session' && (sessionLoading || (sessionError && net.hideErrors)) && !shownSession)}
      <p class="text-xs text-quiet">Loading inspector…</p>
    {:else if activeTab === 'overview' && overviewError && !overview}
      <p class="text-xs text-danger" role="alert">{overviewError}</p>
    {:else if activeTab === 'session' && sessionError && !shownSession}
      <p class="text-xs text-danger" role="alert">{sessionError}</p>
    {:else if activeTab === 'overview' && shownOverview}
      <InspectorOverview overview={shownOverview} {agents} {focusedSession} focusedSessionId={sessionId} {contextUsage} {diagnosticsFreshness}
        {runtimeActiveSessionIds} focusedSessionRuntimeActive={runtimeActiveSessionIds.includes(focusedSession?.session_id ?? sessionId)}
        onOpenWork={(category, sessionId, focus) => openWork(category, focus ?? null, sessionId)} onRefresh={refreshOverview} {onViewSession} {narrow} />
    {:else if activeTab === 'work'}
      <WorkView scope={workScope} initialTab={workCategory === 'deliverables' ? 'results' : workCategory} forceInitialTab initialFocus={workFocus} {onSourceFocus} {onViewSession} />
    {:else if activeTab === 'usage'}
      <ConversationUsagePanel {scope} />
    {:else if activeTab === 'session' && shownSession}
      {#snippet diagnostics()}
        {@const store = diagnosticStore?.()}
        {#if store && store.snapshot.scopeKey === scope.key}
          <TimelineDiagnosticExport clientState={store.snapshot} visibleItems={store.visibleItems} />
        {/if}
      {/snippet}
      <SessionDetailsContent
        {...sessionDetails}
        detail={shownSession}
        {sessionId}
        runtimeDetailsFooter={diagnosticStore ? diagnostics : undefined}
      />
    {/if}
  </div>
</div>
