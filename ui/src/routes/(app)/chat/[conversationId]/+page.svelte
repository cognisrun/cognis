<script lang="ts">
  import { ListeningCues } from '$lib/utils/listening-cues';
  import { provideFeedbackContext } from '$lib/feedback/context';
  import { CommentWorkspace, provideCommentWorkspace } from '$lib/feedback/comment-workspace';
  import ChatHeaderActions from '$lib/components/chat/ChatHeaderActions.svelte';
  import { provideChatNavigation } from '$lib/chat-v2/navigation';
  import { conversationOrigin } from '$lib/chat-v2/conversation-origin';
  import { performManagedAction } from '$lib/chat-v2/managed-actions';
  import ManagedChannelBadge from '$lib/components/ManagedChannelBadge.svelte';
  import GitFork from 'lucide-svelte/icons/git-fork';
  import { isWorkspaceReplica, openNativeConversationWindow } from '$lib/native/host';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import WaitingRefreshStatus from '$lib/components/WaitingRefreshStatus.svelte';
  import { WaitingActivity } from '$lib/complete-waiting';
  import { RefreshCooldown, SidebarRefreshController, overlaySidebarRows, updateSidebarRow, type RefreshAttempt } from '$lib/sidebar-refresh';
  import { SidebarRefreshLifecycle } from '$lib/sidebar-refresh-lifecycle';
  import { onDestroy, onMount, setContext, tick, untrack } from 'svelte';
  import { get } from 'svelte/store';
  import { fade } from 'svelte/transition';
import ArrowLeft from 'lucide-svelte/icons/arrow-left';
import ArrowUp from 'lucide-svelte/icons/arrow-up';
import Square from 'lucide-svelte/icons/square';
import Check from 'lucide-svelte/icons/check';
import ChevronDown from 'lucide-svelte/icons/chevron-down';
import ChevronUp from 'lucide-svelte/icons/chevron-up';
import ChevronsLeft from 'lucide-svelte/icons/chevrons-left';
import ChevronsRight from 'lucide-svelte/icons/chevrons-right';
import Copy from 'lucide-svelte/icons/copy';
import ExternalLink from 'lucide-svelte/icons/external-link';
import Info from 'lucide-svelte/icons/info';
import Menu from 'lucide-svelte/icons/menu';
import Plus from 'lucide-svelte/icons/plus';
import RefreshCw from 'lucide-svelte/icons/refresh-cw';
import Search from 'lucide-svelte/icons/search';
import Filter from 'lucide-svelte/icons/filter';
import Star from 'lucide-svelte/icons/star';
import X from 'lucide-svelte/icons/x';

  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import ActivityAvatar from '$lib/components/ActivityAvatar.svelte';
  import { loadAttentionActionDialog, loadPendingInteractions, loadQueuedMessagesPanel, loadInspectorTabs, loadManagedConversationControls, loadRateLimitProviderSwitch, loadSurfaceSession } from '$lib/components/lazy-component';
  import type SurfaceSession from '$lib/components/chat-surface/SurfaceSession.svelte';
  import { SessionNavigation } from '$lib/components/chat-surface/session-navigation.svelte';
  import type { SessionDetailsProps } from '$lib/components/session/session-details-types';
  import DeferredView from '$lib/components/DeferredView.svelte';
  import { agentQuickProfileSelection } from '$lib/agent-quick-switch';
  import SurfaceTimeline from '$lib/components/chat-surface/SurfaceTimeline.svelte';
  import SurfaceComposer, { type ComposerSubmitted } from '$lib/components/chat-surface/SurfaceComposer.svelte';
  import { findTarget } from '$lib/find';
  import SidebarConversationRow from '$lib/components/chat/SidebarConversationRow.svelte';
  import ConversationInfoDrawer from '$lib/components/ConversationInfoDrawer.svelte';
  import LoadingState from '$lib/components/LoadingState.svelte';
  import { appContactBindingId, shouldReplaceAgentSidebarConversation } from '$lib/app-contacts';
  import { openQuickChat } from '$lib/chat/quick-chat';
  import { agentPlaceholder, isWebContextType, remoteAgent } from '$lib/chat/remote-agents';
  import RemoteAgentLabel from '$lib/components/federation/RemoteAgentLabel.svelte';
  import { handoffChat } from '$lib/chat/quick-chat-entries';
  import { quickChatShortcutLabel } from '$lib/palette/shortcuts';
  import { DOCUMENT_CHAT_CHANNEL, TASKS_CHANNEL, channelDisplayLabel, initialSelectedChannels, parseStoredMultiFilter } from '$lib/chat-page';
  import { isDocumentChat } from '$lib/managed-channel';
  import ProviderUnavailableNotices from '$lib/components/ProviderUnavailableNotices.svelte';
  import ChatV2TimelineList from '$lib/components/chat-v2/ChatV2TimelineList.svelte';
  import ChatV2TimelineItemRenderer from '$lib/components/chat-v2/ChatV2TimelineItemRenderer.svelte';
  import ConversationProjectControl from '$lib/components/projects/ConversationProjectControl.svelte';
  import InspectorTabStrip from '$lib/components/inspector/InspectorTabStrip.svelte';
  import { prefetchInspectorPanels } from '$lib/components/inspector/inspector-panels-loader';
  import SessionDetailsButton from '$lib/components/session/SessionDetailsButton.svelte';
  import { conversationYoloEnabled, sessionYoloEnabled } from '$lib/yolo-mode';
  import type { WorkInitialFocus } from '$lib/work/workFocus';
  import TimelineOngoingWorkDrawer from '$lib/components/timeline/TimelineOngoingWorkDrawer.svelte';
  import TimelineViewport from '$lib/components/timeline/TimelineViewport.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { documentReturn, documentReturnLabel, leaveChat, leaveChildConversation } from '$lib/navigation/document-return';
  import Card from '$lib/components/ui/Card.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import ConversationIconButton from '$lib/components/chat/ConversationIconButton.svelte';
  import TopicIcon from '$lib/components/TopicIcon.svelte';
  import PullToRefresh from '$lib/components/ui/PullToRefresh.svelte';
  import Tooltip from '$lib/components/ui/Tooltip.svelte';
  import { api, asApiError } from '$lib/api/client';
  import { dashboardConversationWaitingReason } from '$lib/dashboard/dashboard';
  import { partitionSidebarConversationLanes } from '$lib/conversation-sidebar';
  import { mergeWaitingConversations, reconcileWaitingSnapshot } from '$lib/complete-waiting';
  import { ObservedConversationReadTracker, withKnownRead } from '$lib/dashboard/conversation-read';
  import { hostAllowsObservation, nativeVisibility } from '$lib/native/host';
  import { getSessionInfo, mergeRuntimeSelection, newestRuntimeSelection, setSessionInfo, mergeSessionInfo, mergeSessionContextUsage, sessionInfoFromDetail, type SessionInfoData } from '$lib/sessionInfoCache';
  import { acceptsSessionDiagnostics, diagnosticsForSession, mergeContextUsage, runtimeModelPresentation } from '$lib/sessionDiagnostics';
  import { diagnosticsFreshness, FocusedSessionDiagnosticsController, type FocusedSessionDiagnosticsState } from '$lib/focusedSessionDiagnostics';
  import { buildConversationUrl, conversationPendingSnapshotFlags, managedInteractionVisibleInScope, conversationMatchesSidebarProjectionFilter, shouldInsertDirectlyLoadedConversation, fallbackAgentForConversation, conversationAttentionDotClass, conversationAttentionLabel, conversationAttentionTone, conversationActivityValue, conversationReadAcknowledgementAt, conversationShowsAttentionDot, conversationStatusFilterForConversation, conversationTurnModeTone, conversationUpdatedRowPatch, orderedConversationUpdatedRowPatch, chatV2RuntimeConversationPatch, getConversationRetryScope, groupConversationsByActivity, lastOpenedConversationEntry, managedConversationTurnState, mergeAuthoritativeSidebarConversation, mergeConversationPreservingActivity, reconcileConversationWithChatRuntime, mobileConversationStatusLabel, initialConversationFiltersOpen, mergeConversationRowPatch, mergeSidebarConversationRows, removeSidebarConversationRow, getNextHistoryAfterSeq, isCurrentConversationLoad, startCachedTimelineRefresh, isForeignSessionTimelineEvent, isLastOpenedConversationStorageKey, SidebarRevisionAdmission, SerialInvalidationCoalescer, isAgentDirectConversationSummary, lastOpenedConversationStorageKey, normalizeChatModeTone, optimisticConversationTurnPatch, parseConversationStatusFilter, parseLastOpenedConversationEntry, conversationStatePatchForAuthority, conversationStateTurnActivity, rememberSidebarProjectionSnapshot, serializeLastOpenedConversationEntry, isPreSessionChatConversation, pendingNotificationTypesFromNotifications, setConversationStatusSearchParam, shouldAttemptStaleRuntimeRefresh, shouldApplyPendingNotificationRefresh, shouldApplySidebarProjectionRefresh, shouldDebounceConversationViewRefresh, shouldDebounceSidebarResync, shouldRecoverMissingConversationRow, isConversationSwitchStale, shouldApplyChatMutationResponse, shouldApplyChatV2Recovery, shouldClearRecoverableRetry, settleWithTimeout, ChatV2CanonicalRecoveryCoalescer, beginCanonicalTimelineAuthority, acceptCanonicalTimelineBase, canonicalTimelineBaseIsAccepted, transitionCanonicalTimelineAuthority, canonicalTimelineAuthorityIsReady, type CanonicalTimelineAuthority, nextControllerRecoveryDelayMs, shouldContinueControllerRecovery, shouldRefreshForStaleRuntime, deriveChatV2ViewProjection, isRuntimeSnapshotOlderThanView, shouldAdoptConversationSessionId, nextConversationLoadId, nextPollDelayMs, type ChatModeTone, type ConversationStatusFilter, CHAT_STORAGE_KEYS, CHAT_PINNED_INSPECTOR_GAP, CHAT_PINNED_INSPECTOR_MIN_CHAT_WIDTH, conversationInspectorFits, canShowConversationLifecycleActions, reconcileRenderedOverviewSources, CONVERSATION_SWITCH_TIMEOUT_MS, SESSION_LOG_POLL_INTERVAL_MS } from '$lib/chat-page';
  import { edgeSwipe } from '$lib/actions/edgeSwipe';
  import { keyboardAvoidance } from '$lib/actions/keyboard-avoidance';
  import { scrollPersist } from '$lib/actions/scrollPersist';
  import { auth } from '$lib/stores/auth';
  import { backgroundWork as backgroundWorkStore, publishBackgroundWork } from '$lib/stores/backgroundWork';
  import { chatTaskWork, chatWork } from '$lib/stores/chatWork';
  import { confirmAction } from '$lib/stores/confirm';
  import {
    contextUsageProfileLabel,
    conversationChannelLabel,
    conversationTaskId,
    isManagedConversation,
    moveConversationToProject,
    setConversationStepProfile,
    setConversationVisibility,
  } from '$lib/conversation-settings';
  import { mobileNavOpen as mobileNavOpenStore, requestOpenMobileNav } from '$lib/stores/mobileNav';
  import { INSPECTOR_MIN_WIDTH, conversationInfoDrawer, restoredInspectorOpen, type ConversationInfoTab } from '$lib/stores/conversationInfo.svelte';
  import { registerOverlay } from '$lib/stores/overlays';
  import { invalidateWorkScope } from '$lib/work/workViewState';
  import { canAttemptPwaAuxiliaryWindow, displayMode } from '$lib/stores/pwa';
  import { onTabReset } from '$lib/stores/tabReset';
   import { addToast } from '$lib/stores/toasts';
   import { loadUserPreferences, userPreferences } from '$lib/stores/userPreferences';
   import { hasConservativeTouchKeyboardFallback, viewportMetrics } from '$lib/stores/viewport';
  import { haptic } from '$lib/haptics';
  import { enableWebPush, hasDismissedWebPushPrompt, hasEnabledWebPush, isWebPushSupported, needsIosHomeScreenInstall, notifyIfHidden, permissionState, reconcileWebPushSubscription, setWebPushPromptDismissed, wantsWebPush } from '$lib/notifications';
  import { buildLinkedServiceUrl, openUrlInNewTab } from '$lib/config';
  import { workspaceHealth } from '$lib/system';
  import { cleanSearchSnippet } from '$lib/chat-search';
    import { chatV2Api } from '$lib/chat-v2/api';
     import { dispatchChatComposerMessage, normalizeChatComposerInput } from '$lib/chat-v2/composer-dispatch';
     import { visibleQueuedMessages } from '$lib/chat-v2/queue-presentation';
    import SelectedSessionLead from '$lib/components/chat-surface/SelectedSessionLead.svelte';
   import { conversationActivityState } from '$lib/conversation-activity';
   import { createClientPerformanceTiming } from '$lib/chat-v2/client-performance';
  import { failedUserMessageActionsContext, forkAssistantMessageContext, type FailedUserMessageActions, type ForkAssistantMessage } from '$lib/chat-message-actions';
   import { conversationTimelineScope, type WorkCategory, type WorkstreamRef } from '$lib/chat-v2/types';
  import { createIndexedDbChatV2Outbox } from '$lib/chat-v2/outbox';
  import type { ConversationController } from '$lib/chat-v2/conversation-controller.svelte';
   import { documentCoordination } from '$lib/document-coordination';
    import { conversationComposer } from '$lib/chat-v2/conversation-composer';
    import { emptyComposerInput } from '$lib/chat-v2/composer-hydration';
      import type { FailedOutboxAction } from '$lib/chat-v2/outbox-send';
   const pageDataOwner = typeof window === 'undefined' ? null : documentCoordination().storageName('offline-cache');
  import { attachmentUploads } from '$lib/chat-v2/attachment-uploads';
  import { allDraftAttachmentLists } from '$lib/chat-v2/unsent-recovery';
  import { isOfflineError, offlineCache } from '$lib/offline/cache';
  import { recordPerf } from '$lib/perf-log';
  import { ChatV2Store } from '$lib/chat-v2/store.svelte';
  import { SideThreadHub } from '$lib/side-threads/hub.svelte';
  import { provideSideThreads } from '$lib/side-threads/context';
  import { acquireTimeline, recoverTimeline, TimelineOwnershipError, peekTimeline, type TimelineController } from '$lib/chat-v2/timeline-controller.svelte';
  import { ConversationPreloadScheduler } from '$lib/chat-v2/preload-scheduler';
  import { isActiveDelegationItem, isInlineLiveTimelineItem, isPinnedTransientNotice, isRenderableTimelineItem, selectActivePinnedTransientNotice, selectLatestTodoState } from '$lib/chat-v2/selectors';
  import { selectFailedTurnRecovery } from '$lib/chat-v2/recovery';
  import RecoveryBanner from '$lib/components/RecoveryBanner.svelte';
  import type { ChatRealtimeFrame, ChatSnapshot, QueueMessage, QueueMutationResponse, RuntimeOverlaySnapshot, TimelineItem as ChatV2TimelineItem } from '$lib/chat-v2/types';
  import { visibleTodos as activeVisibleTodos } from '$lib/todos';
  import { activeRootSessionLineageIds, backgroundWorkItemIsRunning, currentCycleDelegations, directChildBackgroundWork, mergeCurrentCycleDelegations, overlayManagedConversationStatus } from '$lib/ongoing-work';
  import { localPerformanceMetrics, mergeLatestPerformance } from '$lib/generation-performance';
  import { childViewForWorkstream, eventNeedsTreeRefresh } from '$lib/childView';
  import { isTerminalSessionStatus } from '$lib/session-status';
  import type { ActiveThinkingSnapshot, Agent, AgentDirectChat, AttentionActionDetail, AttentionActionSummary, BackgroundWorkItem, CognisWebSocketEvent, ContextUsage, Conversation, ConversationSearchMatch, ConversationStateEnvelope, ConversationTodoItem, GenerationPerformanceSnapshot, MessageEvent, Notification, Project, QueuedMessage, ResourceVisibility, Session, SidebarProjection } from '$lib/types/api';
  import { wsClient } from '$lib/ws/client';
  import { connectivity, isConnectivityError, onConnectivityRestored } from '$lib/connectivity';
  import { TimelineViewportStateStore, type TimelineViewportAnchor, type TimelineViewportState } from '$lib/timeline-viewport-state';
  import type { Snapshot } from '@sveltejs/kit';

  let initializing = $state(true);
  let initialLoadTimedOut = $state(false);
  let switchingConversationId = $state<string | null>(null);
  let switchingConversation = $derived(switchingConversationId !== null);
  let initialConversationResolved = $state(false);
  let error = $state('');
  let historyError = $state('');
  let sessionsError = $state('');
  let conversations = $state<Conversation[]>([]);
  let waitingConversations = $state<Conversation[]>([]);
  let waitingLoadError = $state<string | null>(null);
  let availableChannelTypes = $state<string[]>([]);
  let conversationCursor: string | null = null;
  let conversationsHasMore = $state(false);
  let conversationListLoading = $state(false);
  let conversationListRefreshing = $state(false);
  let conversationListLoadCount = 0;
  let conversationSearch = $state('');
  let conversationSearchResults = $state<ConversationSearchMatch[]>([]);
  let conversationSearchLoading = $state(false);
  let conversationSearchSubmitted = $state('');
  let conversationSearchError = $state('');
  let conversationTitleSearchResults = $state<Conversation[]>([]);
  let conversationTitleSearchCursor = $state<string | null>(null);
  let conversationTitleSearchHasMore = $state(false);
  let conversationTitleSearchLoading = $state(false);
  let conversationTitleSearchError = $state('');
  let conversationTitleSearchRequestId = 0;
  let historySectionNow = $state(new Date());
  let expandedSearchSessionIds = $state<string[]>([]);
  let searchEnabled = $state(true);
  let isWindowMode = $derived(page.url.searchParams.get('window') === '1');
  let isStandalonePwa = $derived($displayMode === 'standalone');
  let canOpenAuxiliaryWindow = $derived(canAttemptPwaAuxiliaryWindow());
  let chatSearchOpen = $state(false);
  let conversationSidebar = $state<HTMLElement | null>(null);
  // A search the address asks for (a sidebar search result): its query and the match to select.
  const chatSearchSeed = $derived.by(() => {
    const query = page.url.searchParams.get('search')?.trim() ?? '';
    return query
      ? { query, session: page.url.searchParams.get('searchSession'), ref: page.url.searchParams.get('searchRef') }
      : null;
  });
  let agents = $state<Agent[]>([]);
  let agentDirectChats = $state<AgentDirectChat[]>([]);
  // One owner-wide copy shared with every other surface, so it survives route
  // changes the way cached conversation rows do.
  const backgroundWork = $derived($backgroundWorkStore);
  // Chat-local work plus the tasks and managed conversations the work store reports.
  const chatWorkItems = $derived($chatWork);
  // Work reads change it without a sidebar read; keep the sidebar copies,
  // including the device copy written when the page is hidden, current.
  $effect(() => {
    if (!backgroundWork.generated_at) return;
    untrack(() => rememberSidebarProjection());
  });
  let sidebarProjectionLoaded = $state(false);
  let sidebarProjectionFailed = $state(false);
  let currentConversation = $state<Conversation | null>(null);
  type ChatTodo = ConversationTodoItem & { priority: string };
  let conversationTodoSnapshots = $state<Record<string, ChatTodo[]>>({});
  let conversationSubloadsLoading = $state(false);
  let cachedConversationRefreshing = $state(false);
  // A cached view refreshes silently. The banner appears only when the refresh
  // request itself runs longer than this; the clock starts when the refresh
  // starts, not while the cached view is still mounting. Offline is announced by
  // the global connection banner.
  const CACHED_REFRESH_BANNER_DELAY_MS = 1_500;
  let cachedRefreshStarted = $state(false);
  let cachedRefreshBannerVisible = $state(false);
  $effect(() => {
    if (!cachedConversationRefreshing || !cachedRefreshStarted) {
      cachedRefreshBannerVisible = false;
      return;
    }
    const timer = setTimeout(() => { cachedRefreshBannerVisible = true; }, CACHED_REFRESH_BANNER_DELAY_MS);
    return () => clearTimeout(timer);
  });
  let canonicalTimelineAuthority = $state<CanonicalTimelineAuthority>({
    conversationId: null,
    routeGeneration: 0,
    status: 'loading',
    baseAccepted: false,
  });
  let canonicalTimelineApplyRevision = 0;
    provideFeedbackContext({ get context(): import('$lib/feedback/types').FeedbackContext {
      const id = conversationIdFromRoute();
      return id ? { kind: 'chat', conversation_id: id } : { kind: 'standalone' };
    } });
    const commentWorkspace = new CommentWorkspace(() => !!currentConversation && !isReadOnly(currentConversation));
    const commentState = commentWorkspace.state;
    provideCommentWorkspace(commentWorkspace);
    const sideThreads = new SideThreadHub();
    provideSideThreads(sideThreads);
    $effect(() => {
      const id = currentConversation?.conversation_id ?? null;
      const writable = !!currentConversation && !isReadOnly(currentConversation);
      untrack(() => sideThreads.bind(id, writable));
    });
    onDestroy(() => sideThreads.dispose());
    $effect(() => { commentWorkspace.reset(conversationIdFromRoute() ?? ''); });
    onMount(() => documentCoordination().onInvalidated(() => commentWorkspace.dispose()));
    onDestroy(() => commentWorkspace.dispose());
  // The conversation controller owns the send pipeline (outbox, drain, retries, stop), the session runtime and the
  // requests waiting for the user, shared with every window and panel showing this conversation; the shared composer
  // owns the input. Its chunk is not on the chat's first paint: it loads right after the page, and a send waits for it.
  type ConversationModule = typeof import('$lib/chat-v2/conversation-controller.svelte');
  let conversationModule = $state.raw<ConversationModule | null>(null);
  let conversationModuleLoad: Promise<ConversationModule> | null = null;
  let heldController = $state.raw<ConversationController | null>(null);
  function loadConversationModule(): Promise<ConversationModule> {
    // A failed chunk load resolves to undefined once the app's recovery screen takes over; the next send loads again.
    conversationModuleLoad ??= import('$lib/chat-v2/conversation-controller.svelte').then((module) => {
      if (!module) throw new Error('The chat could not finish loading. Reload the page and try again.');
      conversationModule = module;
      return module;
    }).catch((caught: unknown) => {
      conversationModuleLoad = null;
      throw caught;
    });
    return conversationModuleLoad;
  }
  // A failed load is reported by the send that needs the controller, which loads it again.
  onMount(() => { void loadConversationModule().catch(() => undefined); });
  // Held while the route shows the conversation for a verified account. A lost account or document authority closes
  // the controller with its timeline; the page's explicit recovery clears `timelineIdentityRequired` and holds anew.
  $effect(() => {
    const module = conversationModule;
    const conversationId = routeConversationId;
    if (!module || !conversationId || timelineIdentityRequired) return;
    const lease = untrack(() => module.acquireConversation(conversationId));
    heldController = lease.controller;
    // The conversation's timeline applies this chat's live frames, catches up after a reconnect or invalidation and
    // holds its one wire subscription, shared with every window and panel showing the conversation. The page joins
    // each load it starts, so its history state (errors, readiness, queued sends) follows.
    const detachLive = untrack(() => lease.controller.conversationTimeline.attachLive(wsClient, {
      onSync: () => {
        if (pageAlive && conversationIdFromRoute() === conversationId) void recoverChatV2Canonical(conversationId);
      },
    }));
    // Messages queued earlier show over a timeline that has history (the snapshot or cached restore that brings
    // it shows them otherwise) and send once that history is current (below).
    untrack(() => {
      if (chatV2Store.snapshot.conversationId === conversationId && chatV2Store.snapshot.cursor) void lease.controller.send.show();
    });
    return () => {
      detachLive();
      lease.release();
    };
  });
  $effect(() => {
    const owner = heldController;
    const authority = canonicalTimelineAuthority;
    if (owner && !owner.closed && authority.conversationId === owner.conversationId && authority.status === 'ready') {
      untrack(() => { void owner.send.requestDrain(); });
    }
  });
  /** The controller of the conversation on screen; null while it loads or the route moves to another conversation. */
  function conversationController(conversationId: string | null | undefined): ConversationController | null {
    const owner = heldController;
    return owner && conversationId && owner.conversationId === conversationId && !owner.closed ? owner : null;
  }
  /** The controller of the conversation on screen once its chunk has loaded. */
  async function loadedConversationController(conversationId: string): Promise<ConversationController | null> {
    await loadConversationModule();
    // Let the hold effect bind the loaded module.
    await tick();
    return conversationController(conversationId);
  }
  /** Coming back to the page sends what is still queued right away instead of waiting for the retry backoff. */
  function drainShownConversation(): void {
    const conversationId = currentConversation?.conversation_id;
    if (pageAlive && chatV2OwnsActiveConversation(conversationId ?? null)) {
      void conversationController(conversationId)?.send.requestDrain();
    }
  }
  let managedInstructionOpen = $state(false);
  let managedInstruction = $state('');
  let managedActionBusy = $state<string | null>(null);
  let managedActionError = $state('');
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

  const CONTEXT_DONUT_RADIUS = 15.5;
  const CONTEXT_DONUT_CIRCUMFERENCE = 2 * Math.PI * CONTEXT_DONUT_RADIUS;
  let selectedAgentIds = $state<string[]>([]);
  // Project filter for the sidebar ('' = all projects) and the caller's projects.
  let selectedProjectId = $state('');
  let includeSharedChats = $state(true);
  let projects = $state<Project[]>([]);
  let projectChangeBusy = $state(false);
  let selectedConversationStatus = $state<ConversationStatusFilter>(parseConversationStatusFilter(page.url.searchParams.get('status')));
  let starringConversationId = $state<string | null>(null);
  let archivingConversation = $state(false);
  let deletingConversation = $state(false);
  let mobileListOpen = $state(false);
  let mobileListOverlayCleanup: (() => void) | null = null;
  let conversationFiltersOpen = $state(false);
  let conversationSearchOpen = $state(false);
  let conversationListEndVisible = $state(false);
  let lastAutomaticConversationPageKey = $state<string | null>(null);
  let agentFilterDropdownOpen = $state(false);
  let channelFilterDropdownOpen = $state(false);
  let selectedSidebarAttentionId = $state<string | null>(null);
  let selectedSidebarAttentionTitle = $state('');
  let selectedSidebarAttentionOrigin = $state<HTMLElement | null>(null);
  let headerInfoOpen = $derived(conversationInfoDrawer.open);
  let headerInfoMode = $derived(conversationInfoDrawer.mode);
  // The inspector is not on the chat's first paint. One restored open needs it for its first
  // frames, so it loads beside the chat bootstrap; otherwise it loads once the chat is idle.
  if (typeof window !== 'undefined' && restoredInspectorOpen(conversationInspectorFits(window.innerWidth))) {
    prefetchInspectorPanels();
  }
  onMount(() => {
    const prefetch = () => { prefetchInspectorPanels(); };
    // Safari has no requestIdleCallback; a short delay after first paint serves the same end.
    const idle = typeof requestIdleCallback === 'function';
    const handle = idle ? requestIdleCallback(prefetch, { timeout: 5000 }) : window.setTimeout(prefetch, 2000);
    return () => { if (idle) cancelIdleCallback(handle); else clearTimeout(handle); };
  });
  let headerInfoTrigger: HTMLElement | null = null;
  let headerInfoConversationId: string | null = null;
  // The inspector loads lazily; a Work request made before it mounted applies once it has,
  // only for the scope it was made in and while that Work tab is still open.
  let pageInspector = $state<{ openWork(category: WorkCategory, focus?: WorkInitialFocus | null, sessionId?: string): void } | undefined>();
  let pendingInspectorWork = $state<{
    scopeKey: string; category: WorkCategory; focus: WorkInitialFocus | null; sessionId?: string;
  } | null>(null);
  $effect(() => {
    const request = pendingInspectorWork;
    if (!request) return;
    const current = request.scopeKey === navigation.scope.key && conversationInfoDrawer.open && headerInfoMode === 'work';
    if (current && !pageInspector) return;
    untrack(() => {
      if (current) pageInspector?.openWork(request.category, request.focus, request.sessionId);
      pendingInspectorWork = null;
    });
  });
  let deepLinkConsumedFor: string | null = null;
  let chatShellElement = $state<HTMLElement | null>(null);
  let chatShellWidth = $state(0);
  let isTaskControlMode = $derived(page.url.searchParams.get('taskControl') === '1');
  function requestTaskAgentDockMinimize(): void {
    if (!isTaskControlMode || window.parent === window) return;
    window.parent.postMessage({ type: 'cognis:task-agent-dock:minimize' }, window.location.origin);
  }
  function taskControlFocusableElements(): HTMLElement[] {
    return Array.from(document.querySelectorAll<HTMLElement>(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), iframe, [tabindex]:not([tabindex="-1"])'
    )).filter((element) => element.getClientRects().length > 0 && element.getAttribute('aria-hidden') !== 'true');
  }

  function handleTaskControlFocusBoundary(event: KeyboardEvent): void {
    if (!isTaskControlMode || event.key !== 'Tab' || window.parent === window) return;
    const elements = taskControlFocusableElements();
    const active = document.activeElement;
    const atBoundary = event.shiftKey ? active === elements[0] : active === elements.at(-1);
    if (!atBoundary) return;
    event.preventDefault();
    window.parent.postMessage({
      type: 'cognis:task-agent-dock:focus-boundary',
      direction: event.shiftKey ? 'backward' : 'forward'
    }, window.location.origin);
  }
  $effect(() => {
    const requestedView = page.url.searchParams.get('view');
    const loadedConversationId = currentConversation?.conversation_id;
    if (requestedView !== 'work' || !loadedConversationId || deepLinkConsumedFor === loadedConversationId) return;
    deepLinkConsumedFor = loadedConversationId;
    conversationInfoDrawer.mode = 'work';
    conversationInfoDrawer.setOpen(true);
  });
  $effect(() => {
    conversationInfoDrawer.hydrate(conversationInspectorFits(window.innerWidth));
  });
  $effect(() => {
    if (!chatShellElement || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(([entry]) => {
      chatShellWidth = entry?.contentRect.width ?? 0;
    });
    observer.observe(chatShellElement);
    return () => observer.disconnect();
  });
   let queuedCount = $state(0);
  let queuedMessages = $state<QueuedMessage[]>([]);
  let chatV2Store = $state.raw(new ChatV2Store());
  let timelineController: TimelineController | null = null;
  let releaseTimeline: (() => void) | null = null;
  let stopTimelineOwnership: (() => void) | null = null;
  let timelineIdentityRequired = $state(false);
  let timelineIdentityError = $state('');
  let recoveringTimelineOwner = $state(false);
  let timelineOwnerRecovery: AbortController | null = null;
  let timelineLoadAbort = new AbortController();
  let initialTimelineLoad: AbortController | null = null;
  let pageAlive = true;
  onDestroy(() => {
    pageAlive = false;
    timelineLoadAbort.abort();
    initialTimelineLoad?.abort();
    timelineOwnerRecovery?.abort();
    stopTimelineOwnership?.();
    releaseTimeline?.();
  });

  function bindTimeline(conversationId: string): TimelineController {
    if (timelineIdentityRequired) throw new TimelineOwnershipError();
    if (timelineController?.scope.key === conversationTimelineScope(conversationId).key && timelineController.current) {
      chatV2Store = timelineController.store;
      return timelineController;
    }
    timelineLoadAbort.abort();
    timelineLoadAbort = new AbortController();
    releaseTimeline?.();
    stopTimelineOwnership?.();
    const acquired = acquireTimeline(conversationTimelineScope(conversationId));
    adoptTimeline(acquired);
    return acquired.controller;
  }

  function adoptTimeline(acquired: ReturnType<typeof acquireTimeline>): void {
    timelineSurface?.adoptTimeline();
    timelineController = acquired.controller;
    releaseTimeline = acquired.release;
    chatV2Store = timelineController.store;
    stopTimelineOwnership = timelineController.onInvalidated(caught => {
      if (!pageAlive || timelineController !== acquired.controller) return;
      requireTimelineIdentity(caught);
    });
  }

  function requireTimelineIdentity(caught: TimelineOwnershipError): void {
      if (timelineIdentityRequired) return;
      timelineIdentityRequired = true;
      timelineIdentityError = caught.message;
      ++conversationLoadRequestId;
      timelineLoadAbort.abort(caught);
      timelineSurface?.cancelBackfill();
      timelineOwnerRecovery?.abort(caught);
      unsubscribeWs?.();
      unsubscribeWs = null;
      conversationPreloader.dispose();
      clearControllerRecovery();
      for (const timer of chatV2CanonicalRecoveryTimers.values()) clearTimeout(timer);
      chatV2CanonicalRecoveryTimers.clear();
      chatV2CanonicalRecoveryCoalescer.clear();
      conversationViewCache.clear();
      clearConversationViewState();
      currentConversation = null;
      initializing = false;
      initialConversationResolved = true;
      conversationSubloadsLoading = false;
      cachedConversationRefreshing = false;
      resetConversationSwitch();
      releaseTimeline?.();
  }

  async function recoverTimelineOwner(): Promise<void> {
    const current = timelineController;
    if (recoveringTimelineOwner) return;
    const conversationId = conversationIdFromRoute();
    if (!conversationId) return;
    const generation = conversationLoadRequestId;
    const controller = new AbortController();
    timelineOwnerRecovery = controller;
    recoveringTimelineOwner = true;
    try {
      const acquired = await recoverTimeline(conversationTimelineScope(conversationId), chatV2Api, controller.signal, current?.owner ?? pageDataOwner);
      if (!pageAlive || controller.signal.aborted || generation !== conversationLoadRequestId
        || conversationId !== conversationIdFromRoute()) {
        acquired.release();
        return;
      }
      stopTimelineOwnership?.();
      releaseTimeline?.();
      timelineLoadAbort = new AbortController();
      adoptTimeline(acquired);
      timelineIdentityRequired = false;
      timelineIdentityError = '';
      activeConversationId = '';
      conversationPreloader = new ConversationPreloadScheduler(preloadConversationView);
      unsubscribeWs = wsClient.subscribe(handleSocketEvent);
      await openConversation(conversationId);
    } catch (caught) {
      if (!pageAlive || controller.signal.aborted || generation !== conversationLoadRequestId) return;
      timelineIdentityError = caught instanceof Error ? caught.message : new TimelineOwnershipError().message;
    } finally {
      if (timelineOwnerRecovery === controller) timelineOwnerRecovery = null;
      if (pageAlive) recoveringTimelineOwner = false;
    }
  }
  const navigation = new SessionNavigation({
    controller: () => shownController,
    rootConversationId: () => currentConversation?.conversation_id ?? routeConversationId,
    rootScope: () => conversationTimelineScope(currentConversation?.conversation_id ?? routeConversationId),
    activeSessionId: () => currentConversation?.active_session_id ?? '',
  });
  onDestroy(() => navigation.reset());
  let openedSession = $state<SurfaceSession | undefined>();
  // The opened session's live state, ahead of the next overview read; it ends with that session's view.
  let openedRuntime = $state<{ sessionId: string; active: boolean } | null>(null);
  let runtimeActiveSessionIds = $derived.by(() => {
    const node = navigation.selected?.node;
    const live = openedRuntime?.active && openedRuntime.sessionId === navigation.selected?.sessionId
      && node?.activity_state !== 'closed' && !isTerminalSessionStatus(node?.status);
    return live ? [openedRuntime!.sessionId] : [];
  });
  let browserVisible = $state(false);
  const socketState = wsClient.state;
  // An opened session's context is read for it; the conversation's own comes with its timeline.
  let openedDiagnostics = $state<FocusedSessionDiagnosticsState>({
    sessionId: null,
    contextUsage: null,
    freshness: 'unavailable',
  });
  const openedDiagnosticsController = new FocusedSessionDiagnosticsController(
    wsClient,
    (scope, options) => chatV2Api.snapshot(scope, options),
    (state) => {
      openedDiagnostics = state;
    },
    async () => {
      // Feed the caught-up node back: diagnostics compare runtime data with the selected node.
      const applied = await navigation.refreshSelected().catch(() => false);
      if (applied) invalidateWorkScope(navigation.scope.key);
      return applied;
    },
  );
  onDestroy(() => openedDiagnosticsController.dispose());
  $effect(() => {
    const selected = navigation.selected;
    const visible = browserVisible
      && conversationInfoDrawer.open
      && (headerInfoMode === 'overview' || headerInfoMode === 'context');
    openedDiagnosticsController.select(
      selected ? navigation.scope : null,
      selected?.node ?? null,
      visible,
    );
  });

  let activeConversationId = '';
  let routeConversationId = $derived(page.params.conversationId ?? '');
  let conversationViewServerTimeMs = 0;
  let lastConversationViewRefreshAt = 0;
  let lastSidebarSyncAt = 0;
  let lastSidebarSyncTimestamp: string | null = null;
  const sidebarRevisionAdmission = new SidebarRevisionAdmission();
  // Realtime sidebar upserts patch rows immediately; this REST reconciliation
  // is the safety net. A running turn bumps the sidebar revision about once a
  // second and every revision change makes the server return a full
  // projection (~50 KB), so space reconciliations out instead of fetching one
  // per frame: that churn was saturating mobile links and delaying switches.
  const SIDEBAR_RECONCILIATION_MIN_INTERVAL_MS = 4_000;
  const sidebarCooldown = new RefreshCooldown();
  const sidebarReconciliation = new SidebarRefreshController(
    async (attempt) => {
      if (attempt.scope !== sidebarProjectionCacheKey()) {
        scheduleSidebarReconciliation('changed-sidebar-scope');
        return;
      }
      sidebarRevisionAdmission.selectScope(attempt.scope);
      if (attempt.full) await performSidebarLoad({ signal: attempt.signal });
      else await performSidebarResync('sidebar-invalidation', {
        force: true, recoveryAttempt: true, signal: attempt.signal,
      });
    }, sidebarCooldown, SIDEBAR_RECONCILIATION_MIN_INTERVAL_MS,
  );
  const waitingReconciliation = new SidebarRefreshController(
    performWaitingRefresh, sidebarCooldown, SIDEBAR_RECONCILIATION_MIN_INTERVAL_MS,
  );
  const sidebarRefreshLifecycle = new SidebarRefreshLifecycle(
    [sidebarReconciliation, waitingReconciliation], sidebarProjectionCacheKey,
  );
  onMount(() => sidebarRefreshLifecycle.start());
  $effect(() => {
    const scope = sidebarProjectionCacheKey();
    untrack(() => sidebarRefreshLifecycle.sync(scope));
  });
  const waitingActivity = new WaitingActivity();
  let waitingSnapshotScope = $state<string | null>(null);
  let sidebarSnapshotScope: string | null = null;
  const waitingSnapshotCache = new Map<string, Conversation[]>();
  let sidebarProjectionRefreshEpoch = 0;
  let pendingNotificationEpoch = 0;
  const pendingNotificationEpochByConversation = new Map<string, number>();
  const missingConversationRecoveryAt = new Map<string, number>();
  let lastRuntimeSnapshotAt = 0;
  let lastStaleRuntimeRefreshAttemptAt = 0;
  let staleRuntimeRefreshAttempts = 0;
  let viewRefreshInFlight: Promise<void> | null = null;
  const STALE_RUNTIME_REFRESH_MS = 30000;
  const CONVERSATION_SUBLOAD_TIMEOUT_MS = 35_000;
  const CONVERSATION_VIEW_CACHE_LIMIT = 20;
  const SIDEBAR_PROJECTION_CACHE_LIMIT = 8;
  const sidebarProjectionCache = new Map<string, SidebarProjection>();
  let selectedManagedChildConversationId = $derived.by(() => {
    const node = navigation.selected?.node;
    const view = node ? childViewForWorkstream(node, currentConversation?.conversation_id ?? routeConversationId) : null;
    return view?.kind === 'managed' ? view.conversationId : null;
  });
  // The conversation's requests waiting for the user, the one model every window and panel shows. An opened managed
  // conversation narrows them to its own.
  const pendingModel = $derived(conversationController(currentConversation?.conversation_id)?.pending ?? null);
  // Opened from the dashboard's context, a child conversation (an agent's managed conversation) goes back to its parent:
  // it is part of the parent's open item.
  const returnParentId = $derived.by(() => {
    const origin = $documentReturn && !isTaskControlMode ? conversationOrigin(currentConversation) : null;
    return origin?.kind === 'managed' ? origin.parentConversationId : null;
  });
  function leaveForParent(): void {
    if (currentConversation && returnParentId) leaveChildConversation(currentConversation.conversation_id, returnParentId);
  }
  function pendingBelongs(item: Notification): boolean {
    const origin = item.payload.managed_origin_conversation_id;
    return managedInteractionVisibleInScope(typeof origin === 'string' ? origin : null, selectedManagedChildConversationId);
  }
  const hasVisiblePending = $derived((pendingModel?.items ?? []).some(pendingBelongs));
  let criticalEventStoreError = $state('');
  let controllerRecoveryPending = $state(false);
  let controllerRecoveryTimer: number | null = null;
  let controllerRecoveryAttempts = $state(0);
  let controllerRecoveryConversationId: string | null = null;
  // Notice precedence (see $lib/connectivity): while the connection is
  // degraded the global ConnectionBanner is the only connectivity notice, so
  // this page's history/session/escalation/refresh banners stay hidden. When
  // the connection is restored, failed loads are retried first and their
  // banners stay hidden until that retry settles; only errors that persist
  // with a healthy connection are shown. Critical event-store failures are
  // always shown.
  let connectivityRetryPending = $state(false);
  const connectivityOwnsNotices = $derived($connectivity.degraded || connectivityRetryPending);

  async function retryLoadsAfterConnectivityRestored(): Promise<void> {
    if (!currentConversation) {
      const routeConversationId = conversationIdFromRoute();
      if (routeConversationId && (initialLoadTimedOut || error)) void openConversation(routeConversationId);
      return;
    }
    if (!historyError && !sessionsError) return;
    connectivityRetryPending = true;
    try {
      await retryConversationSubloads();
    } finally {
      connectivityRetryPending = false;
    }
  }

  $effect(() => onConnectivityRestored(() => { void retryLoadsAfterConnectivityRestored(); }));
  let pushPromptDismissed = $state(hasDismissedWebPushPrompt());
  let pushSubscriptionKnownEnabled = $state(hasEnabledWebPush());
  let pushPromptBusy = $state(false);
  let pushPromptError = $state('');
  let pushDeliveryError = $state('');
  let awaitingAssistantStart = $state(false);
  let turnInProgress = $state(false);
  let cancelTurnPending = $derived(
    conversationController(currentConversation?.conversation_id)?.send.stopping === true
  );
  let retryWaitingTurn = $derived(
    chatV2Store.snapshot.runtime?.active_turn?.status === 'waiting'
      && Boolean(chatV2Store.snapshot.runtime?.active_turn?.retry_at)
      ? chatV2Store.snapshot.runtime.active_turn
      : null
  );
  // Track the turn_id of the most recently settled/cancelled turn.
  let lastSettledTurnId = $state<string | null>(null);
  // Track the turn_id of the currently running turn (set on turn_started).
  let currentActiveTurnId = $state<string | null>(null);
  let activeTurnChatMode = $state<ChatModeTone>('default');
  let lastRecoverableMessage = $state('');
  let lastRecoverableTurnId = $state<string | null>(null);
  let suppressedRecoverableTurnId = $state<string | null>(null);
  let newChatCreating = $state(false);
  let editingTitle = $state(false);
  let editTitleValue = $state('');
  let titleSuggestionLoading = $state(false);
  let ignoreNextTitleBlur = $state(false);
  let titleIconPickerOpen = false;
  let sessionIdCopied = $state(false);
  let showAgentProfile = $state<'header' | 'sidebar' | null>(null);
  // The profile switcher shows the active session's runtime, which the conversation controller reads once per
  // session revision (rotation, pin change, settled turn), shared with every other view of the conversation.
  const shownController = $derived(conversationController(currentConversation?.conversation_id));
  const profileRuntime = $derived(shownController?.runtime ?? null);
  // Root sessions (status, rotation lineage) come from the controller, re-read on rotation and when a session ends.
  const sessions = $derived(shownController?.rootSessions ?? []);
  $effect(() => shownController?.watchLineage());
  $effect(() => {
    const conversationId = shownController?.conversationId;
    const list = sessions;
    untrack(() => syncActiveSessionAttention(conversationId, list));
  });
  $effect(() => {
    const conversation = currentConversation;
    const agent = conversation && !navigation.selected ? conversationAgent(conversation) : null;
    if (!shownController || !agent || agentQuickProfileSelection(agent).options.length === 0) return;
    return shownController.watchRuntime();
  });

  // The conversation's timeline view: rows, render window, reading position, older history and find in chat.
  let timelineSurface = $state<SurfaceTimeline | null>(null);
  // Owned here: a conversation opens before its view mounts when the route switches from an app-contact chat.
  const timelineViewportStates = new TimelineViewportStateStore(20);
  onDestroy(() => timelineViewportStates.invalidate());
  let timelineEl = $state<HTMLDivElement | null>(null);
  const observedConversationReads = new ObservedConversationReadTracker({
    markRead: (conversationId) => api.conversations.markRead(conversationId),
    optimisticRead: (conversationId, readThrough) => {
      markConversationObservedByServiceWorker(conversationId, readThrough);
      markConversationReadLocally(conversationId, readThrough);
    },
    isObserved: (conversationId) => (
      typeof document !== 'undefined'
      && hostAllowsObservation()
      && !document.hidden
      && conversationIdFromRoute() === conversationId
    ),
    reconcile: () => scheduleSidebarReconciliation('observed-read-failed'),
  });
  // The chat whose messages are on screen; its replies are read as they arrive.
  let readConversationId = $state<string | null>(null);
  const shownUnreadVersion = $derived(
    currentConversation && currentConversation.conversation_id === readConversationId && currentConversation.has_unread
      ? conversationVersion(currentConversation).version
      : null,
  );
  // A reply, coming back to the page and a new connection each read what is still unread or owed.
  $effect(() => {
    const conversationId = readConversationId;
    const unread = shownUnreadVersion;
    void [browserVisible, $nativeVisibility, $socketState];
    if (!conversationId) return;
    untrack(() => {
      if (currentConversation?.conversation_id !== conversationId) return;
      if (unread || observedConversationReads.owesRead(conversationId)) {
        void observedConversationReads.observe(conversationVersion(currentConversation));
      }
    });
  });
  let timelineInitialPositionSettled = $state(false);
  let footerChromeEl = $state<HTMLDivElement | null>(null);
  let selectedChannels = $state<string[]>(['web']);
  const CHAT_SIDEBAR_DEFAULT_WIDTH = 272;
  const CHAT_SIDEBAR_LEGACY_DEFAULT_WIDTH = 304;
  const CHAT_SIDEBAR_MIN_WIDTH = 240;
  const CHAT_SIDEBAR_MAX_WIDTH = 480;
  // The app is client-rendered only, so the saved desktop state is known when the first frame is built.
  const savedChatSidebar = savedChatSidebarState();
  let chatSidebarCollapsed = $state(savedChatSidebar.collapsed);
  let chatSidebarWidth = $state(savedChatSidebar.width);
  // The conversation list is the page itself on /chat and for a chat that did not open. While the chat named
  // by the address loads, a phone keeps the chat's page and the list stays a closed drawer.
  let conversationListIsPage = $derived(
    !currentConversation && (!routeConversationId || Boolean(error) || initialLoadTimedOut),
  );
  let compactSidebarForInspector = $derived(false);
  let canPinInspector = $derived(
    conversationInspectorFits(
      chatShellWidth - (
        chatSidebarCollapsed || isWindowMode
          ? 0
          : chatSidebarWidth
      ),
    )
  );
  let effectiveInspectorWidth = $derived(Math.min(
    conversationInfoDrawer.preferredWidth,
    Math.max(
      INSPECTOR_MIN_WIDTH,
      chatShellWidth
        - (chatSidebarCollapsed || isWindowMode ? 0 : chatSidebarWidth)
        - CHAT_PINNED_INSPECTOR_MIN_CHAT_WIDTH
        - CHAT_PINNED_INSPECTOR_GAP,
    ),
  ));
  let inspectorPresentation = $derived(conversationInfoDrawer.presentation(canPinInspector));
  let inspectorPinned = $derived(inspectorPresentation === 'pinned');
  function setInspectorFocus(focus: boolean) { conversationInfoDrawer.focus = focus; }
  function requestWorkSourceFocus() {
    if (headerInfoOpen && inspectorPresentation === 'pinned') setInspectorFocus(true);
  }
  const chatV2CanonicalRecoveryTimers = new Map<string, ReturnType<typeof setTimeout>>();
  const chatV2CanonicalRecoveryCoalescer = new ChatV2CanonicalRecoveryCoalescer();
  // Set when a recovery is requested while one is already in flight. The
  // in-flight recovery re-runs once on completion instead of being silently
  // dropped. Without this, a debounced mid-turn sync (whose server-side event
  // read predates the assistant-message flush) swallows the immediate settle
  // recovery, and the just-streamed final message stays missing until reload.
  const CHAT_V2_CANONICAL_RECOVERY_DEBOUNCE_MS = 1_000;

  function applyChatV2Snapshot(
    snapshot: ChatSnapshot,
    options: {
      resetLineage?: boolean;
      routeGeneration?: number;
    } = {}
  ): boolean {
    // Timeline state was admitted once by TimelineController. Only route
    // metadata, inspector state and viewport ownership are updated here.
    canonicalTimelineAuthority = acceptCanonicalTimelineBase(
      canonicalTimelineAuthority,
      snapshot.conversation.conversation_id,
      options.routeGeneration ?? conversationLoadRequestId,
    );
    conversationViewServerTimeMs = Date.parse(snapshot.server_time) || Date.now();
    lastConversationViewRefreshAt = Date.now();
    lastRuntimeSnapshotAt = Date.now();
    applyContextUsageSnapshot(chatV2Store.snapshot.runtime?.context_usage);
    applyLastGenerationSnapshot(chatV2Store.snapshot.runtime?.last_generation);
    applyChatV2StateToTimeline();
    return true;
  }

  function chatV2OwnsActiveConversation(conversationId: string | null = conversationIdFromRoute()): boolean {
    return Boolean(
      conversationId
      && chatV2Store.snapshot.cursor
      && chatV2Store.snapshot.conversationId === conversationId
    );
  }

  function chatV2RecoveryMatchesRoute(conversationId: string): boolean {
    return shouldApplyChatV2Recovery(conversationId, conversationIdFromRoute());
  }

  function canonicalTimelineBootstrapPending(conversationId: string): boolean {
    return (
      canonicalTimelineAuthority.conversationId === conversationId
      && canonicalTimelineAuthority.routeGeneration === conversationLoadRequestId
      && canonicalTimelineAuthority.status === 'loading'
      && !canonicalTimelineAuthority.baseAccepted
    );
  }

  // A->B->A recovery race: this conversationId-vs-route check alone does not
  // distinguish a genuinely fresh recovery for A from a late response to an
  // A recovery request that was still in flight when the user switched away
  // to B and back to A -- both see the same conversationId once back on A.
  // This is intentionally left as conversationId-only: the actual staleness
  // protection is the cursor_before check in
  // chat-v2/sync-engine.ts:applySyncLike (state.cursor is reset to the cached
  // entry's cursor by chatV2Store.restoreState() on cached restore). A late
  // response either matches that basis cursor -- meaning nothing else
  // advanced state in the meantime, so applying it is correct regardless of
  // the intervening B visit -- or it is rejected as 'cursor_mismatch' and
  // routed to a resetLineage snapshot. The
  // ChatV2CanonicalRecoveryCoalescer additionally coalesces concurrent
  // recoverChatV2Canonical() calls per conversationId, so a reissue after
  // cached restore never races a duplicate request against the in-flight
  // one. See sync-engine.test.ts: "rejects a late canonical-recovery sync
  // response for A that resolves after A->B->A switching advanced state past
  // its basis cursor" for the proof this relies on.

  async function recoverChatV2Canonical(
    conversationId: string,
    requestId?: number
  ): Promise<void> {
    const routeGeneration = requestId ?? conversationLoadRequestId;
    const conversation = currentConversation?.conversation_id === conversationId
      ? currentConversation : sidebarConversation(conversationId);
    if (appContactBindingId(conversation)) return;
    const ownerLease = documentCoordination().capture();
    if (
      !chatV2RecoveryMatchesRoute(conversationId)
      || isStaleConversationLoad(routeGeneration)
    ) return;
    await chatV2CanonicalRecoveryCoalescer.run(
      conversationId,
      () => performChatV2CanonicalRecovery(conversationId, routeGeneration),
    );
    if (!isStaleConversationLoad(routeGeneration) && !historyError) {
      settleCanonicalTimeline(conversationId, routeGeneration);
      if (
        !isStaleConversationLoad(routeGeneration)
        && chatV2RecoveryMatchesRoute(conversationId)
        && chatV2OwnsActiveConversation(conversationId)
        && canonicalTimelineAuthority.conversationId === conversationId
        && canonicalTimelineAuthority.routeGeneration === routeGeneration
        && canonicalTimelineAuthority.status === 'ready'
      ) {
        try { ownerLease.assertCurrent(); } catch { return; }
        // Canonical completion does not wait for admission: the conversation sends what is queued.
        void conversationController(conversationId)?.send.requestDrain();
      }
    }
  }

  /**
   * The loaded base makes the timeline ready; the shared timeline view pages older history in to fill the screen
   * and as the reader scrolls up.
   */
  function settleCanonicalTimeline(conversationId: string, routeGeneration: number): void {
    if (
      isStaleConversationLoad(routeGeneration)
      || activeConversationId !== conversationId
    ) return;
    if (!canonicalTimelineBaseIsAccepted(
      canonicalTimelineAuthority,
      conversationId,
      routeGeneration,
    )) {
      scheduleChatV2CanonicalRecovery(conversationId, { immediate: true });
      return;
    }
    setCanonicalTimelineAuthority(conversationId, routeGeneration, 'ready');
  }

  async function performChatV2CanonicalRecovery(
    conversationId: string,
    routeGeneration: number,
  ): Promise<void> {
    const matchesLoad = () => (
      chatV2RecoveryMatchesRoute(conversationId)
      && !isStaleConversationLoad(routeGeneration)
    );
    if (!matchesLoad()) return;
    try {
      const snapshot = await bindTimeline(conversationId).load({ signal: timelineLoadAbort.signal });
      if (!matchesLoad()) return;
      if (snapshot) applyChatV2Snapshot(snapshot, { resetLineage: true, routeGeneration });
      applyContextUsageSnapshot(chatV2Store.snapshot.runtime?.context_usage);
      applyLastGenerationSnapshot(chatV2Store.snapshot.runtime?.last_generation);
      applyChatV2StateToTimeline();
      canonicalTimelineAuthority = acceptCanonicalTimelineBase(
        canonicalTimelineAuthority,
        conversationId,
        routeGeneration,
      );
      canonicalTimelineApplyRevision += 1;
      historyError = '';
      criticalEventStoreError = '';
      // A successful incremental sync is proof the conversation's runtime
      // view is now current, exactly like a full snapshot. Without bumping
      // these markers here, a cached-restore reconciliation that lands via
      // this branch (rather than a fallback snapshot) leaves them at their
      // pre-switch values; if that stale timestamp is already older than
      // STALE_RUNTIME_REFRESH_MS, the periodic stale-runtime guard fires a
      // redundant full refreshConversationView() moments later, undoing the
      // point of reconciling incrementally.
      lastConversationViewRefreshAt = Date.now();
      lastRuntimeSnapshotAt = Date.now();
      } catch (error) {
        if (!matchesLoad()) return;
        const apiError = asApiError(error);
        if (apiError.status === 503 || apiError.code === 'event_store_unavailable') {
          historyError = apiError.message;
          setCanonicalTimelineAuthority(conversationId, routeGeneration, 'error');
          markControllerUnavailable(error);
          return;
        }
        historyError = apiError.message;
        setCanonicalTimelineAuthority(conversationId, routeGeneration, 'error');
      }
  }

  async function recoverChatV2Snapshot(
    conversationId: string,
    options: { resetLineage?: boolean; replaceUnconditionally?: boolean } = {},
    requestId?: number,
  ): Promise<boolean> {
    const routeGeneration = requestId ?? conversationLoadRequestId;
    const matchesLoad = () => (
      chatV2RecoveryMatchesRoute(conversationId)
      && !isStaleConversationLoad(routeGeneration)
    );
    if (!matchesLoad()) return false;
    try {
        const snapshot = await bindTimeline(conversationId).load({
          signal: timelineLoadAbort.signal,
          forceSnapshot: true,
        });
        if (!matchesLoad()) return false;
        if (!snapshot) {
          applyChatV2StateToTimeline();
          return true;
        }
        if (applyChatV2Snapshot(snapshot, {
          ...options,
          routeGeneration,
        })) {
          historyError = '';
          criticalEventStoreError = '';
          canonicalTimelineApplyRevision += 1;
          return true;
        }
      scheduleChatV2CanonicalRecovery(conversationId);
      return false;
    } catch (error) {
      if (!matchesLoad()) return false;
      const failureMessage = asApiError(error).message;
      if (conversationIdFromRoute() !== conversationId) {
        reportError(error);
        return false;
      }
      historyError = failureMessage;
      setCanonicalTimelineAuthority(conversationId, routeGeneration, 'error');
      if (markControllerUnavailable(error)) {
        return false;
      }
      if (chatV2Store.snapshot.conversationId === conversationId) {
        if (chatV2Store.visibleItems.length === 0) {
          applyChatV2StateToTimeline();
          queuedMessages = [];
          queuedCount = 0;
          awaitingAssistantStart = false;
          turnInProgress = false;
          currentActiveTurnId = null;
        }
      }
      reportError(error);
      // Connectivity failures belong to the global banner; the load is
      // retried when the connection is restored.
      if (!isConnectivityError(error)) addToast(failureMessage, 'error');
      return false;
    }
  }

  function cancelActiveTurnWithChatV2(): Promise<boolean> {
    const owner = conversationController(currentConversation?.conversation_id);
    if (!owner || !turnInProgress) return Promise.resolve(true);
    if (owner.send.stopping) return Promise.resolve(false);
    const cancelConversationId = owner.conversationId;
    return owner.send.stop().then(async (response) => {
      if (!response) return false;
      if (chatV2OwnsActiveConversation(cancelConversationId)) applyChatV2StateToTimeline();
      await recoverChatV2Snapshot(cancelConversationId);
      return true;
    }).catch((caughtError) => {
      addToast(asApiError(caughtError).message, 'error');
      return false;
    });
  }

  function scheduleChatV2CanonicalRecovery(
    conversationId: string,
    { immediate = false }: { immediate?: boolean } = {},
  ): void {
    if (
      !chatV2OwnsActiveConversation(conversationId)
      && !canonicalTimelineBootstrapPending(conversationId)
    ) return;
    // Terminal turn boundaries (message_complete, turn_settled, workflow
    // terminal states) settle the runtime overlay: the server clears volatile
    // items, so the client must pull canonical state right away rather than
    // after the debounce, otherwise the just-streamed content briefly
    // disappears until the debounced sync lands. Running an immediate recovery
    // reuses the single, cursor-correct REST /sync path (no parallel
    // server-side ops/cursor logic to keep in sync).
    if (immediate) {
      const pending = chatV2CanonicalRecoveryTimers.get(conversationId);
      if (pending) {
        clearTimeout(pending);
        chatV2CanonicalRecoveryTimers.delete(conversationId);
      }
      void recoverChatV2Canonical(conversationId);
      return;
    }
    if (chatV2CanonicalRecoveryTimers.has(conversationId)) return;
    const timer = setTimeout(() => {
      chatV2CanonicalRecoveryTimers.delete(conversationId);
      if (chatV2OwnsActiveConversation(conversationId)) {
        void recoverChatV2Canonical(conversationId);
      }
    }, CHAT_V2_CANONICAL_RECOVERY_DEBOUNCE_MS);
    chatV2CanonicalRecoveryTimers.set(conversationId, timer);
  }

  /** The composer's newest message until its first failure is reported; later automatic retries stay quiet. */
  let latestComposerSubmissionId: string | null = null;
  let lastSubmittedMessage = '';
  // The shared composer handed a submission to the conversation: show the turn starting here at once.
  function followComposerSubmission(submitted: ComposerSubmitted): void {
    if (submitted.kind !== 'message') return;
    const conversationId = currentConversation?.conversation_id;
    if (!conversationId) return;
    latestComposerSubmissionId = submitted.settled ? null : submitted.clientMessageId;
    applyChatV2StateToTimeline();
    lastSubmittedMessage = submitted.content;
    lastRecoverableMessage = '';
    lastRecoverableTurnId = null;
    suppressedRecoverableTurnId = null;
    error = '';
    haptic.success();
    // Behind a running turn the message queues; a settled one already has its turn.
    if (turnInProgress || submitted.settled) return;
    awaitingAssistantStart = true;
    turnInProgress = true;
    const visualTurnMode = normalizeChatModeTone(submitted.chatMode ?? persistentChatMode);
    activeTurnChatMode = visualTurnMode;
    patchConversationInList(conversationId, optimisticConversationTurnPatch(visualTurnMode), { touchLastMessageAt: true });
  }

  // A message admitted by the conversation's drain brings the timeline up to date, as a sent one did.
  $effect(() => {
    const owner = heldController;
    if (!owner) return;
    return owner.send.onAdmitted(async (entry) => {
      if (entry.client_message_id === latestComposerSubmissionId) latestComposerSubmissionId = null;
      if (!chatV2OwnsActiveConversation(owner.conversationId)) return;
      applyChatV2StateToTimeline();
      // The message is already admitted: a recovery failure here is never a send failure.
      await recoverChatV2Canonical(owner.conversationId).catch((recoveryError: unknown) => {
        reportError(recoveryError);
      });
    });
  });

  // The drain marks a failed message in the timeline; the composer reports its own message's first failure.
  $effect(() => {
    const owner = heldController;
    if (!owner) return;
    return owner.send.onFailed((entry, retryable, caught) => {
      if (!chatV2OwnsActiveConversation(owner.conversationId)) return;
      applyChatV2StateToTimeline();
      // A transient failure stops the drain, so the composer's newest message waits behind it too.
      const submitted = latestComposerSubmissionId;
      if (!submitted || (entry.client_message_id !== submitted && !retryable)) return;
      latestComposerSubmissionId = null;
      awaitingAssistantStart = false;
      turnInProgress = chatV2Store.snapshot.runtime?.has_active_turn === true;
      currentActiveTurnId = chatV2Store.snapshot.runtime?.active_turn?.turn_id ?? null;
      applyChatV2StateToTimeline();
      if (retryable) {
        addToast('Message saved. It will be sent automatically when the connection recovers.', 'info', 4000);
      } else {
        addToast(asApiError(caught).message, 'error');
      }
    });
  });

  // Synchronize page-level state (queue, turn flags) from the Chat v2 store.
  // The rendered timeline reads `chatV2Store.visibleItems` reactively, so no
  // imperative timeline mutation is needed here. Scroll position is owned by
  // the Chat v2 viewport (anchor/follow), not by replacement side effects.
  function applyChatV2StateToTimeline(): void {
    const projection = deriveChatV2ViewProjection(chatV2Store.snapshot);
    queuedMessages = visibleQueuedMessages(
      chatV2Store.visibleQueue.messages as QueuedMessage[]
    ).filter((message) => !(retryWaitingTurn && message.status === 'recoverable'));
    queuedCount = queuedMessages.length;
    turnInProgress = projection.turnInProgress;
    awaitingAssistantStart = projection.awaitingAssistantStart;
    currentActiveTurnId = projection.currentActiveTurnId;
    const conversationId = chatV2Store.snapshot.conversationId;
    const runtimePatch = currentConversation?.is_readonly_for_caller
      ? null : chatV2RuntimeConversationPatch(chatV2Store.snapshot);
    const runtimeGeneratedAt = chatV2Store.snapshot.runtime?.generated_at ?? null;
    const activeTurnId = chatV2Store.snapshot.runtime?.has_active_turn
      ? chatV2Store.snapshot.runtime.active_turn?.turn_id ?? null
      : null;
    if (conversationId && runtimeGeneratedAt) {
      const currentState = conversationRuntimeLifecycle.get(conversationId);
      if (
        !currentState
        || Date.parse(runtimeGeneratedAt) >= Date.parse(currentState.updatedAt ?? '')
      ) {
        conversationRuntimeLifecycle.set(conversationId, {
          updatedAt: runtimeGeneratedAt,
          activeTurnId,
        });
      }
    }
    if (
      runtimePatch
      && conversationId
      && currentConversation?.conversation_id === conversationId
      && (
        currentConversation.has_active_turn !== runtimePatch.has_active_turn
        || currentConversation.active_turn_chat_mode !== runtimePatch.active_turn_chat_mode
        || currentConversation.active_turn_chat_mode_source !== runtimePatch.active_turn_chat_mode_source
      )
    ) {
      patchConversationInList(conversationId, runtimePatch);
    }
    activeTurnChatMode = runtimePatch?.has_active_turn
      ? normalizeChatModeTone(runtimePatch.active_turn_chat_mode)
      : 'default';
  }

  const projectedConversationId = $derived(currentConversation?.conversation_id ?? null);
  let observedRuntime: { conversationId: string; runtime: RuntimeOverlaySnapshot | null } | null = null;
  $effect(() => {
    const state = chatV2Store.snapshot;
    if (!state.cursor || state.conversationId !== projectedConversationId) return;
    // The conversation's timeline applies live frames and loads; this route only follows its state: flags,
    // pagination and diagnostics, and a read mark when a turn it watched finishes.
    untrack(() => {
      const previous = observedRuntime?.conversationId === state.conversationId ? observedRuntime.runtime : undefined;
      observedRuntime = { conversationId: state.conversationId!, runtime: state.runtime };
      applyChatV2StateToTimeline();
      if (previous === undefined || state.runtime === previous) return;
      // A runtime that moved proves the stream works: the stale-runtime guard waits again.
      lastRuntimeSnapshotAt = Date.now();
      staleRuntimeRefreshAttempts = 0;
      applyContextUsageSnapshot(state.runtime?.context_usage);
      applyLastGenerationSnapshot(state.runtime?.last_generation);
      if (previous?.has_active_turn === true && state.runtime?.has_active_turn !== true && state.cursor) {
        void observedConversationReads.observe({
          conversationId: state.conversationId!,
          version: state.cursor,
          readThrough: state.runtime?.generated_at ?? new Date().toISOString(),
        });
      }
    });
  });

  let localCommandResultOrdinal = 0;

  function appendChatV2LocalSystemMessage(text: string, idHint: string, noticeId?: string | null): void {
    const content = text.trim();
    const targetConversationId = currentConversation?.conversation_id ?? conversationIdFromRoute();
    if (!content || !chatV2OwnsActiveConversation(targetConversationId)) return;
    localCommandResultOrdinal += 1;
    const idSafeHint = idHint.replace(/[^a-zA-Z0-9_.:-]/g, '_').slice(0, 80) || 'result';
    chatV2Store.addLocalSystemMessage({
      id: noticeId ? `system:${noticeId}` : `local-command:${idSafeHint}:${Date.now()}:${localCommandResultOrdinal}`,
      content,
      noticeId
    });
    applyChatV2StateToTimeline();
    saveCurrentConversationView();
    timelineSurface?.scrollToBottom(true);
  }

  function commandQueuedMessage(event: Extract<CognisWebSocketEvent, { type: 'queued' }>): string {
    const lines = [event.reason?.trim() || 'Working on that in the background.'];
    if (event.task_id) lines.push(`Task: ${event.task_id}`);
    return lines.join('\n');
  }

  async function applyCommandResponse(
    response: import('$lib/chat-v2/types').CommandV2Response
  ): Promise<void> {
    const data = response.data;
    if (response.result_type === 'error') {
      addToast(response.text || 'Command failed', 'error', 4000);
      return;
    }
    if (response.result_type === 'conversation_created') {
      const createdConversationId = typeof data.conversation_id === 'string' ? data.conversation_id : '';
      if (createdConversationId) {
        await goto(`/chat/${createdConversationId}`);
        return;
      }
    }
    if (response.result_type === 'side_thread_started') {
      await sideThreads.startBtw(data.thread as import('$lib/side-threads/types').SideThread);
      return;
    }
    if (response.result_type === 'recap' || response.result_type === 'handoff') {
      scheduleChatV2CanonicalRecovery(response.conversation_id, { immediate: true });
      return;
    }
    if (
      response.result_type === 'session_compacted'
      || response.result_type === 'session_reset'
      || response.result_type === 'history_rebased'
    ) {
      const sessionId = typeof data.session_id === 'string' ? data.session_id : '';
      if (sessionId) syncConversationActiveSession(sessionId);
      awaitingAssistantStart = false;
      turnInProgress = false;
      clearConversationTurnState(response.conversation_id);
      scheduleChatV2CanonicalRecovery(response.conversation_id, { immediate: true });
    }
    if (currentConversation && typeof data.resolved_agent_profile_id === 'string') {
      patchConversationInList(currentConversation.conversation_id, {
        agent_profile_id: data.resolved_agent_profile_id
      });
    }
    const runtimeSelection = data.runtime_selection;
    const activeSessionId = currentConversation?.active_session_id;
    if (
      activeSessionId
      && runtimeSelection
      && typeof runtimeSelection === 'object'
      && typeof (runtimeSelection as { revision?: unknown }).revision === 'number'
    ) {
      const incoming = runtimeSelection as import('$lib/types/api').RuntimeSelection;
      const currentSelection = (
        latestRuntimeSelection?.sessionId === activeSessionId
          ? latestRuntimeSelection.selection
          : null
      );
      latestRuntimeSelection = {
        sessionId: activeSessionId,
        selection: newestRuntimeSelection(currentSelection, incoming)
      };
      if (sessionInfo && currentConversation) {
        sessionInfo = mergeRuntimeSelection(sessionInfo, latestRuntimeSelection.selection);
        setSessionInfo(currentConversation.conversation_id, activeSessionId, sessionInfo);
      }
    }
    if (currentConversation && typeof data.executor_id === 'string') {
      patchConversationInList(currentConversation.conversation_id, {
        active_executor_id: data.executor_id,
        active_executor_source: 'user'
      });
    }
    if (
      currentConversation
      && response.conversation_id === currentConversation.conversation_id
      && Object.hasOwn(data, 'maximum_outcome_override')
      && (data.maximum_outcome_override === 'approve' || data.maximum_outcome_override === null)
    ) {
      const platformData = { ...(currentConversation.context?.platform_data ?? {}) };
      if (data.maximum_outcome_override === 'approve') {
        platformData.maximum_outcome_override = 'approve';
      } else {
        delete platformData.maximum_outcome_override;
      }
      const context = { ...currentConversation.context, platform_data: platformData };
      currentConversation = { ...currentConversation, context };
      patchConversationInList(currentConversation.conversation_id, { context });
      if (sessionInfo && currentConversation.active_session_id === sessionInfo.intaris_session_id) {
        sessionInfo = {
          ...sessionInfo,
          maximum_outcome: data.maximum_outcome_override === 'approve'
            ? 'approve'
            : conversationAgent(currentConversation)?.capabilities?.maximum_outcome ?? null
        };
        setSessionInfo(currentConversation.conversation_id, currentConversation.active_session_id, sessionInfo);
      }
    }
    if (data.command === '/profile' && typeof data.resolved_agent_profile_id === 'string') {
      // The durable projection owns coalescing and turn boundaries; do not
      // append a second speculative card while its canonical update arrives.
      scheduleChatV2CanonicalRecovery(response.conversation_id, { immediate: true });
      return;
    }
    appendChatV2LocalSystemMessage(
      response.text,
      `rest:${response.result_type}:${response.client_txn_id}`,
      typeof data.notice_id === 'string' ? data.notice_id : undefined
    );
  }

  async function executeCommandWithRetry(conversationId: string, content: string) {
    const clientTxnId = crypto.randomUUID();
    try {
      return await chatV2Api.executeCommand(conversationId, clientTxnId, content);
    } catch {
      return chatV2Api.executeCommand(conversationId, clientTxnId, content);
    }
  }

  const forkAssistantMessage: ForkAssistantMessage = async (sourceSessionId, sourceSeq) => {
    if (!currentConversation) return;
    try {
      const fork = await chatV2Api.forkAssistantMessage(currentConversation.conversation_id, {
        source_session_id: sourceSessionId,
        source_seq: sourceSeq
      });
      addToast('Conversation forked.', 'success');
      await goto(conversationUrl(fork.conversation_id));
    } catch (caughtError) {
      addToast(asApiError(caughtError).message, 'error', 4000, 'Unable to fork conversation');
      throw caughtError;
    }
  };
  setContext(forkAssistantMessageContext, forkAssistantMessage);

  setContext<FailedUserMessageActions>(failedUserMessageActionsContext, {
    enabled: (id) => pageAlive && chatV2OwnsActiveConversation()
      && chatV2Store.snapshot.admissionPlacements[id]?.status === 'failed',
    retry: (id) => changeFailedUserMessage(id, 'retry'),
    discard: (id) => changeFailedUserMessage(id, 'discard'),
    sendWithoutFailed: (id) => changeFailedUserMessage(id, 'send_without_failed'),
  });

  async function changeFailedUserMessage(clientMessageId: string, action: FailedOutboxAction): Promise<void> {
    const conversationId = conversationIdFromRoute();
    if (!pageAlive || !chatV2OwnsActiveConversation(conversationId)) return;
    await conversationController(conversationId)?.send.changeFailed(clientMessageId, action);
  }

  let sessionInfo = $state<SessionInfoData | null>(null);
  let sessionInfoLoading = $state(false);
  let sessionInfoRequestId = 0;
  let latestRuntimeSelection = $state<{
    sessionId: string;
    selection: import('$lib/types/api').RuntimeSelection;
  } | null>(null);
  let sessionNarrativeExpanded = $state(false);

  interface ConversationViewCacheEntry {
    conversation: Conversation;
    queuedCount: number;
    queuedMessages: QueuedMessage[];
    contextUsage: ContextUsage | null;
    sessionInfo: SessionInfoData | null;
    visibleStartIndex: number;
    scrollTop: number;
    userScrolledUp: boolean;
    viewportAnchor: TimelineViewportAnchor | null;
    turnInProgress: boolean;
    awaitingAssistantStart: boolean;
    activeTurnChatMode: ChatModeTone;
    fetchedAt: number;
  }

  const conversationViewCache = new Map<string, ConversationViewCacheEntry>();
  let conversationViewSaveTimer: number | null = null;

  function nextSessionInfoRequestId(): number {
    sessionInfoRequestId += 1;
    return sessionInfoRequestId;
  }

  function invalidateSessionInfo(): void {
    nextSessionInfoRequestId();
    sessionInfo = null;
    sessionInfoLoading = false;
    sessionNarrativeExpanded = false;
    diagnosticsOwnerSessionId = null;
    contextUsage = null;
    lastGenerationPerformance = null;
  }

  function isStaleSessionInfoLoad(requestId: number, conversationId: string, sessionId: string): boolean {
    return (
      requestId !== sessionInfoRequestId ||
      currentConversation?.conversation_id !== conversationId ||
      currentConversation?.active_session_id !== sessionId
    );
  }

  function formatTokenCount(value: number | null | undefined): string {
    if (typeof value !== 'number' || !Number.isFinite(value)) return 'n/a';
    return value.toLocaleString();
  }

  function performanceMeasurementLabel(performance: GenerationPerformanceSnapshot | null): string {
    return performance?.measured_at
      ? `Measured ${new Date(performance.measured_at).toLocaleString()}`
      : 'Local runtime telemetry is not available for this model.';
  }

  function performanceHardwareLabel(performance: GenerationPerformanceSnapshot | null): string {
    if (!performance) return '';
    return [
      performance.processor ? `Processor ${performance.processor}` : null,
      performance.gpu_residency ? `GPU residency ${performance.gpu_residency}` : null,
      performance.digest ? `Digest ${performance.digest}` : null,
    ].filter(Boolean).join(' · ');
  }

  function optionalPerformanceMetrics(performance: GenerationPerformanceSnapshot | null) {
    return performance ? localPerformanceMetrics(performance) : [];
  }

  function formatPercent(value: number | null | undefined): string {
    if (typeof value !== 'number' || !Number.isFinite(value)) return 'n/a';
    return `${Math.round(value)}%`;
  }

  function clampPercent(value: number | null | undefined): number {
    if (typeof value !== 'number' || !Number.isFinite(value)) return 0;
    return Math.min(100, Math.max(0, value));
  }

  function contextWindowUsagePercentage(usage: ContextUsage): number {
    return usage.max_context_tokens > 0 ? (usage.prompt_tokens / usage.max_context_tokens) * 100 : usage.percentage;
  }

  function contextUsageColor(usage: ContextUsage | null): string {
    if (!usage) return 'text-muted';
    const contextWindowPercentage = contextWindowUsagePercentage(usage);
    if (contextWindowPercentage > 95) return 'text-danger';
    if (contextWindowPercentage > 85) return 'text-danger/80';
    if (contextWindowPercentage > 65) return 'text-warning';
    return 'text-success';
  }

  function contextUsageStroke(usage: ContextUsage | null): string {
    if (!usage) return 'rgb(var(--color-muted))';
    const contextWindowPercentage = contextWindowUsagePercentage(usage);
    if (contextWindowPercentage > 95) return 'rgb(var(--color-danger))';
    if (contextWindowPercentage > 85) return 'rgb(var(--color-danger) / 0.8)';
    if (contextWindowPercentage > 65) return 'rgb(var(--color-warning))';
    return 'rgb(var(--color-success))';
  }

  function contextDonutDashOffset(value: number | null | undefined): number {
    const percentage = clampPercent(value);
    return CONTEXT_DONUT_CIRCUMFERENCE * (1 - percentage / 100);
  }

  function activeAgentProfileLabel(): string | null {
    const profileId = currentConversation?.agent_profile_id;
    if (profileId) return profileId;
    return contextUsageProfileLabel(activeContextUsage());
  }

  function activeRuntimeModel(): ReturnType<typeof runtimeModelPresentation> {
    const sessionId = currentConversation?.active_session_id ?? null;
    return runtimeModelPresentation(
      activeContextUsage(),
      latestRuntimeSelection && latestRuntimeSelection.sessionId === sessionId ? latestRuntimeSelection.selection : null,
    );
  }

  function runtimeProfileDetails(runtime: ReturnType<typeof runtimeModelPresentation>): string {
    return [
      `Profile: ${activeAgentProfileLabel() ?? 'default'}`,
      runtime.providerId ? `Provider: ${runtime.providerId}` : null,
      runtime.model ? `Model: ${runtime.model}` : null,
      runtime.effort ? `Thinking: ${runtime.effort}` : null,
      runtime.model ? (runtime.selected ? 'Selected for next message' : 'Last measured model') : null,
    ].filter(Boolean).join('\n');
  }

  function activeContextUsage(): ContextUsage | null {
    const sessionId = currentConversation?.active_session_id ?? null;
    return diagnosticsOwnerSessionId === sessionId ? contextUsage : null;
  }

  function activeLastGeneration(): GenerationPerformanceSnapshot | null {
    const sessionId = currentConversation?.active_session_id ?? null;
    return diagnosticsOwnerSessionId === sessionId ? lastGenerationPerformance : null;
  }

  function applyContextUsageSnapshot(
    usage: ContextUsage | null | undefined,
    ownerSessionId = currentConversation?.active_session_id ?? null,
  ): void {
    if (!acceptsSessionDiagnostics(
      null,
      currentConversation?.active_session_id ?? null,
      ownerSessionId,
    )) return;
    if (!usage) return;
    const previousOwnerSessionId = diagnosticsOwnerSessionId;
    diagnosticsOwnerSessionId = ownerSessionId;
    contextUsage = previousOwnerSessionId === ownerSessionId
      ? mergeContextUsage(contextUsage, usage)
      : usage;
    if (sessionInfo?.intaris_session_id === ownerSessionId) {
      sessionInfo = mergeSessionContextUsage(sessionInfo, contextUsage);
      if (currentConversation) {
        setSessionInfo(currentConversation.conversation_id, ownerSessionId!, sessionInfo);
      }
    }
  }

  function applyLastGenerationSnapshot(
    performance: GenerationPerformanceSnapshot | null | undefined,
    ownerSessionId = currentConversation?.active_session_id ?? null,
  ): void {
    if (!acceptsSessionDiagnostics(
      null,
      currentConversation?.active_session_id ?? null,
      ownerSessionId,
    )) return;
    if (performance === undefined) return;
    const previousOwnerSessionId = diagnosticsOwnerSessionId;
    diagnosticsOwnerSessionId = ownerSessionId;
    lastGenerationPerformance = previousOwnerSessionId === ownerSessionId
      ? mergeLatestPerformance(lastGenerationPerformance, performance)
      : performance;
    if (sessionInfo?.intaris_session_id === ownerSessionId) {
      sessionInfo = { ...sessionInfo, last_generation: lastGenerationPerformance };
    }
  }

  function applyCachedSessionDiagnostics(sessionId: string | null, info: SessionInfoData | null): void {
    const diagnostics = diagnosticsForSession(sessionId, info);
    const previousOwnerSessionId = diagnosticsOwnerSessionId;
    diagnosticsOwnerSessionId = diagnostics.ownerSessionId;
    contextUsage = previousOwnerSessionId === diagnostics.ownerSessionId
      ? mergeContextUsage(contextUsage, diagnostics.contextUsage)
      : diagnostics.contextUsage;
    lastGenerationPerformance = previousOwnerSessionId === diagnostics.ownerSessionId
      ? mergeLatestPerformance(lastGenerationPerformance, diagnostics.lastGeneration)
      : diagnostics.lastGeneration;
  }

  function sessionNarrativeText(info: SessionInfoData | null): string | null {
    if (!info) return null;
    if (info.summary) return info.summary;
    const intentionView = extractIntentionDisplay(info.intention);
    return intentionView.intention || intentionView.title || null;
  }

  function sessionNarrativeLabel(info: SessionInfoData | null): string {
    return info?.summary ? 'Summary' : 'Intention';
  }

  function contextMetricDescription(label: string): string {
    const descriptions: Record<string, string> = {
      Prompt: 'Tokens currently projected into this model request. High values increase latency/cost and can reduce model focus; if this stays high, split the work or compact the session.',
      'Context window': 'Effective context window: the selected model window, or the lower context window limit set on the agent or runtime profile. All budgets below derive from it. Larger windows are safety margin, not a goal to fill.',
      'Max input': 'Hard prompt/input cap reported by the selected model. Some providers expose a larger total context window but a smaller input limit.',
      'Prompt budget': 'Prompt room after applying input caps and reserving output tokens. A request never exceeds it.',
      'Projection trigger': 'At this size (85% of the prompt budget) Cognis clears the oldest tool results into recoverable placeholders. If that is not enough, it compacts the session.',
      'Turn-start target': 'Size a projection aims for at the start of a turn or when the provider cache has expired (25% of the prompt budget).',
      'Within-turn target': 'Size a projection aims for between model calls of one turn (35% of the prompt budget). It is higher so the evidence of the current task stays verbatim.'
    };
    return descriptions[label] ?? '';
  }

  function contextMetric(label: string, value: string): { label: string; value: string; description: string } {
    return {
      label,
      value,
      description: contextMetricDescription(label)
    };
  }

  function contextMetricPercent(value: number | null | undefined, maximum: number | null | undefined): number {
    if (typeof value !== 'number' || typeof maximum !== 'number' || maximum <= 0) return 0;
    return clampPercent((value / maximum) * 100);
  }

  function contextMetricBarColor(percent: number): string {
    if (percent >= 100) return 'bg-danger';
    if (percent > 90) return 'bg-danger/80';
    if (percent > 75) return 'bg-warning';
    return 'bg-success';
  }

  function contextBudgetBars(usage: ContextUsage): Array<{
    label: string;
    value: string;
    description: string;
    percent: number;
    color: string;
  }> {
    const policy = usage.context_projection_policy;
    const effectiveBudget = usage.available_prompt_tokens ?? usage.effective_prompt_budget;
    const bars = [
      {
        label: 'Prompt usage',
        value: `${formatTokenCount(usage.prompt_tokens)} / ${formatTokenCount(usage.max_context_tokens)}`,
        description: contextMetricDescription('Prompt'),
        percent: clampPercent(contextWindowUsagePercentage(usage))
      },
      {
        label: 'Prompt budget',
        value: `${formatTokenCount(usage.prompt_tokens)} / ${formatTokenCount(effectiveBudget)}`,
        description: contextMetricDescription('Prompt budget'),
        percent: contextMetricPercent(usage.prompt_tokens, effectiveBudget)
      },
      {
        label: 'Projection trigger',
        value: `${formatTokenCount(usage.prompt_tokens)} / ${formatTokenCount(policy?.trigger_tokens)}`,
        description: contextMetricDescription('Projection trigger'),
        percent: contextMetricPercent(usage.prompt_tokens, policy?.trigger_tokens)
      }
    ];
    return bars.map((bar) => ({ ...bar, color: contextMetricBarColor(bar.percent) }));
  }

  function contextBudgetChips(usage: ContextUsage): Array<{ label: string; value: string; description: string }> {
    const policy = usage.context_projection_policy;
    return [
      contextMetric('Turn-start target', formatTokenCount(policy?.cross_turn_target_tokens)),
      contextMetric('Within-turn target', formatTokenCount(policy?.within_turn_target_tokens))
    ];
  }

  function rememberHeaderInfoTrigger(event?: MouseEvent): void {
    headerInfoTrigger = event?.currentTarget instanceof HTMLElement
      ? event.currentTarget
      : document.activeElement instanceof HTMLElement ? document.activeElement : null;
  }

  function toggleHeaderInfo(event?: MouseEvent): void {
    if (conversationInfoDrawer.open) {
      closeHeaderInfo(false);
      return;
    }
    rememberHeaderInfoTrigger(event);
    conversationInfoDrawer.mode = 'overview';
    conversationInfoDrawer.contextOpen = false;
    conversationInfoDrawer.setOpen(true);
  }

  const canManageInspectorConversationLifecycle = $derived(
    canShowConversationLifecycleActions(
      currentConversation ? navigation.scope : null,
      currentConversation?.conversation_id ?? null,
      navigation.selected !== null,
      isTaskControlMode,
      currentConversation ? isAgentDirectConversation(currentConversation) : false,
    )
  );
  onDestroy(() => sidebarReconciliation.dispose());
  onDestroy(() => waitingReconciliation.dispose());

  const inspectorTab = $derived<ConversationInfoTab>(headerInfoMode === 'context' ? 'overview' : headerInfoMode);

  function selectInspectorTab(tab: ConversationInfoTab): void {
    conversationInfoDrawer.mode = tab;
  }

  // The root Session tab reads its detail whenever it becomes shown: opened, selected, or returned to from a session.
  let rootSessionInfoShownFor: string | null = null;
  $effect(() => {
    const sid = currentConversation?.active_session_id ?? null;
    const shown = conversationInfoDrawer.open && inspectorTab === 'session' && !navigation.selected && sid;
    if (!shown) {
      rootSessionInfoShownFor = null;
      return;
    }
    if (rootSessionInfoShownFor === sid) return;
    rootSessionInfoShownFor = sid;
    untrack(() => {
      if (!sessionInfo && !sessionInfoLoading) void loadSessionInfo();
    });
  });

  type InspectorSessionDetails = Omit<SessionDetailsProps, 'detail' | 'sessionId' | 'runtimeDetailsFooter'>;

  function inspectorSessionDetails(conversation: Conversation): InspectorSessionDetails {
    // The conversation's own lifecycle and star belong to its root session only.
    if (navigation.selected) return {};
    const lifecycle = canManageInspectorConversationLifecycle;
    return {
      yoloMode: sessionYoloEnabled(
        conversation,
        conversationAgent(conversation) ?? null,
        null,
        sessionInfo?.maximum_outcome,
      ),
      performance: activeLastGeneration(),
      onOpenIntaris: openIntarisSession,
      canStar: !isTaskControlMode && canStarConversation(conversation),
      starred: Boolean(conversation.starred_at),
      starBusy: starringConversationId === conversation.conversation_id,
      onToggleStar: () => { void toggleConversationStar(conversation); },
      canArchive: lifecycle,
      canDelete: lifecycle,
      archived: conversation.status === 'archived',
      archiveBusy: archivingConversation,
      deleteBusy: deletingConversation,
      onArchive: lifecycle ? archiveConversation : undefined,
      onRestore: lifecycle ? restoreConversation : undefined,
      onDelete: lifecycle ? deleteConversation : undefined,
    };
  }

  function openInspectorWork(category: WorkCategory = 'files', focus?: WorkInitialFocus, sessionId?: string): void {
    pendingInspectorWork = { scopeKey: navigation.scope.key, category, focus: focus ?? null, sessionId };
    conversationInfoDrawer.mode = 'work';
    conversationInfoDrawer.setOpen(true);
  }

  async function viewSession(sessionId: string, node?: WorkstreamRef): Promise<void> {
    // An overlaid or focused inspector covers the chat; opening a session from it shows that session.
    if (await navigation.view(sessionId, node) && (inspectorPresentation === 'overlay' || inspectorPresentation === 'focus') && headerInfoOpen) {
      closeHeaderInfo(false);
    }
  }
  provideChatNavigation(() => navigation.scope, viewSession);

  function toggleWorkView(event?: MouseEvent): void {
    if (headerInfoOpen && headerInfoMode === 'work') {
      closeHeaderInfo();
      return;
    }
    rememberHeaderInfoTrigger(event);
    conversationInfoDrawer.mode = 'work';
    conversationInfoDrawer.setOpen(true);
  }

  function closeHeaderInfo(restoreFocus = true): void {
    conversationInfoDrawer.close();
    const trigger = headerInfoTrigger;
    headerInfoTrigger = null;
    if (!restoreFocus) return;
    requestAnimationFrame(() => {
      trigger?.focus();
    });
  }

  $effect(() => {
    const conversationId = currentConversation?.conversation_id ?? null;
    if (conversationId === headerInfoConversationId) return;
    headerInfoConversationId = conversationId;
    untrack(() => {
      navigation.reset();
      invalidateSessionInfo();
      rootSessionInfoShownFor = null;
    });
  });

  function applyQueuedMessageSnapshot(messages: QueuedMessage[], count = messages.length): void {
    chatV2Store.replaceQueue({ messages, queued_count: count });
    applyChatV2StateToTimeline();
  }

  /** The shared queue panel sent the edit or delete; the page's store takes its response. */
  function applyQueuedMutation(
    response: QueueMutationResponse,
    mutation: { kind: 'update'; message: QueueMessage; content: string } | { kind: 'delete'; message: QueueMessage },
  ): void {
    if (!shouldApplyChatMutationResponse(
      response.conversation_id,
      currentConversation?.conversation_id ?? null,
      chatV2Store.snapshot.conversationId,
    )) return;
    if (mutation.kind === 'update') chatV2Store.updateQueuedAdmission(mutation.message.queue_id, mutation.content, mutation.message);
    else chatV2Store.deleteQueuedAdmission(mutation.message.queue_id, mutation.message.client_message_id);
    chatV2Store.applyQueueMutation(response);
    applyChatV2StateToTimeline();
  }

  function applyConversationRuntimeSnapshot(
    event: Extract<CognisWebSocketEvent, { type: 'conversation_runtime_snapshot' }>
  ): void {
    if (isRuntimeSnapshotOlderThanView(event.server_time, conversationViewServerTimeMs)) {
      void refreshConversationView('stale-runtime-snapshot');
      return;
    }
    applyQueuedMessageSnapshot(event.queued_messages, event.queued_count);
    applyLastGenerationSnapshot(event.last_generation);
    lastRuntimeSnapshotAt = Date.now();
    // A genuine runtime snapshot proves the WebSocket works: re-arm the
    // stale-runtime refresh budget.
    staleRuntimeRefreshAttempts = 0;
    // Chat v2 runtime frames are the sole authority for turn state. This
    // compatibility event retains queue/performance metadata only.
  }

  async function refreshQueuedMessages(conversationId = currentConversation?.conversation_id ?? ''): Promise<void> {
    if (!conversationId) return;
    try {
      const response = await api.conversations.getQueue(conversationId);
      if (conversationId !== currentConversation?.conversation_id) return;
      applyQueuedMessageSnapshot(response.messages, response.queued_count);
    } catch {
      // Queue state is best-effort and will recover on the next websocket event.
    }
  }

  let contextUsage = $state<ContextUsage | null>(null);
  let lastGenerationPerformance = $state<GenerationPerformanceSnapshot | null>(null);
  let diagnosticsOwnerSessionId = $state<string | null>(null);

  let ongoingWorkDrawerOpen = $state(false);
  let retainedChatTodos = $state<ChatTodo[]>([]);
  let backendConversationState = $state<ConversationStateEnvelope | null>(null);

  let unsubscribeWs: (() => void) | null = null;
   let visibilityHandler: (() => void) | null = null;
  let focusHandler: (() => void) | null = null;
  let pageShowHandler: ((event: PageTransitionEvent) => void) | null = null;
  let onlineHandler: (() => void) | null = null;
  let pageHideHandler: (() => void) | null = null;
  let foregroundSyncTimer: number | null = null;
  let historySectionDayTimer: number | null = null;
  let conversationLoadRequestId = 0;
  let mobileDrawerPreviouslyFocused: HTMLElement | null = null;
  let initialLoadTimeoutTimer: number | null = null;
  let conversationSwitchTimeoutTimer: number | null = null;
  let conversationSwitchStartedAt = 0;

  const CHAT_INITIAL_LOAD_TIMEOUT_MS = 10000;

  function isLlmUnavailableForSetup(): boolean {
    const llmDetails = JSON.stringify($workspaceHealth.health?.providers?.llm ?? {}).toLowerCase();
    return llmDetails.includes('no llm model configured') || llmDetails.includes('not configured');
  }

  // A model here has no part in what an agent of another instance answers.
  const composerBlocked = $derived(isLlmUnavailableForSetup() && !currentConversation?.remote_agent);

  function isWebConversation(conversation: Conversation | null): boolean {
    return isWebContextType(conversation?.context?.type);
  }


  function managedConversationState(conversation: Conversation | null): string {
    return conversation?.managed_agent?.conversation_state ?? 'open';
  }

  function managedTurnState(conversation: Conversation | null): string {
    return managedConversationTurnState(conversation);
  }

  function managedConversationActive(conversation: Conversation | null): boolean {
    const state = managedTurnState(conversation);
    return state === 'running' || state === 'queued';
  }

  function applyManagedActionResponse(response: { managed_agent?: Conversation['managed_agent'] | null }): void {
    if (!currentConversation || !response.managed_agent) return;
    const updated = {
      ...currentConversation,
      managed_agent: response.managed_agent,
      has_active_turn: response.managed_agent.turn_state === 'running' || response.managed_agent.turn_state === 'queued',
    };
    currentConversation = updated;
    patchConversationInList(updated.conversation_id, updated);
  }

  let showPushPrompt = $derived.by(() => {
    if (!currentConversation || !isWebConversation(currentConversation)) return false;
    if (pushPromptDismissed || pushSubscriptionKnownEnabled) return false;
    if (permissionState() === 'denied') return false;
    return isWebPushSupported() || needsIosHomeScreenInstall();
  });

  function pushPromptText(): string {
    if (needsIosHomeScreenInstall()) {
      return 'Install Cognis to your Home Screen, then open it there to enable native iOS notifications.';
    }
    return 'Enable native notifications for new web chat replies, task updates, and approval prompts.';
  }

  async function enableChatNotifications(): Promise<void> {
    pushPromptBusy = true;
    pushPromptError = '';
    pushDeliveryError = '';
    try {
      const result = await enableWebPush();
      if (result.ok) {
        pushSubscriptionKnownEnabled = true;
        pushPromptDismissed = true;
        setWebPushPromptDismissed(true);
        addToast(result.message, 'success');
      } else {
        pushPromptError = result.message;
      }
    } finally {
      pushPromptBusy = false;
    }
  }

  async function reconcileChatNotifications(): Promise<void> {
    // Reconcile whenever the user opted in on this device, even if the last
    // check found the subscription gone: it is silently recreated.
    if (!wantsWebPush()) return;
    pushSubscriptionKnownEnabled = await reconcileWebPushSubscription();
    const status = await api.push.status().catch(() => null);
    pushDeliveryError = status?.last_error ?? '';
  }

  function isReadOnly(conversation: Conversation | null): boolean {
    if (!conversation) return true;
    if (conversation.is_readonly_for_caller) return true;
    if (conversation.status !== 'active') return true;
    if (isManagedConversation(conversation)) return true;
    // Readers chat in the document; the owner's chat app shows the exchange as audit.
    if (isDocumentChat(conversation)) return true;
    if (!isWebConversation(conversation)) return true;
    return false;
  }

  const BLOCKED_SESSION_STATES = new Set(['terminated', 'failed', 'cancelled', 'suspended']);
  function activeSessionStatus(): string | null {
    if (!currentConversation?.active_session_id) return null;
    const root = sessions.find((s) => s.session_id === currentConversation?.active_session_id);
    return root?.status ?? null;
  }

  function backingSessionCount(): number {
    return activeRootSessionLineageIds(
      sessions,
      currentConversation?.active_session_id,
    ).size;
  }

  function backingSessionBadgeLabel(): string | null {
    const count = backingSessionCount();
    return count > 1 ? `${count} backing sessions` : null;
  }

  let backingSessionBadge = $derived(backingSessionBadgeLabel());

  let activeSessionLineage = $derived(
    activeRootSessionLineageIds(sessions, currentConversation?.active_session_id),
  );

  function isSessionBlocked(): boolean {
    const status = activeSessionStatus();
    return status !== null && BLOCKED_SESSION_STATES.has(status);
  }

  async function startNewConversationFromBlockedSession(): Promise<void> {
    if (!currentConversation || isReadOnly(currentConversation)) return;
    if (currentConversation.remote_agent) {
      openQuickChat({ agentId: currentConversation.remote_agent.agent_id, projectId: null });
      return;
    }
    error = '';
    awaitingAssistantStart = false;
    turnInProgress = false;
    activeTurnChatMode = 'default';
    clearConversationTurnState(currentConversation.conversation_id);
    try {
      const response = await executeCommandWithRetry(currentConversation.conversation_id, '/new');
      await applyCommandResponse(response);
    } catch (caughtError) {
      addToast(asApiError(caughtError).message, 'error', 4000, 'Unable to start a new conversation');
    }
  }

  function persistLastOpenedConversation(conversation: Conversation): void {
    if (typeof window === 'undefined') return;
    if (conversation.status === 'active' && isWebConversation(conversation) && !isAgentDirectConversation(conversation)) {
      const entry = serializeLastOpenedConversationEntry(lastOpenedConversationEntry(conversation));
      window.sessionStorage.setItem(CHAT_STORAGE_KEYS.lastOpenedConversation, entry);
      window.sessionStorage.setItem(lastOpenedConversationStorageKey(conversation.agent_id), entry);
      window.localStorage.setItem(CHAT_STORAGE_KEYS.lastOpenedConversation, entry);
      window.localStorage.setItem(lastOpenedConversationStorageKey(conversation.agent_id), entry);
      void api.conversations.rememberOpened(conversation.conversation_id).catch((error) => {
        console.debug('Failed to persist opened conversation', error);
      });
    }
  }

  function clearLastOpenedConversation(conversationId: string | null | undefined = null): void {
    if (typeof window === 'undefined') return;
    const stores = [window.sessionStorage, window.localStorage];
    if (!conversationId) {
      for (const storage of stores) {
        for (let index = storage.length - 1; index >= 0; index -= 1) {
          const key = storage.key(index);
          if (key && isLastOpenedConversationStorageKey(key)) {
            storage.removeItem(key);
          }
        }
      }
      return;
    }
    for (const storage of stores) {
      for (let index = storage.length - 1; index >= 0; index -= 1) {
        const key = storage.key(index);
        if (!key || !isLastOpenedConversationStorageKey(key)) continue;
        if (parseLastOpenedConversationEntry(storage.getItem(key))?.conversation_id === conversationId) {
          storage.removeItem(key);
        }
      }
    }
  }

  function nextVisibleConversationId(excludingConversationId: string): string | null {
    return conversations.find((conversation) => (
      conversation.conversation_id !== excludingConversationId
      && !isAgentDirectConversation(conversation)
    ))?.conversation_id ?? null;
  }

  let chatTodos = $derived.by(() => {
    const backendTodos = backendConversationState?.conversation_id === currentConversation?.conversation_id
      ? backendTodoSnapshot(backendConversationState)
      : null;
    if (backendTodos !== null) {
      return backendTodos;
    }
    const latestTodos = selectLatestTodoState(chatV2Store.visibleItems, currentConversation?.context?.type === 'web');
    if (latestTodos.length > 0) {
      return latestTodos;
    }
    if (hasVisiblePending) {
      return retainedChatTodos;
    }
    return [];
  });
  let visibleChatProgressTodos = $derived(activeVisibleTodos(chatTodos));
  let projectedConversationWork = $derived.by(() => (
    directChildBackgroundWork(backgroundWork.items, activeSessionLineage)
  ));
  let currentCycleWork = $derived.by(() => (
    currentConversation
      ? currentCycleDelegations(
          chatV2Store.visibleItems,
          chatV2Store.cycleStates,
          currentActiveTurnId,
          currentConversation.conversation_id,
        )
      : []
  ));
  // Tasks and managed conversations started from this chat are work items, not background work.
  let chatStartedWork = $derived($chatTaskWork.filter((item) => (
    item.controller_conversation_id === currentConversation?.conversation_id
  )));
  let currentConversationWork = $derived.by(() => [
    ...mergeCurrentCycleDelegations(projectedConversationWork, currentCycleWork),
    ...chatStartedWork,
  ]);
  let shouldShowOngoingWorkDrawer = $derived(
    chatTodos.length > 0 || currentConversationWork.length > 0
  );
  let currentConversationHasActiveBackgroundWork = $derived(
    currentConversationWork.some(backgroundWorkItemIsRunning)
  );
  const observedBackgroundCommandCalls = new Set<string>();
  $effect(() => {
    for (const item of chatV2Store.visibleItems) {
      if (
        item.kind !== 'tool_call'
        || item.tool_name !== 'bash'
        || item.arguments?.run_in_background !== true
        || item.result_preview == null
        || observedBackgroundCommandCalls.has(item.call_id)
      ) continue;
      observedBackgroundCommandCalls.add(item.call_id);
      void resyncSidebarData('background-command-started', { force: true });
    }
  });
  function conversationHasActiveBackgroundWork(conversationId: string): boolean {
    return chatWorkItems.some((item) => (
      item.controller_conversation_id === conversationId
      && backgroundWorkItemIsRunning(item)
    ));
  }

  function isBackgroundTargetConversation(conversationId: string): boolean {
    return chatWorkItems.some((item) => (
      item.kind === 'managed_conversation'
      && item.target_conversation_id === conversationId
    ));
  }

  function visibleTodoSnapshot(todos: ChatTodo[] | undefined): ChatTodo[] {
    return activeVisibleTodos(todos);
  }

  function hasIncompleteTodo(todos: ChatTodo[]): boolean {
    return todos.some((todo) => todo.status !== 'completed' && todo.status !== 'cancelled');
  }

  function setConversationTodoSnapshot(conversationId: string | null | undefined, todos: ChatTodo[]): void {
    if (!conversationId) return;
    const current = conversationTodoSnapshots[conversationId];
    if (
      current?.length === todos.length
      && current.every((item, index) => {
        const next = todos[index];
        return item.content === next.content
          && item.status === next.status
          && item.priority === next.priority;
      })
    ) {
      return;
    }
    conversationTodoSnapshots = {
      ...conversationTodoSnapshots,
      [conversationId]: todos,
    };
  }

  function conversationTodoProgressTodos(conversation: Conversation): ChatTodo[] {
    if (conversation.conversation_id === currentConversation?.conversation_id) {
      return visibleChatProgressTodos.length > 0
        ? visibleChatProgressTodos
        : visibleTodoSnapshot(conversationTodoSnapshots[conversation.conversation_id]);
    }
    return visibleTodoSnapshot(conversationTodoSnapshots[conversation.conversation_id]);
  }

  function shouldShowConversationTodoProgress(conversation: Conversation): boolean {
    const todos = conversationTodoProgressTodos(conversation);
    return Boolean(conversation.has_active_turn || (conversation.conversation_id === currentConversation?.conversation_id && turnInProgress))
      && todos.length > 0
      && hasIncompleteTodo(todos);
  }

  function backendTodoSnapshot(state: ConversationStateEnvelope | null): ChatTodo[] | null {
    if (!state) return null;
    const activeSessionTodos = state.active_session?.todos;
    const taskTodos = (state.task?.relevant_step ?? state.task?.current_step ?? null)?.todos;
    const sourceTodos = Array.isArray(activeSessionTodos)
      ? activeSessionTodos
      : taskTodos;
    if (!Array.isArray(sourceTodos)) return null;
    return sourceTodos.map((todo) => ({
      content: todo.content,
      status: todo.status,
      priority: todo.priority ?? 'normal',
    }));
  }

  function conversationStateConversationPatch(state: ConversationStateEnvelope): Partial<Conversation> {
    const pendingInput = conversationPendingSnapshotFlags(state).hasAnyPendingInput;
    const patch: Partial<Conversation> = {
      pending_notification_types: state.pending?.notification_types ?? [],
      // A turn that is waiting for a question, credential, auth challenge, or
      // escalation is paused from the user's perspective. Do not render it as
      // active and trigger stale-runtime recovery refreshes that remount the
      // input form.
      has_active_turn: Boolean(state.active_turn?.has_active_turn) && !pendingInput,
      active_session_status: state.active_session?.status ?? null,
      active_session_completion_reason: state.active_session?.completion_reason ?? null,
      active_turn_chat_mode: typeof state.active_turn?.chat_mode === 'string'
        ? normalizeChatModeTone(state.active_turn.chat_mode)
        : null,
      active_turn_chat_mode_source: typeof state.active_turn?.chat_mode_source === 'string'
        ? state.active_turn.chat_mode_source as import('$lib/types/api').ChatModeSource
        : null,
    };
    return patch;
  }

  function applyConversationStateSnapshot(
    state: ConversationStateEnvelope | null | undefined,
    options: { patchConversationRows?: boolean } = {},
  ): void {
    if (!state) return;
    const { patchConversationRows = true } = options;
    const conversationId = state.conversation_id;
    const chatV2OwnsConversation = chatV2OwnsActiveConversation(conversationId);
    if (conversationId === currentConversation?.conversation_id) {
      // A changed state can carry a new or settled request the model has not heard about.
      if (state.state_version > (backendConversationState?.state_version ?? 0)) void pendingModel?.refresh();
      backendConversationState = state;
      turnInProgress = conversationStateTurnActivity({
        currentActive: turnInProgress,
        snapshotActive: Boolean(state.active_turn?.has_active_turn),
        hasPendingInput: conversationPendingSnapshotFlags(state).hasAnyPendingInput,
        chatV2OwnsConversation,
      });
    }
    if (patchConversationRows) {
      patchConversationInList(
        conversationId,
        conversationStatePatchForAuthority(
          conversationStateConversationPatch(state) as Record<string, unknown>,
          chatV2OwnsConversation,
        ) as Partial<Conversation>,
        { pendingNotificationSource: 'server' },
      );
    }
    const todos = backendTodoSnapshot(state);
    if (todos !== null) {
      setConversationTodoSnapshot(conversationId, todos);
    }
  }

  function applyConversationStateDelta(event: Extract<import('$lib/types/api').CognisWebSocketEvent, { type: 'conversation_state_delta' }>): void {
    const replacement = event.replace?.state;
    if (replacement && typeof replacement === 'object') {
      applyConversationStateSnapshot(replacement as ConversationStateEnvelope);
    } else if (event.snapshot_required && currentConversation?.conversation_id === event.conversation_id) {
      void recoverChatV2Canonical(
        event.conversation_id,
        conversationLoadRequestId,
      );
    }
  }
  $effect(() => {
    if (currentConversation && chatTodos.length > 0) {
      setConversationTodoSnapshot(currentConversation.conversation_id, chatTodos);
    }
  });

  let isPreSessionConversation = $derived.by(() =>
    isPreSessionChatConversation(currentConversation, sessions.length)
  );

  function socketErrorMessage(event: import('$lib/types/api').WebSocketErrorEvent): string {
    if (event.code === 'provider_unreachable:guardrails') {
      return 'Guardrails service is unreachable — tool calls are blocked until it recovers. Check that Intaris is running.';
    }
    if (event.code === 'provider_unreachable:memory') {
      return "Memory is currently unavailable — this conversation won't have access to past context.";
    }
    if (event.code === 'provider_not_configured:llm') {
      return 'No LLM provider is configured. Go to Settings → Providers to add one.';
    }
    if (event.code === 'provider_error:llm') {
      const detail = event.detail && typeof event.detail.error_detail === 'string' ? ` ${event.detail.error_detail}` : '';
      return `LLM provider returned an error.${detail}`.trim();
    }
    if (event.code === 'session_creation_failed') {
      return 'Could not create or recover the conversation session. Try again or check the diagnostics page.';
    }
    if (event.code === 'session_ended') {
      return 'This session has ended. Use /new or Start new conversation to continue.';
    }
    if (event.code === 'turn_cancelled') {
      return 'The current turn was cancelled.';
    }
    if (event.code === 'pending_question') {
      return 'Answer the pending clarification request to continue.';
    }
    if (event.code === 'pending_input_request') {
      return 'Resolve or cancel the pending credential/auth request to continue.';
    }
    return event.message;
  }

  function timestampValue(value: string | null | undefined): number {
    if (!value) return 0;
    const parsed = Date.parse(value);
    return Number.isNaN(parsed) ? 0 : parsed;
  }

  function millisecondsUntilNextLocalDay(now = new Date()): number {
    const nextDay = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
    return Math.max(1000, nextDay.getTime() - now.getTime() + 1000);
  }

  function stopHistorySectionDayTimer(): void {
    if (historySectionDayTimer === null || typeof window === 'undefined') return;
    window.clearTimeout(historySectionDayTimer);
    historySectionDayTimer = null;
  }

  function scheduleHistorySectionDayRefresh(): void {
    if (typeof window === 'undefined') return;
    stopHistorySectionDayTimer();
    historySectionDayTimer = window.setTimeout(() => {
      historySectionNow = new Date();
      scheduleHistorySectionDayRefresh();
    }, millisecondsUntilNextLocalDay());
  }

  function isAgentDirectConversation(conversation: Conversation | null | undefined): boolean {
    return isAgentDirectConversationSummary(conversation);
  }

  function canStarConversation(conversation: Conversation): boolean {
    return !isAgentDirectConversation(conversation);
  }

  function sortConversationsByActivity(items: Conversation[]): Conversation[] {
    return [...items].sort((left, right) => {
      const activityDelta = conversationActivityValue(right) - conversationActivityValue(left);
      if (activityDelta !== 0) return activityDelta;
      const createdDelta = timestampValue(right.created_at) - timestampValue(left.created_at);
      if (createdDelta !== 0) return createdDelta;
      return left.conversation_id.localeCompare(right.conversation_id);
    });
  }

  function sortAgentDirectChats(items: AgentDirectChat[]): AgentDirectChat[] {
    return [...items].sort((left, right) => {
      const activityDelta = conversationActivityValue(right.conversation) - conversationActivityValue(left.conversation);
      if (activityDelta !== 0) return activityDelta;
      return left.agent.agent_id.localeCompare(right.agent.agent_id);
    });
  }

  function mergeConversationList(items: Conversation[], { reset = false }: { reset?: boolean } = {}): void {
    for (const conversation of items) {
      observePendingNotificationServerPush(conversation.conversation_id);
      applyConversationStateSnapshot(conversation.conversation_state, { patchConversationRows: false });
      if (currentConversation?.conversation_id === conversation.conversation_id) {
        const mergedConversation = mergeConversationPreservingActivity(currentConversation, conversation);
        currentConversation = mergedConversation;
        if (!chatV2OwnsActiveConversation(conversation.conversation_id)) {
          turnInProgress = mergedConversation.has_active_turn;
          activeTurnChatMode = mergedConversation.has_active_turn
            ? normalizeChatModeTone(mergedConversation.active_turn_chat_mode)
            : 'default';
        }
      }
      if (isAgentDirectConversation(conversation)) {
        patchAgentDirectChat(conversation);
      }
    }
    conversations = mergeSidebarConversationRows(conversations, items, { reset });
    reconcileOpenConversationRuntime();
  }

  function reconcileOpenConversationRuntime(): void {
    if (!currentConversation || !chatV2OwnsActiveConversation(currentConversation.conversation_id)) return;
    const pendingAdmission = awaitingAssistantStart
      ? optimisticConversationTurnPatch(activeTurnChatMode)
      : null;
    const reconcile = (row: Conversation) =>
      reconcileConversationWithChatRuntime(row, chatV2Store.snapshot, pendingAdmission);
    const reconciled = reconcile(currentConversation);
    if (reconciled.has_active_turn !== currentConversation.has_active_turn) {
      // List/sidebar revisions and runtime fences are different clocks.
      // Resolve disagreements through the runtime owner, never metadata time.
      scheduleChatV2CanonicalRecovery(currentConversation.conversation_id, { immediate: true });
    }
    currentConversation = reconciled;
    conversations = conversations.map(reconcile);
    agentDirectChats = agentDirectChats.map((item) => ({
      ...item, conversation: reconcile(item.conversation),
    }));
    turnInProgress = reconciled.has_active_turn;
    activeTurnChatMode = reconciled.has_active_turn
      ? normalizeChatModeTone(reconciled.active_turn_chat_mode)
      : 'default';
  }

  function knownDirectChat(item: AgentDirectChat): AgentDirectChat {
    return { ...item, conversation: withKnownRead(item.conversation) };
  }

  function patchAgentDirectChat(conversation: Conversation): void {
    if (!isAgentDirectConversation(conversation) && !appContactBindingId(conversation)) return;
    const agent = agents.find((candidate) => candidate.agent_id === conversation.agent_id);
    if (!agent) return;
    mergeAgentDirectChats([{ agent, conversation }]);
  }

  function mergeAgentDirectChats(items: AgentDirectChat[]): void {
    const merged = new Map(agentDirectChats.map((item) => [item.agent.agent_id, item]));
    for (const item of items) {
      applyConversationStateSnapshot(item.conversation.conversation_state, { patchConversationRows: false });
      const existing = merged.get(item.agent.agent_id);
      if (existing && !shouldReplaceAgentSidebarConversation(existing.conversation, item.conversation)) continue;
      merged.set(item.agent.agent_id, existing?.conversation.conversation_id === item.conversation.conversation_id
        ? {
            agent: item.agent,
            conversation: mergeConversationPreservingActivity(existing.conversation, item.conversation),
          }
        : item);
    }
    agentDirectChats = sortAgentDirectChats([...merged.values()]);
    reconcileOpenConversationRuntime();
  }

  function observePendingNotificationServerPush(conversationId: string | null | undefined): void {
    if (!conversationId) return;
    pendingNotificationEpoch += 1;
    pendingNotificationEpochByConversation.set(conversationId, pendingNotificationEpoch);
  }

  const conversationRuntimeLifecycle = new Map<string, {
    updatedAt: string | null;
    activeTurnId: string | null;
  }>();
  function orderedConversationRuntimePatch(
    conversationId: string,
    event: Parameters<typeof orderedConversationUpdatedRowPatch>[0],
  ): ReturnType<typeof orderedConversationUpdatedRowPatch> {
    const currentState = conversationRuntimeLifecycle.get(conversationId) ?? {
      updatedAt: null,
      activeTurnId: null,
    };
    const result = orderedConversationUpdatedRowPatch(event, currentState);
    conversationRuntimeLifecycle.set(conversationId, result.state);
    return result;
  }

  function beginPendingNotificationRefresh(conversationId: string): number {
    pendingNotificationEpoch += 1;
    pendingNotificationEpochByConversation.set(conversationId, pendingNotificationEpoch);
    return pendingNotificationEpoch;
  }

  function maybeRecoverMissingConversationRow(conversationId: string, patch: Partial<Conversation>): void {
    const now = Date.now();
    if (!shouldRecoverMissingConversationRow({
      conversationId,
      patch,
      lastAttemptByConversation: missingConversationRecoveryAt,
      now,
    })) {
      return;
    }
    missingConversationRecoveryAt.set(conversationId, now);
    void resyncSidebarData('missing-attention-row', { force: true });
  }

  function patchConversationInList(
    conversationId: string,
    patch: Partial<Conversation>,
    options: {
      touchUpdatedAt?: boolean;
      touchLastMessageAt?: boolean;
      pendingNotificationSource?: 'server' | 'refetch';
    } = {}
  ): void {
    updateWaitingCaches(conversationId, item => mergeConversationRowPatch(item, patch));
    const listed = conversations.some((item) => item.conversation_id === conversationId)
      || agentDirectChats.some((item) => item.conversation.conversation_id === conversationId);
    if (!listed && currentConversation?.conversation_id === conversationId) {
      // An open chat outside the list (agent work, a filtered chat) still learns of its own replies.
      currentConversation = mergeConversationRowPatch(currentConversation, patch);
    }
    if (Object.prototype.hasOwnProperty.call(patch, 'pending_notification_types') && options.pendingNotificationSource === 'server') {
      observePendingNotificationServerPush(conversationId);
    }
    const index = conversations.findIndex((conversation) => conversation.conversation_id === conversationId);
    const now = new Date().toISOString();
    waitingConversations = waitingConversations.map((item) => item.conversation_id === conversationId
      ? mergeConversationRowPatch(item, {
          ...patch,
          ...(options.touchUpdatedAt ? { updated_at: patch.updated_at ?? now } : {}),
          ...(options.touchLastMessageAt ? { last_message_at: patch.last_message_at ?? now } : {}),
        })
      : item);
    if (index < 0) {
      if (waitingConversations.some((item) => item.conversation_id === conversationId)) {
        rememberSidebarProjection();
        return;
      }
      const direct = agentDirectChats.find((item) => item.conversation.conversation_id === conversationId);
      if (direct) {
        const effectivePatch: Partial<Conversation> = {
          ...patch,
          ...(options.touchUpdatedAt ? { updated_at: patch.updated_at ?? now } : {}),
          ...(options.touchLastMessageAt ? { last_message_at: patch.last_message_at ?? now } : {}),
        };
        const updatedDirectConversation = mergeConversationRowPatch(direct.conversation, effectivePatch);
        patchAgentDirectChat(updatedDirectConversation);
        if (currentConversation?.conversation_id === conversationId) {
          currentConversation = { ...currentConversation, ...updatedDirectConversation };
        }
        rememberSidebarProjection();
        return;
      }
      maybeRecoverMissingConversationRow(conversationId, patch);
      return;
    }
    const existing = conversations[index];
    const effectivePatch: Partial<Conversation> = {
      ...patch,
      ...(options.touchUpdatedAt ? { updated_at: patch.updated_at ?? now } : {}),
      ...(options.touchLastMessageAt ? { last_message_at: patch.last_message_at ?? now } : {}),
    };
    const updated = mergeConversationRowPatch(existing, effectivePatch);
    const next = [...conversations];
    next[index] = updated;
    conversations = sortConversationsByActivity(next);
    patchAgentDirectChat(updated);
    if (currentConversation?.conversation_id === conversationId) {
      currentConversation = { ...currentConversation, ...updated };
    }
    rememberSidebarProjection();
  }

  function removeConversationFromSidebar(
    conversationId: string,
    { markCurrentDeleted = false, canonicalRemoval = false }: {
      markCurrentDeleted?: boolean; canonicalRemoval?: boolean;
    } = {}
  ): void {
    // Filter eviction is local; only a canonical tombstone removes all scopes.
    if (canonicalRemoval) updateWaitingCaches(conversationId, () => null);
    const previousConversationCount = conversations.length;
    const previousWaitingCount = waitingConversations.length;
    const previousDirectCount = agentDirectChats.length;
    conversations = removeSidebarConversationRow(conversations, conversationId);
    waitingConversations = removeSidebarConversationRow(waitingConversations, conversationId);
    agentDirectChats = agentDirectChats.filter(
      (item) => item.conversation.conversation_id !== conversationId
    );
    conversationViewCache.delete(conversationId);
    clearLastOpenedConversation(conversationId);
    if (currentConversation?.conversation_id === conversationId && markCurrentDeleted) {
      currentConversation = { ...currentConversation, status: 'deleted' };
      turnInProgress = false;
      activeTurnChatMode = 'default';
    }
    if (previousConversationCount !== conversations.length || previousDirectCount !== agentDirectChats.length
      || previousWaitingCount !== waitingConversations.length) {
      rememberSidebarProjection();
    }
  }

  function applySidebarConversationUpsert(
    conversation: Conversation,
    revision?: string,
  ): void {
    const conversationId = conversation.conversation_id;
    const admission = sidebarRevisionAdmission.admitPush(conversationId, revision);
    if (admission.reconcile) scheduleSidebarReconciliation('sidebar-upsert-gap');
    if (!admission.apply) return;
    sidebarNetworkProjectionApplied = true;
    updateWaitingCaches(conversationId, item => mergeAuthoritativeSidebarConversation(item, conversation));
    waitingConversations = waitingConversations.map((item) => item.conversation_id === conversationId
      ? mergeAuthoritativeSidebarConversation(item, conversation)
      : item);
    observePendingNotificationServerPush(conversationId);
    applyConversationStateSnapshot(conversation.conversation_state, { patchConversationRows: false });
    if (currentConversation?.conversation_id === conversationId) {
      currentConversation = mergeAuthoritativeSidebarConversation(currentConversation, conversation);
      if (!chatV2OwnsActiveConversation(conversationId)) {
        turnInProgress = currentConversation.has_active_turn;
        activeTurnChatMode = currentConversation.has_active_turn
          ? normalizeChatModeTone(currentConversation.active_turn_chat_mode)
          : 'default';
      }
    }
    if (conversationMatchesSidebarProjectionFilter(conversation, currentSidebarProjectionFilter())) {
      if (isAgentDirectConversation(conversation) || appContactBindingId(conversation)) {
        const existingDirect = agentDirectChats.find(
          (item) => item.conversation.conversation_id === conversationId
        );
        patchAgentDirectChat(
          mergeAuthoritativeSidebarConversation(existingDirect?.conversation, conversation)
        );
      } else {
        const existingIndex = conversations.findIndex(
          (item) => item.conversation_id === conversationId
        );
        const authoritative = mergeAuthoritativeSidebarConversation(
          existingIndex >= 0 ? conversations[existingIndex] : null,
          conversation,
        );
        const next = [...conversations];
        if (existingIndex >= 0) next[existingIndex] = authoritative;
        else next.push(authoritative);
        conversations = sortConversationsByActivity(next);
      }
      rememberSidebarProjection();
    } else {
      removeConversationFromSidebar(conversationId);
    }
    reconcileOpenConversationRuntime();
  }

  function syncConversationActiveSession(activeSessionId: string | null | undefined): void {
    if (!currentConversation || !activeSessionId || currentConversation.active_session_id === activeSessionId) {
      return;
    }
    const previousSessionId = currentConversation.active_session_id;
    currentConversation = {
      ...currentConversation,
      active_session_id: activeSessionId,
      active_session_status: null,
      active_session_completion_reason: null,
    };
    patchConversationInList(
      currentConversation.conversation_id,
      {
        active_session_id: activeSessionId,
        active_session_status: null,
        active_session_completion_reason: null,
      },
      { touchUpdatedAt: true }
    );
    if (previousSessionId !== activeSessionId) {
      invalidateSessionInfo();
      if (headerInfoOpen) {
        void loadSessionInfo();
      } else {
        void refreshSessionContextUsage();
      }
    }
  }

  function setConversationTurnIndicator(
    conversationId: string | null | undefined,
    active: boolean,
    options: { touchLastMessageAt?: boolean } = {}
  ): void {
    if (!conversationId) return;
    patchConversationInList(
      conversationId,
      {
        has_active_turn: active,
        ...(options.touchLastMessageAt ? { last_message_at: new Date().toISOString() } : {}),
      },
      { touchUpdatedAt: false }
    );
  }

  function touchConversationViewCache(conversationId: string, entry: ConversationViewCacheEntry): void {
    conversationViewCache.delete(conversationId);
    conversationViewCache.set(conversationId, entry);
    while (conversationViewCache.size > CONVERSATION_VIEW_CACHE_LIMIT) {
      const oldestKey = conversationViewCache.keys().next().value;
      if (!oldestKey) break;
      conversationViewCache.delete(oldestKey);
    }
  }

  function currentTimelineView(): { state: TimelineViewportState; visibleStartIndex: number } {
    return timelineSurface?.captureState()
      ?? { state: { mode: 'following', anchor: null, scrollTop: 0 }, visibleStartIndex: 0 };
  }

  /**
   * Returning to this conversation through history (closing a document opened from it, Back) lands where it
   * was read, not at the newest message. SvelteKit keeps the snapshot on the history entry.
   */
  export const snapshot: Snapshot<{ scopeKey: string; state: TimelineViewportState } | null> = {
    capture: () => currentConversation && !navigation.selected
      ? { scopeKey: conversationTimelineScope(currentConversation.conversation_id).key, state: currentTimelineView().state }
      : null,
    restore: (value) => {
      if (value) timelineSurface?.restoreSavedState(value.scopeKey, value.state);
    },
  };

  function saveCurrentConversationView(): void {
    try {
      if (!currentConversation) return;
      timelineController?.persist();
      void timelineController?.reconcileAdmissions();
      if (conversationViewSaveTimer !== null && typeof window !== 'undefined') {
        window.clearTimeout(conversationViewSaveTimer);
        conversationViewSaveTimer = null;
      }
      const scopeKey = conversationTimelineScope(currentConversation.conversation_id).key;
      const { state: viewport, visibleStartIndex } = currentTimelineView();
      const viewportAnchor = viewport.anchor;
      timelineSurface?.rememberState(scopeKey, viewport);
      touchConversationViewCache(currentConversation.conversation_id, {
        conversation: { ...currentConversation },
        // Keep the live Chat v2 overlay when switching within this tab. A
        // snapshot only carries scheduler state, not an idle-checkpoint
        // compaction item, so discarding this overlay made the compaction card
        // and the optimistic user message disappear until canonical history
        // eventually caught up.
        queuedCount,
        queuedMessages: queuedMessages.map((message) => ({ ...message })),
        contextUsage,
        sessionInfo: sessionInfo ? { ...sessionInfo } : null,
        visibleStartIndex,
        scrollTop: viewport.scrollTop,
        userScrolledUp: viewport.mode === 'paused',
        viewportAnchor,
        // The cached runtime is reconciled immediately by snapshots and
        // runtime frames, but preserving it avoids a blank active turn while
        // the conversation is briefly viewed elsewhere in the same tab.
        turnInProgress,
        awaitingAssistantStart,
        activeTurnChatMode,
        fetchedAt: Date.now(),
      });
      persistConversationView(currentConversation.conversation_id);
    } catch (error) {
      console.warn('Failed to save conversation view cache', error);
    }
  }

  // Device (IndexedDB) copy of the in-memory view cache, used for instant
  // cold starts and offline reading. Live runtime overlays are settled so a
  // relaunch never shows a stale "streaming" turn; reconnect/sync refreshes.
  const PERSISTED_VIEW_HYDRATE_BUDGET_MS = 600;

  /**
   * Copy of a non-current (e.g. preloaded) view's state with live runtime
   * overlays settled, so a relaunch never restores a finished turn as live.
   */
  function persistConversationView(conversationId: string): void {
    const entry = conversationViewCache.get(conversationId);
    if (!entry || isReadOnly(entry.conversation)) return;
    try {
      const persisted: ConversationViewCacheEntry = JSON.parse(JSON.stringify({
        ...entry,
        turnInProgress: false,
        awaitingAssistantStart: false,
        userScrolledUp: false,
        viewportAnchor: null,
      }));
       void offlineCache.put('conversation-view', conversationId, persisted, pageDataOwner);
    } catch (error) {
      console.warn('Failed to persist conversation view', error);
    }
  }

  async function hydratePersistedConversationView(conversationId: string): Promise<boolean> {
    // Hydration is also used by background preloads. Only an accepted foreground
    // restore may bind the controller and replace the visible store/scroll owner.
    const acquired = acquireTimeline(conversationTimelineScope(conversationId));
    const controller = acquired.controller;
    try {
      await controller.hydrate();
      const persisted = await Promise.race([
        offlineCache.get<ConversationViewCacheEntry>('conversation-view', conversationId, pageDataOwner),
        new Promise<null>((resolve) => setTimeout(() => resolve(null), PERSISTED_VIEW_HYDRATE_BUDGET_MS)),
      ]);
      if (!controller.current) throw controller.ownerSignal.reason ?? new TimelineOwnershipError();
      if (
        !pageAlive
        || !persisted
        || conversationViewCache.has(conversationId)
        || persisted.conversation?.conversation_id !== conversationId
      ) return false;
      const { chatV2State: _legacy, ...metadata } = persisted as ConversationViewCacheEntry & { chatV2State?: unknown };
      normalizeCachedAvatarFields(metadata.conversation);
      touchConversationViewCache(conversationId, metadata);
      return true;
    } finally {
      acquired.release();
    }
  }

  // ---- Background preloading -------------------------------------------
  // Conversations with activity are brought up to date in the background
  // (cursor sync on the cached view, snapshot when uncached or reset) so
  // opening them paints current content without a loading/refresh state.
  const PRELOAD_IDLE_WARM_COUNT = 5;

  function sidebarConversation(conversationId: string): Conversation | null {
    return waitingConversations.find((item) => item.conversation_id === conversationId)
      ?? conversations.find((item) => item.conversation_id === conversationId)
      ?? agentDirectChats.find((item) => item.conversation.conversation_id === conversationId)?.conversation
      ?? null;
  }

  async function preloadConversationView(conversationId: string, signal: AbortSignal): Promise<void> {
    if (conversationId === currentConversation?.conversation_id) return;
    const listed = sidebarConversation(conversationId);
    if (!listed || isReadOnly(listed) || appContactBindingId(listed)) return;
    if (!conversationViewCache.has(conversationId)) {
      await hydratePersistedConversationView(conversationId);
    }
    const existing = conversationViewCache.get(conversationId) ?? null;
    const acquired = acquireTimeline(conversationTimelineScope(conversationId));
    const store = acquired.controller.store;
    try { await acquired.controller.load({ signal }); } finally { acquired.release(); }
    // The user may have opened it meanwhile; its own load path owns it now.
    if (signal.aborted || conversationId === currentConversation?.conversation_id) return;
    const latest = conversationViewCache.get(conversationId);
    if (latest && latest !== existing) return;
    const state = store.snapshot;
    const projection = deriveChatV2ViewProjection(state);
    touchConversationViewCache(conversationId, {
      conversation: { ...(sidebarConversation(conversationId) ?? listed) },
      queuedCount: existing?.queuedCount ?? 0,
      queuedMessages: existing?.queuedMessages ?? [],
      contextUsage: existing?.contextUsage ?? null,
      sessionInfo: existing?.sessionInfo ?? null,
      visibleStartIndex: existing?.userScrolledUp ? existing.visibleStartIndex : 0,
      scrollTop: existing?.userScrolledUp ? existing.scrollTop : 0,
      userScrolledUp: existing?.userScrolledUp ?? false,
      viewportAnchor: existing?.userScrolledUp ? existing.viewportAnchor : null,
      turnInProgress: projection.turnInProgress,
      awaitingAssistantStart: false,
      activeTurnChatMode: existing?.activeTurnChatMode ?? 'default',
      fetchedAt: Date.now(),
    });
    persistConversationView(conversationId);
  }

  let conversationPreloader = new ConversationPreloadScheduler(preloadConversationView);
  onDestroy(() => conversationPreloader.dispose());
  let idlePreloadWarmed = false;
  $effect(() => {
    if (idlePreloadWarmed || !initialConversationResolved || conversations.length === 0) return;
    idlePreloadWarmed = true;
    scheduleIdlePreloadWarmup();
  });

  /** Back in the foreground: bring chats with running turns up to date. */
  function preloadActiveConversations(): void {
    const currentId = currentConversation?.conversation_id;
    for (const item of conversations) {
      if (item.conversation_id !== currentId && item.has_active_turn) {
        requestActivityPreload(item.conversation_id, true);
      }
    }
  }

  function requestActivityPreload(conversationId: string, activeTurn: boolean): void {
    conversationPreloader.request(conversationId, { priority: 'activity', activeTurn });
  }

  /** After the page settles, warm the most recent conversations when idle. */
  function scheduleIdlePreloadWarmup(): void {
    if (typeof window === 'undefined') return;
    const run = () => {
      const currentId = currentConversation?.conversation_id;
      const candidates = conversations
        .filter((item) => item.conversation_id !== currentId && !isReadOnly(item))
        .filter((item) => {
          const cached = conversationViewCache.get(item.conversation_id);
          return !cached || Date.now() - cached.fetchedAt > 120_000;
        })
        .slice(0, PRELOAD_IDLE_WARM_COUNT);
      for (const item of candidates) {
        conversationPreloader.request(item.conversation_id, { priority: 'idle' });
      }
    };
    const idle = (window as Window & { requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number })
      .requestIdleCallback;
    if (idle) idle(run, { timeout: 5_000 });
    else window.setTimeout(run, 3_000);
  }

  function scheduleCurrentConversationViewSave(): void {
    if (typeof window === 'undefined') {
      saveCurrentConversationView();
      return;
    }
    if (conversationViewSaveTimer !== null) {
      window.clearTimeout(conversationViewSaveTimer);
    }
    conversationViewSaveTimer = window.setTimeout(() => {
      conversationViewSaveTimer = null;
      saveCurrentConversationView();
    }, 1000);
  }

  function restoreConversationView(conversationId: string): ConversationViewCacheEntry | null {
    const entry = conversationViewCache.get(conversationId);
    const canonical = peekTimeline(conversationTimelineScope(conversationId));
    if (!entry || !canonical?.cursor) return null;
    touchConversationViewCache(conversationId, entry);
    activeConversationId = conversationId;
    currentConversation = { ...entry.conversation };
    bindTimeline(conversationId);
    // Derive queue/turn-flag/active-turn-id projections through the same
    // projection path used for live snapshots and sync frames
    // (applyChatV2StateToTimeline -> deriveChatV2ViewProjection), instead of
    // re-assigning the cached scalar fields directly. This guarantees
    // currentActiveTurnId (and everything else the projection derives)
    // reflects conversationId's own just-restored state immediately -- never
    // a value left over from whatever conversation was open before the
    // switch, which cached scalar fields alone cannot guarantee if the two
    // ever drifted apart.
    applyChatV2StateToTimeline();
    contextUsage = entry.contextUsage;
    sessionInfo = entry.sessionInfo ? { ...entry.sessionInfo } : null;
    activeTurnChatMode = entry.activeTurnChatMode ?? 'default';
    // The cache entry only carries durable per-conversation view state. Any
    // transient open/send/modal state from whatever conversation was
    // previously active must not bleed into the restored conversation -- this
    // is the same guarantee clearConversationViewState() gives the full
    // (uncached) reload path. None of these are keyed by conversation, so they
    // are always reset on restore rather than restored from cache.
    lastGenerationPerformance = null;
    lastRecoverableMessage = '';
    lastRecoverableTurnId = null;
    suppressedRecoverableTurnId = null;
     editingTitle = false;
     navigation.reset();
    timelineSurface?.restoreWindow(entry);
    timelineInitialPositionSettled = false;
    initialLoadTimedOut = false;
    mergeConversationList([entry.conversation]);
    return entry;
  }

  function clearConversationViewState(): void {
    // Reset the canonical Chat v2 store immediately so the outgoing
    // conversation's content cannot flash into the incoming conversation.
    // Do not reset a timeline retained by another surface.
    chatV2Store = new ChatV2Store();
    timelineSurface?.reset();
    queuedCount = 0;
    queuedMessages = [];
    contextUsage = null;
    lastGenerationPerformance = null;
    sessionInfo = null;
    turnInProgress = false;
    awaitingAssistantStart = false;
    lastRecoverableMessage = '';
    lastRecoverableTurnId = null;
    suppressedRecoverableTurnId = null;
     editingTitle = false;
     navigation.reset();
    timelineInitialPositionSettled = false;
  }

  function beginTimelineViewportTransition(conversationId: string, generation: number): void {
    const scopeKey = conversationTimelineScope(conversationId).key;
    if (timelineSurface) timelineSurface.beginTransition(scopeKey, generation);
    else timelineViewportStates.begin(scopeKey, generation);
    timelineInitialPositionSettled = false;
  }

  async function settleTimelineViewportTransition(
    conversationId: string,
    generation: number,
  ): Promise<boolean> {
    // The view mounts with the opened conversation's rows when it was not shown before.
    await tick();
    return await timelineSurface?.settleTransition(
      conversationTimelineScope(conversationId).key,
      generation,
      () => !isStaleConversationLoad(generation) && currentConversation?.conversation_id === conversationId,
    ) ?? false;
  }

  function clearConversationTurnState(conversationId: string | null | undefined, lastMessageAt?: string | null): void {
    if (!conversationId) return;
    const patch: Partial<Conversation> = { has_active_turn: false };
    if (lastMessageAt !== undefined) {
      patch.last_message_at = lastMessageAt ?? undefined;
    }
    patchConversationInList(conversationId, patch, { touchLastMessageAt: lastMessageAt !== undefined });
    if (currentConversation?.conversation_id === conversationId) {
      turnInProgress = false;
      activeTurnChatMode = 'default';
    }
  }

  function sidebarConversationById(conversationId: string): Conversation | null {
    if (currentConversation?.conversation_id === conversationId) return currentConversation;
    return (
      waitingConversations.find((conversation) => conversation.conversation_id === conversationId)
      ?? conversations.find((conversation) => conversation.conversation_id === conversationId)
      ?? agentDirectChats.find((item) => item.conversation.conversation_id === conversationId)?.conversation
      ?? null
    );
  }

  function markConversationReadLocally(conversationId: string | null | undefined, readAt?: string | null): void {
    if (!conversationId || !hostAllowsObservation()) return;
    const conversation = sidebarConversationById(conversationId);
    const readFloor = conversationReadAcknowledgementAt(conversation, readAt);
    patchConversationInList(conversationId, {
      has_unread: false,
      ...(readFloor ? { last_read_at: readFloor } : {}),
    });
  }

  function conversationVersion(conversation: Conversation) {
    return {
      conversationId: conversation.conversation_id,
      version: conversation.last_message_at ?? conversation.updated_at ?? 'initial',
      readThrough: conversation.last_message_at ?? null,
    };
  }

  function acknowledgeOpenedConversation(conversationId: string): void {
    readConversationId = conversationId;
    const known = sidebarConversationById(conversationId);
    if (known) void observedConversationReads.opened(conversationVersion(known));
  }

  async function loadConversationPage(reset = false): Promise<void> {
    if (reset) {
      await loadSidebarProjection();
      return;
    }
    const initialKey = sidebarProjectionCacheKey();
    conversationListLoadCount += 1;
    conversationListLoading = true;
    try {
      const response = await api.conversations.list(reset ? null : conversationCursor, {
        contextTypes: selectedChannels.length > 0 ? selectedChannels : null,
        agentIds: selectedAgentIds.length > 0 ? selectedAgentIds : null,
        projectId: selectedProjectId || null,
        includeShared: includeSharedChats,
        status: selectedConversationStatus,
      });
      if (initialKey !== sidebarProjectionCacheKey()) return;
      mergeConversationList(response.items, { reset });
      conversationCursor = response.cursor;
      conversationsHasMore = response.has_more;
    } finally {
      conversationListLoadCount = Math.max(0, conversationListLoadCount - 1);
      conversationListLoading = conversationListLoadCount > 0;
    }
  }

  async function loadConversationTitleSearch(
    query: string,
    reset = true,
    expectedFilterKey = sidebarProjectionCacheKey(),
  ): Promise<void> {
    const normalizedQuery = query.trim();
    if (!normalizedQuery || conversationSearchSubmitted) return;
    const requestId = ++conversationTitleSearchRequestId;
    conversationTitleSearchLoading = true;
    conversationTitleSearchError = '';
    try {
      const response = await api.conversations.list(
        reset ? null : conversationTitleSearchCursor,
        {
          contextTypes: selectedChannels.length > 0 ? selectedChannels : null,
          agentIds: selectedAgentIds.length > 0 ? selectedAgentIds : null,
          projectId: selectedProjectId || null,
          includeShared: includeSharedChats,
          status: selectedConversationStatus,
          query: normalizedQuery,
        },
      );
      if (
        requestId !== conversationTitleSearchRequestId
        || normalizedQuery !== conversationSearch.trim()
        || conversationSearchSubmitted
        || expectedFilterKey !== sidebarProjectionCacheKey()
      ) return;
      if (reset) {
        conversationTitleSearchResults = response.items;
      } else {
        const merged = new Map<string, Conversation>();
        for (const conversation of [...conversationTitleSearchResults, ...response.items]) {
          merged.set(conversation.conversation_id, conversation);
        }
        conversationTitleSearchResults = Array.from(merged.values());
      }
      conversationTitleSearchCursor = response.cursor;
      conversationTitleSearchHasMore = response.has_more;
    } catch (caughtError) {
      if (
        requestId === conversationTitleSearchRequestId
        && normalizedQuery === conversationSearch.trim()
        && !conversationSearchSubmitted
        && expectedFilterKey === sidebarProjectionCacheKey()
      ) {
        if (reset) {
          conversationTitleSearchResults = [];
          conversationTitleSearchCursor = null;
          conversationTitleSearchHasMore = false;
        }
        conversationTitleSearchError = asApiError(caughtError).message;
      }
    } finally {
      if (requestId === conversationTitleSearchRequestId) {
        conversationTitleSearchLoading = false;
      }
    }
  }

  function sidebarProjectionCacheKey(): string {
    return JSON.stringify({
      owner: auth.getSnapshot().user?.email,
      channels: [...selectedChannels].sort(),
      agents: [...selectedAgentIds].sort(),
      project: selectedProjectId,
      includeShared: includeSharedChats,
      status: selectedConversationStatus,
    });
  }

  function currentSidebarProjectionFilter() {
    return {
      selectedChannels,
      selectedAgentIds,
      selectedConversationStatus,
      selectedProjectId,
    };
  }

  function rememberSidebarProjection(key = sidebarProjectionCacheKey()): void {
    // Independent Waiting completion must not cache old-scope sidebar rows
    // under a newly selected scope before that sidebar has loaded.
    if (sidebarSnapshotScope !== key) return;
    rememberSidebarProjectionSnapshot(
      sidebarProjectionCache,
      key,
      {
        agents,
        agent_direct_chats: agentDirectChats,
        waiting_conversations: waitingSnapshotScope === key ? waitingConversations : undefined,
        conversations: {
          items: conversations,
          cursor: conversationCursor,
          has_more: conversationsHasMore,
        },
        context_types: availableChannelTypes,
        sidebar_revision: sidebarRevisionAdmission.authoritativeRestCursor,
        sync_timestamp: lastSidebarSyncTimestamp,
        background_work: {
          items: backgroundWork.items,
          active_count: backgroundWork.active_count,
          truncated: backgroundWork.truncated,
          generated_at: backgroundWork.generated_at,
        },
        // Replaying this copy must not claim commands no complete read listed.
        background_work_changed: backgroundWork.commands_checked,
      },
      SIDEBAR_PROJECTION_CACHE_LIMIT,
    );
    // The device copy only serves cold start and offline, and the sidebar
    // changes many times a minute while agents work. Write a scope's first
    // copy right away, then only when the page is hidden or left.
    if (sidebarDeviceCopiesWritten.has(key)) {
      sidebarDeviceCopiesPending.add(key);
      return;
    }
    sidebarDeviceCopiesWritten.add(key);
    writeSidebarDeviceCopy(key);
  }

  const sidebarDeviceCopiesWritten = new Set<string>();
  const sidebarDeviceCopiesPending = new Set<string>();

  function writeSidebarDeviceCopy(key: string): void {
    const snapshot = sidebarProjectionCache.get(key);
    if (!snapshot) return;
    try {
      // Drop the revision so a stale copy can never advance revision
      // admission past the server.
      void offlineCache.put('sidebar', key, JSON.parse(JSON.stringify({
        ...snapshot,
        sidebar_revision: null,
      })), pageDataOwner);
    } catch {
      // Non-serializable or quota issue: device cache is best effort.
    }
  }

  function flushSidebarDeviceCopies(): void {
    for (const key of sidebarDeviceCopiesPending) writeSidebarDeviceCopy(key);
    sidebarDeviceCopiesPending.clear();
  }

  function updateWaitingCaches(
    conversationId: string, update: (row: Conversation) => Conversation | null,
  ): void {
    for (const [key, rows] of waitingSnapshotCache) {
      waitingSnapshotCache.set(key, updateSidebarRow(rows, conversationId, update));
    }
    for (const projection of sidebarProjectionCache.values()) {
      if (projection.waiting_conversations) {
        projection.waiting_conversations = updateSidebarRow(
          projection.waiting_conversations, conversationId, update,
        );
      }
    }
  }

  function applySidebarProjection(
    projection: SidebarProjection,
    options: { reset?: boolean; revisionAdmitted?: boolean } = {},
  ): boolean {
    if (!options.revisionAdmitted) {
      const admission = sidebarRevisionAdmission.admitProjection(projection.sidebar_revision);
      if (!admission.apply) return false;
    }
    const reset = options.reset ?? true;
    sidebarSnapshotScope = sidebarProjectionCacheKey();
    const protectedIds = sidebarRevisionAdmission.newerConversationIds(projection.sidebar_revision);
    const protectedDirectChats = agentDirectChats.filter(
      item => protectedIds.has(item.conversation.conversation_id)
        && conversationMatchesSidebarProjectionFilter(item.conversation, currentSidebarProjectionFilter()),
    );
    const incomingDirectChats = projection.agent_direct_chats.filter(
      item => !protectedIds.has(item.conversation.conversation_id),
    );
    sidebarNetworkProjectionApplied = true;
    if (reset || projection.agents.length > 0) agents = projection.agents;
    if (reset) {
      agentDirectChats = sortAgentDirectChats([...incomingDirectChats, ...protectedDirectChats]).map(knownDirectChat);
    } else if (projection.agent_direct_chats.length > 0) {
      mergeAgentDirectChats(incomingDirectChats);
    }
    if (reset || projection.context_types.length > 0) applyAvailableChannelTypes(projection.context_types);
    publishBackgroundWork(projection.background_work, {
      commandsComplete: projection.background_work_changed !== false,
    });
    mergeConversationList(overlaySidebarRows(
      projection.conversations.items, reset ? conversations.filter(
        item => conversationMatchesSidebarProjectionFilter(item, currentSidebarProjectionFilter()),
      ) : [], protectedIds,
    ), { reset });
    for (const removedId of projection.removed_conversation_ids ?? []) {
      if (!protectedIds.has(removedId)) removeConversationFromSidebar(removedId);
    }
    if (reset) {
      conversationCursor = projection.conversations.cursor;
      conversationsHasMore = projection.conversations.has_more;
    }
    sidebarProjectionLoaded = true;
    sidebarProjectionFailed = false;
    if (projection.sync_timestamp) {
      lastSidebarSyncTimestamp = projection.sync_timestamp;
      lastSidebarSyncAt = Date.now();
    }
    sidebarRevisionAdmission.recordProjection(
      projection.sidebar_revision,
      [
        ...projection.conversations.items.map((item) => item.conversation_id),
        ...projection.agent_direct_chats.map((item) => item.conversation.conversation_id),
        ...(projection.removed_conversation_ids ?? []),
      ],
    );
    return true;
  }

  // True once any live (memory/network) projection has been applied. A
  // device-cached sidebar is only a cold-start placeholder before that.
  let sidebarNetworkProjectionApplied = false;
  const SIDEBAR_DEVICE_HYDRATE_BUDGET_MS = 800;
  let sidebarDeviceHydration: Promise<boolean> | null = null;

  function normalizeCachedAvatarFields(row: {
    avatar_url?: string | null;
    agent_avatar_url?: string | null;
    project_avatar_url?: string | null;
  }): void {
    for (const field of ['avatar_url', 'agent_avatar_url', 'project_avatar_url'] as const) {
      const url = row[field];
      if (!url || !/^\/api\/v1\/images\/img_[a-z0-9_-]+(?=[?#]|$)/i.test(url)) continue;
      const hashAt = url.indexOf('#');
      const base = hashAt === -1 ? url : url.slice(0, hashAt);
      const queryAt = base.indexOf('?');
      if (queryAt !== -1 && new URLSearchParams(base.slice(queryAt + 1)).has('size')) continue;
      const separator = queryAt === -1 ? '?' : base.endsWith('?') || base.endsWith('&') ? '' : '&';
      row[field] = `${base}${separator}size=256${hashAt === -1 ? '' : url.slice(hashAt)}`;
    }
  }

  /**
   * Paint the device-cached sidebar on cold start. Independent of network
   * refresh epochs (reconnect/invalidation resyncs must not cancel it) and
   * applied only while nothing live has been shown. The copy carries no
   * revision or sync timestamp, so the next server load is a full reset and
   * revision admission is never advanced by stale data.
   */
  function hydrateSidebarFromDevice(): Promise<boolean> {
    if (sidebarDeviceHydration) return sidebarDeviceHydration;
    const key = sidebarProjectionCacheKey();
    const startedAt = performance.now();
    sidebarDeviceHydration = (async () => {
      const email = auth.getSnapshot().user?.email;
      if (email && !offlineCache.currentOwner) await offlineCache.setOwner(pageDataOwner);
      const persisted = await offlineCache.get<SidebarProjection>('sidebar', key, pageDataOwner);
      if (!persisted || key !== sidebarProjectionCacheKey()) return false;
      // The store keeps whichever evidence is newer, so the device copy can
      // still fill in work a newer but incomplete read did not list.
      publishBackgroundWork(persisted.background_work, {
        commandsComplete: persisted.background_work_changed !== false,
      });
      if (sidebarNetworkProjectionApplied) return false;
      for (const agent of persisted.agents ?? []) normalizeCachedAvatarFields(agent);
      for (const item of persisted.agent_direct_chats ?? []) {
        normalizeCachedAvatarFields(item.agent);
        normalizeCachedAvatarFields(item.conversation);
      }
      for (const row of persisted.conversations?.items ?? []) normalizeCachedAvatarFields(row);
      for (const row of persisted.waiting_conversations ?? []) normalizeCachedAvatarFields(row);
      const reset = true;
      agents = persisted.agents ?? [];
      agentDirectChats = (persisted.agent_direct_chats ?? []).map(knownDirectChat);
      applyAvailableChannelTypes(persisted.context_types ?? []);
      mergeConversationList(persisted.conversations?.items ?? [], { reset });
      if (!waitingSnapshotCache.has(key)) {
        waitingConversations = (persisted.waiting_conversations ?? []).map(withKnownRead);
      }
      conversationCursor = persisted.conversations?.cursor ?? null;
      conversationsHasMore = persisted.conversations?.has_more ?? false;
      sidebarProjectionLoaded = true;
      sidebarProjectionFailed = false;
      conversationListLoading = false;
      recordPerf({ kind: 'sidebar', path: 'device', ms: performance.now() - startedAt });
      return true;
    })().catch(() => false);
    return sidebarDeviceHydration;
  }

  function applyCachedSidebarProjection(key = sidebarProjectionCacheKey()): boolean {
    const cached = sidebarProjectionCache.get(key);
    if (!cached) return false;
    return applySidebarProjection(cached);
  }

  function applyAvailableChannelTypes(contextTypes: string[]): void {
    const types = new Set(contextTypes.map((contextType) => contextType.toLowerCase()));
    types.add(DOCUMENT_CHAT_CHANNEL);
    types.add(TASKS_CHANNEL);
    for (const selectedChannel of selectedChannels) {
      types.add(selectedChannel.toLowerCase());
    }
    availableChannelTypes = [...types].sort();
  }

  async function loadSidebarProjection(
    options: { recoveryAttempt?: boolean; manual?: boolean } = {},
  ): Promise<void> {
    if (isWorkspaceReplica()) return;
    sidebarRefreshLifecycle.sync();
    const scope = sidebarProjectionCacheKey();
    await Promise.all([
      sidebarReconciliation.request(scope, { full: true, urgent: true, manual: options.manual }),
      waitingReconciliation.request(scope, { urgent: true, manual: options.manual }),
    ]);
  }

  async function performWaitingRefresh(attempt: RefreshAttempt): Promise<void> {
    const key = attempt.scope;
    const recoverChangedScope = () => {
      void waitingReconciliation.request(sidebarProjectionCacheKey(), { urgent: true });
    };
    if (key !== sidebarProjectionCacheKey()) {
      recoverChangedScope();
      return;
    }
    if (waitingSnapshotScope !== key) {
      waitingSnapshotScope = key;
      waitingConversations = (waitingSnapshotCache.get(key)
        ?? sidebarProjectionCache.get(key)?.waiting_conversations ?? []).filter(
        item => conversationMatchesSidebarProjectionFilter(item, currentSidebarProjectionFilter()),
      ).map(withKnownRead);
      waitingLoadError = null;
    }
    const sequence = sidebarRevisionAdmission.pushSequence;
    try {
      const items = selectedConversationStatus === 'active'
        ? await api.conversations.waiting({
          contextTypes: selectedChannels.length > 0 ? [...selectedChannels] : null,
          agentIds: selectedAgentIds.length > 0 ? [...selectedAgentIds] : null,
          projectId: selectedProjectId || null,
        }, { signal: attempt.signal, activity: waitingActivity, scope: key }) : [];
      if (attempt.signal.aborted) return;
      if (key !== sidebarProjectionCacheKey()) {
        recoverChangedScope();
        return;
      }
      waitingConversations = reconcileWaitingSnapshot(
        mergeWaitingConversations(conversations, waitingConversations),
        overlaySidebarRows(items, waitingConversations, sidebarRevisionAdmission.pushedSince(sequence)),
      ).map(withKnownRead);
      waitingLoadError = null;
      waitingSnapshotCache.delete(key);
      waitingSnapshotCache.set(key, waitingConversations);
      if (waitingSnapshotCache.size > SIDEBAR_PROJECTION_CACHE_LIMIT) {
        waitingSnapshotCache.delete(waitingSnapshotCache.keys().next().value!);
      }
      rememberSidebarProjection();
    } catch (error) {
      if (attempt.signal.aborted) return;
      if (key !== sidebarProjectionCacheKey()) {
        recoverChangedScope();
        return;
      }
      waitingLoadError = asApiError(error).message;
      throw error;
    }
  }

  async function performSidebarLoad(
    options: { recoveryAttempt?: boolean; signal: AbortSignal },
  ): Promise<void> {
    const requestEpoch = ++sidebarProjectionRefreshEpoch;
    conversationListLoadCount += 1;
    const initialKey = sidebarProjectionCacheKey();
    const hadCachedProjection = applyCachedSidebarProjection(initialKey);
    conversationListLoading = conversationListLoadCount > 1 || !hadCachedProjection;
    const loadStartedAt = performance.now();
    if (hadCachedProjection) {
      recordPerf({ kind: 'sidebar', path: 'memory', ms: 0 });
    } else if (!sidebarNetworkProjectionApplied) {
      // Cold start: show the device-cached sidebar while the network loads.
      void hydrateSidebarFromDevice();
    }
    const load = () => api.conversations.sidebar(null, {
      contextTypes: selectedChannels.length > 0 ? selectedChannels : null,
      agentIds: selectedAgentIds.length > 0 ? selectedAgentIds : null,
      projectId: selectedProjectId || null,
      includeShared: includeSharedChats,
      status: selectedConversationStatus,
    }, { signal: options.signal, invalidationOwner: 'refresh' });
    try {
      const response = await load();
      if (options.signal.aborted) return;
      recordPerf({ kind: 'sidebar', path: 'network', ms: performance.now() - loadStartedAt });
      if (!shouldApplySidebarProjectionRefresh({
        requestEpoch,
        currentEpoch: sidebarProjectionRefreshEpoch,
      })) {
        ensureSidebarRecoveryIfBehind('superseded-sidebar-load', options);
        return;
      }
      if (initialKey !== sidebarProjectionCacheKey()) {
        scheduleSidebarReconciliation('changed-sidebar-filter');
        return;
      }
      const admission = sidebarRevisionAdmission.admitProjection(response.sidebar_revision);
      if (!admission.apply) {
        ensureSidebarRecoveryIfBehind('rejected-sidebar-load', options);
        return;
      }
      agents = response.agents;
      if (restoreSelectedAgent()) {
        scheduleSidebarReconciliation('changed-restored-sidebar-filter');
        return;
      }
      if (applySidebarProjection(response, { revisionAdmitted: true })) {
        rememberSidebarProjection();
      }
    } catch (caughtError) {
      if (options.signal.aborted || initialKey !== sidebarProjectionCacheKey()) return;
      if (!shouldApplySidebarProjectionRefresh({
        requestEpoch,
        currentEpoch: sidebarProjectionRefreshEpoch,
      })) return;
      sidebarProjectionFailed = true;
      ensureSidebarRecoveryIfBehind('failed-sidebar-load', options);
      throw caughtError;
    } finally {
      conversationListLoadCount = Math.max(0, conversationListLoadCount - 1);
      conversationListLoading = conversationListLoadCount > 0;
    }
  }

  function restoreSelectedAgent(): boolean {
    const previous = selectedAgentIds.join('\0');
    if (typeof window === 'undefined') return false;
    const stored = window.localStorage.getItem(CHAT_STORAGE_KEYS.selectedAgent);
    const validAgentIds = new Set(
      agents
        .filter((agent) => agent.status === 'active' && agent.agent_type === 'primary')
        .map((agent) => agent.agent_id)
    );
    selectedAgentIds = parseStoredMultiFilter(stored).filter((agentId) => validAgentIds.has(agentId));
    return selectedAgentIds.join('\0') !== previous;
  }

  function persistSelectedAgent(): void {
    if (typeof window === 'undefined') return;
    if (selectedAgentIds.length === 0) {
      window.localStorage.removeItem(CHAT_STORAGE_KEYS.selectedAgent);
      return;
    }
    window.localStorage.setItem(CHAT_STORAGE_KEYS.selectedAgent, JSON.stringify(selectedAgentIds));
  }

  function clearSelectedAgentFilter(): boolean {
    const hadFilter = selectedAgentIds.length > 0
      || (typeof window !== 'undefined' && window.localStorage.getItem(CHAT_STORAGE_KEYS.selectedAgent) !== null);
    selectedAgentIds = [];
    if (typeof window !== 'undefined') {
      window.localStorage.removeItem(CHAT_STORAGE_KEYS.selectedAgent);
    }
    return hadFilter;
  }

  async function clearSelectedAgentFilterForDirectChat(): Promise<void> {
    if (!clearSelectedAgentFilter()) return;
    resetConversationSearchResults();
    await loadConversationPage(true);
  }

  function conversationIdFromRoute(): string {
    return routeConversationId;
  }

  function conversationUrl(conversationId: string, extraParams?: URLSearchParams | Record<string, string>): string {
    return buildConversationUrl(conversationId, selectedConversationStatus, extraParams);
  }

  async function replaceConversationStatusUrl(status: ConversationStatusFilter): Promise<void> {
    if (typeof window === 'undefined') return;
    const url = new URL(page.url);
    setConversationStatusSearchParam(url.searchParams, status);
    await goto(`${url.pathname}${url.search}${url.hash}`, {
      replaceState: true,
      noScroll: true,
      keepFocus: true,
    });
  }

  function syncServiceWorkerActiveConversation(active = true): void {
    if (typeof navigator === 'undefined' || !navigator.serviceWorker?.controller) return;
    const conversationId = switchingConversationId ?? currentConversation?.conversation_id ?? conversationIdFromRoute();
    const focused = typeof document !== 'undefined'
      && document.visibilityState === 'visible'
      && document.hasFocus();
    const shouldMarkActive = active && Boolean(conversationId) && (focused || conversationModeOpen);
    navigator.serviceWorker.controller.postMessage({
      type: 'ACTIVE_CONVERSATION',
      conversation_id: shouldMarkActive ? conversationId : null,
      active: shouldMarkActive,
    });
  }

  function markConversationObservedByServiceWorker(
    conversationId: string,
    observedAt: string | null | undefined,
  ): void {
    if (!observedAt || typeof navigator === 'undefined' || !navigator.serviceWorker?.controller) return;
    navigator.serviceWorker.controller.postMessage({
      type: 'CONVERSATION_OBSERVED',
      conversation_id: conversationId,
      observed_at: observedAt,
    });
  }

  function isMobileViewport(): boolean {
    return typeof window !== 'undefined' && window.innerWidth < 1024;
  }

  function beginInitialLoadTimeout(): void {
    if (initialLoadTimeoutTimer !== null) {
      window.clearTimeout(initialLoadTimeoutTimer);
    }
    initialLoadTimedOut = false;
    initialLoadTimeoutTimer = window.setTimeout(() => {
      if (initializing || (conversationIdFromRoute() && !currentConversation && !error)) {
        initialLoadTimedOut = true;
      }
    }, CHAT_INITIAL_LOAD_TIMEOUT_MS);
  }

  function stopInitialLoadTimeout(): void {
    if (initialLoadTimeoutTimer !== null) {
      window.clearTimeout(initialLoadTimeoutTimer);
      initialLoadTimeoutTimer = null;
    }
    initialLoadTimedOut = false;
  }

  function conversationTitle(conversation: Conversation): string {
    if (isAgentDirectConversation(conversation)) {
      return agentLabel(conversationAgentForDisplay(conversation));
    }
    return conversation.title?.trim() || 'Untitled conversation';
  }

    function beginConversationLoad(routeConversationId?: string): number {
      if (routeConversationId) {
        initialTimelineLoad?.abort();
        timelineSurface?.cancelBackfill();
        conversationLoadRequestId = nextConversationLoadId(conversationLoadRequestId);
       canonicalTimelineAuthority = beginCanonicalTimelineAuthority(
         routeConversationId,
         conversationLoadRequestId,
       );
     }
     return conversationLoadRequestId;
   }

   function setCanonicalTimelineAuthority(
     conversationId: string,
     requestId: number,
     status: 'loading' | 'ready' | 'error',
   ): void {
     if (isStaleConversationLoad(requestId) || activeConversationId !== conversationId) return;
     canonicalTimelineAuthority = transitionCanonicalTimelineAuthority(
       canonicalTimelineAuthority,
       conversationId,
       requestId,
       status,
     );
   }

   function canonicalTimelineIsReady(conversationId: string): boolean {
     return canonicalTimelineAuthorityIsReady(
       canonicalTimelineAuthority,
       conversationId,
       conversationLoadRequestId,
     );
   }

  function isStaleConversationLoad(requestId: number): boolean {
    return !pageAlive || timelineController?.current === false
      || !isCurrentConversationLoad(requestId, conversationLoadRequestId);
  }

  let conversationSwitchRequestId = 0;

  function beginConversationSwitch(conversationId: string, visible: boolean): number {
    conversationSwitchRequestId = nextConversationLoadId(conversationSwitchRequestId);
    switchingConversationId = visible ? conversationId : null;
    conversationSwitchStartedAt = visible ? Date.now() : 0;
    backendConversationState = null;
    scheduleConversationSwitchTimeout(conversationSwitchRequestId);
    return conversationSwitchRequestId;
  }

  function resetConversationSwitch(): void {
    conversationSwitchRequestId = nextConversationLoadId(conversationSwitchRequestId);
    clearConversationSwitch();
  }

  function finishConversationSwitch(conversationId: string, switchRequestId: number): void {
    if (
      isCurrentConversationLoad(switchRequestId, conversationSwitchRequestId)
      && switchingConversationId === conversationId
    ) {
      clearConversationSwitch();
    }
  }

  function clearConversationSwitchTimeout(): void {
    if (conversationSwitchTimeoutTimer !== null) {
      window.clearTimeout(conversationSwitchTimeoutTimer);
      conversationSwitchTimeoutTimer = null;
    }
  }

  function clearConversationSwitch(): void {
    clearConversationSwitchTimeout();
    switchingConversationId = null;
    conversationSwitchStartedAt = 0;
  }

  function expireStaleConversationSwitch(now = Date.now()): boolean {
    const expiredConversationId = switchingConversationId;
    if (!expiredConversationId) return false;
    if (!isConversationSwitchStale({ startedAt: conversationSwitchStartedAt, now })) {
      const elapsedMs = now - conversationSwitchStartedAt;
      scheduleConversationSwitchTimeout(
        conversationSwitchRequestId,
        Math.max(1, CONVERSATION_SWITCH_TIMEOUT_MS - elapsedMs)
      );
      return false;
    }
    try {
      if (currentConversation?.conversation_id !== expiredConversationId) {
        currentConversation = null;
        activeConversationId = '';
        clearConversationViewState();
        conversationSubloadsLoading = false;
        cachedConversationRefreshing = false;
        error = 'Conversation switch is taking longer than expected. Retry or reload if it does not recover.';
        syncServiceWorkerActiveConversation(false);
      }
    } finally {
      clearConversationSwitch();
    }
    return true;
  }

  function scheduleConversationSwitchTimeout(
    switchRequestId: number,
    delayMs = CONVERSATION_SWITCH_TIMEOUT_MS
  ): void {
    clearConversationSwitchTimeout();
    if (!switchingConversationId) return;
    conversationSwitchTimeoutTimer = window.setTimeout(() => {
      conversationSwitchTimeoutTimer = null;
      if (isCurrentConversationLoad(switchRequestId, conversationSwitchRequestId)) {
        expireStaleConversationSwitch();
      }
    }, delayMs);
  }

  function conversationAgent(conversation: Conversation): Agent | undefined {
    if (conversation.remote_agent) return remoteAgent(conversation.remote_agent);
    return agents.find((agent) => agent.agent_id === conversation.agent_id);
  }

  function conversationAgentForDisplay(conversation: Conversation): Agent {
    return conversationAgent(conversation)
      ?? agentPlaceholder(conversation.agent_id || 'agent', undefined, conversation.user_email);
  }

  async function refreshCurrentConversationMetadata(): Promise<void> {
    if (!currentConversation) return;
    const updated = await api.conversations.detail(currentConversation.conversation_id, { includeState: false });
    currentConversation = updated;
    patchConversationInList(updated.conversation_id, updated);
  }

  async function terminateManagedConversation(): Promise<void> {
    if (!currentConversation || managedActionBusy) return;
    const id = currentConversation.conversation_id;
    managedActionBusy = 'close';
    managedActionError = '';
    try {
      const result = await performManagedAction(currentConversation, 'close');
      if (result) {
        patchConversationInList(id, result.conversation);
        if (currentConversation?.conversation_id === id) currentConversation = result.conversation;
      }
    } catch (error) {
      if (currentConversation?.conversation_id === id) managedActionError = asApiError(error).message;
    } finally {
      if (currentConversation?.conversation_id === id) managedActionBusy = null;
    }
  }

  async function stopManagedConversation(): Promise<void> {
    if (!currentConversation || managedActionBusy) return;
    managedActionBusy = 'stop';
    managedActionError = '';
    try {
      const response = await api.conversations.managedAction(
        currentConversation.conversation_id,
        'stop',
        { reason: 'Stopped by user from managed conversation UI' },
      );
      applyManagedActionResponse(response);
      addToast(response.status === 'idle' ? 'No active managed turn to stop.' : 'Managed turn stopped.', 'success');
      await refreshCurrentConversationMetadata();
    } catch (caughtError) {
      managedActionError = asApiError(caughtError).message;
      addToast(managedActionError, 'error', 4_000, 'Unable to stop managed turn');
    } finally {
      managedActionBusy = null;
    }
  }

  async function sendManagedInstruction(): Promise<void> {
    if (!currentConversation || managedActionBusy) return;
    const message = managedInstruction.trim();
    if (!message) {
      managedActionError = 'Message is required.';
      return;
    }
    if (managedConversationActive(currentConversation)) {
      managedActionError = 'Stop the current managed turn before sending a new message.';
      return;
    }
    managedActionBusy = 'send';
    managedActionError = '';
    try {
      const response = await api.conversations.managedAction(
        currentConversation.conversation_id,
        'send',
        { message, wait: false },
      );
      applyManagedActionResponse(response);
      managedInstruction = '';
      managedInstructionOpen = false;
      addToast('Instruction sent to managed conversation.', 'success');
      await refreshCurrentConversationMetadata();
    } catch (caughtError) {
      managedActionError = asApiError(caughtError).message;
      addToast(managedActionError, 'error', 4_000, 'Unable to send instruction');
    } finally {
      managedActionBusy = null;
    }
  }

  async function takeControlOfManagedConversation(): Promise<void> {
    if (!currentConversation || managedActionBusy) return;
    if (managedConversationActive(currentConversation)) {
      managedActionError = 'Stop the current managed turn before taking control.';
      return;
    }
    const confirmed = await confirmAction({
      title: 'Take control of managed conversation?',
      message: 'The managed conversation will be closed read-only and forked into a normal conversation you can continue directly.',
      confirmLabel: 'Take control'
    });
    if (!confirmed || !currentConversation) return;

    managedActionBusy = 'take-control';
    managedActionError = '';
    try {
      const response = await api.conversations.managedAction(
        currentConversation.conversation_id,
        'take-control',
      );
      applyManagedActionResponse(response);
      const followUpConversationId = typeof response.result?.conversation_id === 'string'
        ? response.result.conversation_id
        : response.managed_agent?.follow_up_conversation_id;
      addToast('Managed conversation forked for direct control.', 'success');
      await refreshCurrentConversationMetadata();
      if (followUpConversationId) {
        await goto(conversationUrl(followUpConversationId));
      }
    } catch (caughtError) {
      managedActionError = asApiError(caughtError).message;
      addToast(managedActionError, 'error', 4_000, 'Unable to take control');
    } finally {
      managedActionBusy = null;
    }
  }

  function agentLabel(agent: Agent | undefined): string {
    return agent?.display_name ?? agent?.name ?? agent?.agent_id ?? 'Agent';
  }

  function searchResultAgent(result: ConversationSearchMatch): Agent | undefined {
    return agents.find((agent) => agent.agent_id === result.agent_id);
  }

  function searchResultConversationTitle(result: ConversationSearchMatch): string {
    return result.conversation_title?.trim() || result.title?.trim() || 'Untitled conversation';
  }

  function searchResultSnippet(result: ConversationSearchMatch): string {
    return searchMatchSnippet(result.top_match);
  }

  function searchMatchSnippet(match: ConversationSearchMatch['top_match']): string {
    return cleanSearchSnippet(match.snippet);
  }

  function searchMatchScore(match: ConversationSearchMatch['top_match']): string {
    return `${Math.round(Math.max(0, Math.min(1, match.score)) * 100)}%`;
  }

  function searchMatchTime(match: ConversationSearchMatch['top_match']): string | null {
    if (!match.ts) return null;
    const value = Date.parse(match.ts);
    if (!Number.isFinite(value)) return null;
    return new Intl.DateTimeFormat(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit'
    }).format(value);
  }

  function clearConversationSearch(): void {
    conversationSearch = '';
    conversationSearchSubmitted = '';
    conversationSearchError = '';
    conversationSearchResults = [];
    expandedSearchSessionIds = [];
  }

  function resetConversationSearchResults(): void {
    conversationSearchSubmitted = '';
    conversationSearchError = '';
    conversationSearchResults = [];
    expandedSearchSessionIds = [];
  }

  function toggleSearchResultExpanded(sessionId: string): void {
    expandedSearchSessionIds = expandedSearchSessionIds.includes(sessionId)
      ? expandedSearchSessionIds.filter((item) => item !== sessionId)
      : [...expandedSearchSessionIds, sessionId];
  }

  function searchResultExpanded(sessionId: string): boolean {
    return expandedSearchSessionIds.includes(sessionId);
  }

  async function refreshSearchHealth(): Promise<void> {
    try {
      const health = await api.search.health();
      searchEnabled = health.enabled;
    } catch {
      searchEnabled = false;
    }
  }

  async function submitConversationSearch(): Promise<void> {
    const q = conversationSearch.trim();
    conversationSearchSubmitted = q;
    conversationSearchError = '';
    conversationSearchResults = [];
    expandedSearchSessionIds = [];
    if (!q || !searchEnabled) return;
    conversationSearchLoading = true;
    try {
      const response = await api.search.conversations({
        q,
        filters: {
          agent_ids: selectedAgentIds.length > 0 ? selectedAgentIds : null,
          status: selectedConversationStatus,
          context_types: selectedChannels.length > 0 ? selectedChannels : null,
        },
        kinds: ['reasoning', 'intention', 'summary'],
        limit: 25
      });
      conversationSearchResults = response.matches;
    } catch (err) {
      conversationSearchError = err instanceof Error ? err.message : 'Search failed';
      addToast(conversationSearchError, 'error');
    } finally {
      conversationSearchLoading = false;
    }
  }

  async function openConversationSearchResult(
    result: ConversationSearchMatch,
    match: ConversationSearchMatch['top_match'] | null = result.top_match
  ): Promise<void> {
    const q = conversationSearchSubmitted || conversationSearch.trim();
    const params = new URLSearchParams();
    if (q) {
      params.set('search', q);
      params.set('searchSession', result.intaris_session_id);
      if (match?.ref_id) params.set('searchRef', match.ref_id);
    }
    closeMobileList();
    await goto(conversationUrl(result.conversation_id, params));
  }

  onMount(() => commentWorkspace.setRevealer(source => timelineSurface?.revealCommentSource(source) ?? Promise.resolve(false)));
  // Find in chat also searches the conversation's whole history when search is available.
  async function searchConversationHistory(query: string) {
    const conversationId = currentConversation?.conversation_id;
    return searchEnabled && conversationId
      ? api.search.conversation(conversationId, { q: query, kinds: ['reasoning', 'intention', 'summary'], limit: 50 })
      : { matches: [] };
  }

  function openCurrentConversationInSeparateWindow(): void {
    if (!currentConversation || typeof window === 'undefined') return;
    if (openNativeConversationWindow(currentConversation.conversation_id)) return;
    const width = Math.min(980, Math.max(720, Math.round(window.screen.availWidth * 0.62)));
    const height = Math.min(1100, Math.max(760, Math.round(window.screen.availHeight * 0.86)));
    const left = Math.max(0, Math.round(window.screenX + (window.outerWidth - width) / 2));
    const top = Math.max(0, Math.round(window.screenY + (window.outerHeight - height) / 2));
    const features = [
      'popup=yes',
      'noopener',
      'noreferrer',
      `width=${width}`,
      `height=${height}`,
      `left=${left}`,
      `top=${top}`,
      'menubar=no',
      'toolbar=no',
      'location=no',
      'status=no',
      'scrollbars=yes',
      'resizable=yes'
    ].join(',');
    const params = new URLSearchParams({ window: '1' });
    const child = window.open(conversationUrl(currentConversation.conversation_id, params), `cognis-chat-${currentConversation.conversation_id}`, features);
    if (!child) {
      addToast('This device does not support separate chat windows.', 'info', 3_000);
    }
  }

  async function toggleConversationStar(conversation: Conversation): Promise<void> {
    if (starringConversationId) return;
    const conversationId = conversation.conversation_id;
    const previousConversation = { ...conversation };
    const previousStarredAt = conversation.starred_at ?? null;
    const nextStarredAt = previousStarredAt ? null : new Date().toISOString();
    starringConversationId = conversationId;
    patchConversationInList(conversationId, { starred_at: nextStarredAt });
    try {
      const updated = await api.conversations.update(conversationId, { starred_at: nextStarredAt });
      mergeConversationList([updated]);
      if (currentConversation?.conversation_id === conversationId) {
        currentConversation = updated;
      }
      if (selectedConversationStatus === 'starred' && !updated.starred_at) {
        conversations = conversations.filter((item) => item.conversation_id !== conversationId);
        rememberSidebarProjection();
      }
    } catch (caughtError) {
      if (selectedConversationStatus === 'starred' && previousStarredAt) {
        mergeConversationList([{ ...previousConversation, starred_at: previousStarredAt }]);
      } else {
        patchConversationInList(conversationId, { starred_at: previousStarredAt });
      }
      addToast(asApiError(caughtError).message, 'error', 4_000, 'Unable to update star');
    } finally {
      starringConversationId = null;
    }
  }

  // Display name of the current conversation's agent for composer placeholders
  // and any other in-page prompts. Falls back to "Cognis" only while the
  // conversation and agent list have not been resolved yet.
  const currentAgentDisplayName = $derived.by(() => {
    if (!currentConversation) return 'Cognis';
    return agentLabel(conversationAgentForDisplay(currentConversation));
  });

  const persistentChatMode = $derived.by(() => {
    const value = currentConversation?.context?.platform_data?.chat_mode;
    return value === 'plan' || value === 'build' ? value : 'default';
  });

  function conversationChatMode(conversation: Conversation): 'default' | 'plan' | 'build' {
    const explicitMode = conversation.context?.platform_data?.chat_mode
      ?? conversation.context?.platform_data?.chatMode
      ?? conversation.context?.platform_data?.mode;
    let fallbackMode: unknown = explicitMode;
    if (fallbackMode !== 'plan' && fallbackMode !== 'build') {
      const execution = conversationAgent(conversation)?.execution;
      const agentDefaultMode = execution && typeof execution === 'object'
        ? (execution.default_chat_mode ?? execution.defaultChatMode ?? execution.chat_mode)
        : null;
      fallbackMode = agentDefaultMode;
    }
    return conversationTurnModeTone(conversation, fallbackMode);
  }

  function conversationDotClass(conversation: Conversation): string {
    return conversationAttentionDotClass(conversationAttentionTone(conversation));
  }

  function conversationAttentionDescription(conversation: Conversation): string {
    return conversationAttentionLabel(conversationAttentionTone(conversation));
  }

  function syncActiveSessionAttention(conversationId: string | null | undefined, sessionList: Session[]): void {
    if (!conversationId) return;
    const conversation = conversations.find((candidate) => candidate.conversation_id === conversationId)
      ?? agentDirectChats.find((item) => item.conversation.conversation_id === conversationId)?.conversation
      ?? (currentConversation?.conversation_id === conversationId ? currentConversation : null);
    if (!conversation?.active_session_id) return;
    const activeSession = sessionList.find((session) => session.session_id === conversation.active_session_id);
    if (!activeSession) return;
    patchConversationInList(conversationId, {
      active_session_status: activeSession.status,
      active_session_completion_reason: activeSession.completion_reason,
    });
  }

  function patchConversationPendingNotificationType(
    conversationId: string | null | undefined,
    notificationType: string,
    present: boolean
  ): void {
    if (!conversationId) return;
    const conversation = conversations.find((candidate) => candidate.conversation_id === conversationId)
      ?? agentDirectChats.find((item) => item.conversation.conversation_id === conversationId)?.conversation
      ?? (currentConversation?.conversation_id === conversationId ? currentConversation : null);
    if (!conversation) {
      if (present) {
        patchConversationInList(
          conversationId,
          { pending_notification_types: [notificationType] },
          { pendingNotificationSource: 'server' },
        );
      }
      return;
    }
    const currentTypes = conversation.pending_notification_types ?? [];
    const nextTypes = present
      ? Array.from(new Set([...currentTypes, notificationType]))
      : currentTypes.filter((type) => type !== notificationType);
    patchConversationInList(
      conversationId,
      { pending_notification_types: nextTypes },
      { pendingNotificationSource: 'server' },
    );
  }

  function refreshConversationPendingNotificationTypes(conversationId: string | null | undefined): void {
    if (!conversationId) return;
    const requestEpoch = beginPendingNotificationRefresh(conversationId);
    void api.notifications
      .list(conversationId)
      .then((notifications) => {
        if (!shouldApplyPendingNotificationRefresh({
          requestEpoch,
          currentEpoch: pendingNotificationEpochByConversation.get(conversationId),
        })) {
          return;
        }
        patchConversationInList(
          conversationId,
          { pending_notification_types: pendingNotificationTypesFromNotifications(notifications) },
          { pendingNotificationSource: 'refetch' },
        );
      })
      .catch(() => {});
  }

  function notificationTypeForEvent(eventType: string): string | null {
    if (eventType === 'workflow_gate' || eventType === 'workflow_gate_resolved') return 'gate';
    if (eventType === 'workflow_step_question' || eventType === 'workflow_step_question_resolved') return 'step_question';
    if (eventType === 'auth_challenge' || eventType === 'auth_challenge_resolved') return 'auth_challenge';
    if (eventType === 'credential_request' || eventType === 'credential_request_resolved') return 'credential_request';
    if (eventType === 'escalation' || eventType === 'escalation_resolved') return 'escalation';
    return null;
  }

  async function refreshSidebarData(): Promise<void> {
    await loadSidebarProjection();
  }

  async function resyncSidebarData(
    reason: string,
    options: { force?: boolean; recoveryAttempt?: boolean } = {},
  ): Promise<void> {
    scheduleSidebarReconciliation(reason, options);
  }

  async function performSidebarResync(
    reason: string,
    options: { force?: boolean; recoveryAttempt?: boolean; signal: AbortSignal },
  ): Promise<void> {
    if (
      !options.force &&
      shouldDebounceSidebarResync({
        lastSuccessfulSyncAt: lastSidebarSyncAt,
        now: Date.now(),
      })
    ) {
      return;
    }
    const filters = {
      contextTypes: selectedChannels.length > 0 ? selectedChannels : null,
      agentIds: selectedAgentIds.length > 0 ? selectedAgentIds : null,
      projectId: selectedProjectId || null,
      includeShared: includeSharedChats,
      status: selectedConversationStatus,
    };
    const filterKey = sidebarProjectionCacheKey();
    const requestEpoch = ++sidebarProjectionRefreshEpoch;
    try {
      const isDeltaRequest = Boolean(lastSidebarSyncTimestamp);
      const response = isDeltaRequest
        ? await api.conversations.sidebar(null, filters, {
            changedSince: lastSidebarSyncTimestamp,
            sidebarRevision: sidebarRevisionAdmission.authoritativeRestCursor,
            signal: options.signal,
            invalidationOwner: 'refresh',
          })
        : await api.conversations.sidebar(null, filters, { signal: options.signal, invalidationOwner: 'refresh' });
      if (options.signal.aborted) return;
      if (!shouldApplySidebarProjectionRefresh({
        requestEpoch,
        currentEpoch: sidebarProjectionRefreshEpoch,
      })) {
        ensureSidebarRecoveryIfBehind('superseded-sidebar-resync', options);
        return;
      }
      if (filterKey !== sidebarProjectionCacheKey()) {
        scheduleSidebarReconciliation('changed-sidebar-resync-filter');
        return;
      }
      if (response.full_resync_required) {
        void sidebarReconciliation.request(filterKey, { full: true });
        return;
      }
      const applied = applySidebarProjection(response, {
        reset: response.is_delta === undefined ? !isDeltaRequest : !response.is_delta,
      });
      if (!applied) ensureSidebarRecoveryIfBehind('rejected-sidebar-resync', options);
      if (applied) rememberSidebarProjection();
    } catch (error) {
      if (options.signal.aborted || filterKey !== sidebarProjectionCacheKey()) return;
      if (!shouldApplySidebarProjectionRefresh({
        requestEpoch,
        currentEpoch: sidebarProjectionRefreshEpoch,
      })) {
        ensureSidebarRecoveryIfBehind('superseded-failed-sidebar-resync', options);
        return;
      }
      console.debug('Sidebar resync failed', { reason, error });
      sidebarProjectionFailed = true;
      throw error;
    }
  }

  function ensureSidebarRecoveryIfBehind(
    reason: string,
    options: { recoveryAttempt?: boolean } = {},
  ): void {
    if (!options.recoveryAttempt && sidebarRevisionAdmission.needsReconciliation) {
      scheduleSidebarReconciliation(reason);
    }
  }

  function scheduleSidebarReconciliation(reason: string, options: { force?: boolean } = {}): void {
    sidebarRefreshLifecycle.sync();
    // User-driven filter changes must not wait for the realtime spacing.
    const changed = reason.startsWith('changed-');
    const scope = sidebarProjectionCacheKey();
    void sidebarReconciliation.request(scope, {
      full: changed || options.force, urgent: changed || options.force,
    });
    void waitingReconciliation.request(scope, { urgent: changed || options.force });
  }

  async function forceRefreshConversationHistory(): Promise<void> {
    if (conversationListRefreshing) return;
    conversationListRefreshing = true;
    resetConversationSearchResults();
    try {
      await loadSidebarProjection({ manual: true });
    } finally {
      conversationListRefreshing = false;
    }
  }

  function clearControllerRecovery(): void {
    if (controllerRecoveryTimer !== null && typeof window !== 'undefined') {
      window.clearTimeout(controllerRecoveryTimer);
    }
    controllerRecoveryTimer = null;
    controllerRecoveryAttempts = 0;
    controllerRecoveryConversationId = null;
    controllerRecoveryPending = false;
    criticalEventStoreError = '';
  }

  function markControllerUnavailable(caughtError: unknown, conversationId?: string): boolean {
    const apiError = asApiError(caughtError);
    const isEventStoreFailure = apiError.code.startsWith('event_store_');
    if (apiError.status !== 503 && !isEventStoreFailure) return false;
    if (isEventStoreFailure) {
      criticalEventStoreError = apiError.message;
    }
    controllerRecoveryConversationId = conversationId
      ?? currentConversation?.conversation_id
      ?? conversationIdFromRoute()
      ?? null;
    controllerRecoveryPending = true;
    scheduleControllerRecovery();
    return true;
  }

  function scheduleControllerRecovery(): void {
    if (
      typeof window === 'undefined'
      || controllerRecoveryTimer !== null
      || !controllerRecoveryConversationId
      || document.hidden
      || !shouldContinueControllerRecovery(controllerRecoveryAttempts)
    ) {
      return;
    }
    const conversationId = controllerRecoveryConversationId;
    const delayMs = nextControllerRecoveryDelayMs(controllerRecoveryAttempts);
    controllerRecoveryAttempts += 1;
    controllerRecoveryTimer = window.setTimeout(() => {
      controllerRecoveryTimer = null;
      void (async () => {
        await retryControllerRecovery(conversationId);
        if (
          controllerRecoveryPending
          && (sessionsError || historyError || criticalEventStoreError)
        ) {
          scheduleControllerRecovery();
        } else {
          clearControllerRecovery();
        }
      })();
    }, delayMs);
  }

  async function retryControllerRecovery(conversationId: string): Promise<void> {
    if (currentConversation?.conversation_id !== conversationId) {
      await openConversation(conversationId);
      return;
    }
    await retryConversationSubloads();
  }

  async function retryControllerRecoveryNow(): Promise<void> {
    const conversationId = controllerRecoveryConversationId ?? conversationIdFromRoute();
    if (!conversationId) return;
    controllerRecoveryAttempts = 0;
    await retryControllerRecovery(conversationId);
    if (sessionsError || historyError || criticalEventStoreError) {
      scheduleControllerRecovery();
    } else {
      clearControllerRecovery();
    }
  }

  function resumeControllerRecoveryIfPending(): void {
    if (controllerRecoveryPending) {
      scheduleControllerRecovery();
    }
  }

  function channelTypes(): string[] {
    return availableChannelTypes;
  }

  function selectedChannelFilterLabel(): string {
    if (selectedChannels.length === 0) return 'All channels';
    const labels = selectedChannels.map(channelDisplayLabel);
    if (labels.length <= 2) return labels.join(' + ');
    return `${labels.slice(0, 2).join(' + ')} +${labels.length - 2}`;
  }

  function activePrimaryAgents(): Agent[] {
    return agents.filter((agent) => !agent.is_contact_only && agent.status === 'active' && agent.agent_type === 'primary');
  }

  function selectedAgentFilterLabel(): string {
    if (selectedAgentIds.length === 0) return 'All agents';
    const selectedAgents = activePrimaryAgents().filter((agent) => selectedAgentIds.includes(agent.agent_id));
    const labels = selectedAgents.map((agent) => agent.display_name ?? agent.name ?? agent.agent_id);
    const fallbackCount = selectedAgentIds.length - labels.length;
    for (let index = 0; index < fallbackCount; index += 1) labels.push('Unknown agent');
    if (labels.length <= 2) return labels.join(' + ');
    return `${labels.slice(0, 2).join(' + ')} +${labels.length - 2}`;
  }

  async function persistSelectedChannels(): Promise<void> {
    if (typeof window === 'undefined') return;
    window.localStorage.setItem(CHAT_STORAGE_KEYS.selectedChannel, JSON.stringify(selectedChannels));
    resetConversationSearchResults();
    await loadConversationPage(true);
  }

  function restoreSelectedChannel(): void {
    if (typeof window === 'undefined') return;
    const stored = window.localStorage.getItem(CHAT_STORAGE_KEYS.selectedChannel);
    selectedChannels = initialSelectedChannels(stored, page.url.searchParams.get('status'));
    // Store the migrated selection (a retired Task chat entry becomes Tasks); a
    // legacy ?status=task link changes only this view, not the saved choice.
    if (stored !== null) {
      window.localStorage.setItem(
        CHAT_STORAGE_KEYS.selectedChannel,
        JSON.stringify(initialSelectedChannels(stored, null)),
      );
    }
  }

  async function toggleSelectedChannel(channel: string): Promise<void> {
    selectedChannels = selectedChannels.includes(channel)
      ? selectedChannels.filter((item) => item !== channel)
      : [...selectedChannels, channel];
    await persistSelectedChannels();
  }

  async function toggleSelectedAgent(agentId: string): Promise<void> {
    selectedAgentIds = selectedAgentIds.includes(agentId)
      ? selectedAgentIds.filter((item) => item !== agentId)
      : [...selectedAgentIds, agentId];
    await handleAgentFilterChange();
  }

  function savedChatSidebarState(): { collapsed: boolean; width: number } {
    if (typeof window === 'undefined') return { collapsed: false, width: CHAT_SIDEBAR_DEFAULT_WIDTH };
    const collapsed = window.localStorage.getItem(CHAT_STORAGE_KEYS.sidebarCollapsed) === '1';
    const storedWidth = Number(window.localStorage.getItem(CHAT_STORAGE_KEYS.sidebarWidth));
    if (!Number.isFinite(storedWidth)) return { collapsed, width: CHAT_SIDEBAR_DEFAULT_WIDTH };
    if (storedWidth === CHAT_SIDEBAR_LEGACY_DEFAULT_WIDTH) {
      window.localStorage.setItem(CHAT_STORAGE_KEYS.sidebarWidth, String(CHAT_SIDEBAR_DEFAULT_WIDTH));
      return { collapsed, width: CHAT_SIDEBAR_DEFAULT_WIDTH };
    }
    return { collapsed, width: Math.max(CHAT_SIDEBAR_MIN_WIDTH, Math.min(CHAT_SIDEBAR_MAX_WIDTH, storedWidth)) };
  }

  function setChatSidebarWidth(nextWidth: number): void {
    chatSidebarWidth = Math.max(CHAT_SIDEBAR_MIN_WIDTH, Math.min(CHAT_SIDEBAR_MAX_WIDTH, nextWidth));
    window.localStorage.setItem(CHAT_STORAGE_KEYS.sidebarWidth, String(chatSidebarWidth));
  }

  function startChatSidebarResize(event: PointerEvent): void {
    const startX = event.clientX;
    const startWidth = chatSidebarWidth;
    const move = (next: PointerEvent) => setChatSidebarWidth(startWidth + next.clientX - startX);
    const stop = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', stop);
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', stop);
  }

  function resizeChatSidebarWithKeyboard(event: KeyboardEvent): void {
    const step = event.shiftKey ? 40 : 10;
    if (event.key === 'ArrowLeft') setChatSidebarWidth(chatSidebarWidth - step);
    else if (event.key === 'ArrowRight') setChatSidebarWidth(chatSidebarWidth + step);
    else if (event.key === 'Home') setChatSidebarWidth(CHAT_SIDEBAR_MIN_WIDTH);
    else if (event.key === 'End') setChatSidebarWidth(CHAT_SIDEBAR_MAX_WIDTH);
    else return;
    event.preventDefault();
  }

  function toggleChatSidebar(): void {
    if (isWindowMode) return;
    chatSidebarCollapsed = !chatSidebarCollapsed;
    if (!chatSidebarCollapsed) refreshOpenedConversationList();
    if (typeof window !== 'undefined') {
      window.localStorage.setItem(CHAT_STORAGE_KEYS.sidebarCollapsed, chatSidebarCollapsed ? '1' : '0');
    }
  }

  function openMobileList(): void {
    if (isWindowMode) return;
    mobileDrawerPreviouslyFocused = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    conversationFiltersOpen = false;
    mobileListOpen = true;
    refreshOpenedConversationList();
  }

  function refreshOpenedConversationList(): void {
    sidebarRefreshLifecycle.sync();
    void sidebarReconciliation.request(sidebarProjectionCacheKey(), { maxAgeMs: 30_000 });
  }

  // Edge-swipe handlers for the chat detail viewport. The gestures
  // cascade so users can stack drawers without lifting their finger:
  //   * Left swipe with nothing open → open the conversation list.
  //   * Left swipe with the list open → open the global nav menu on
  //     top of the list.
  //   * Right swipe with the global nav open → no-op here; the layout
  //     closes the nav (its right-edge handler is enabled via the
  //     shared `mobileNavOpenStore`).
  //   * Right swipe with the list open → close the list.
  //   * Right swipe with nothing open → no-op (we used to toggle the
  //     conversation info panel, but the user wants right-edge to
  //     mean "close" exclusively).
  // Desktop (>=lg) bypasses both handlers because the conversation
  // list is permanently visible there.
  function handleChatLeftEdgeSwipe(): void {
    if (isWindowMode) return;
    if (!isMobileViewport()) return;
    if (get(mobileNavOpenStore)) return; // already at the top of the stack
    if (mobileListOpen) {
      requestOpenMobileNav();
      return;
    }
    openMobileList();
  }

  function handleChatRightEdgeSwipe(): void {
    if (isWindowMode) return;
    if (!isMobileViewport()) return;
    if (get(mobileNavOpenStore)) return; // layout handler closes the nav
    if (mobileListOpen) {
      closeMobileList();
    }
  }

  function closeMobileList(): void {
    mobileListOpen = false;
    mobileDrawerPreviouslyFocused?.focus();
    mobileDrawerPreviouslyFocused = null;
  }

  /**
   * Intaris stores session intention either as a plain string or as a
   * JSON object with at least `{intention, title?}`. The backend ships
   * it through to the UI verbatim, which showed up as raw JSON in the
   * Info panel. Pick the most useful display form:
   *   - string: use it directly
   *   - object with `intention`: use that field (drop surrounding
   *     structure)
   *   - fallback: pretty-print the JSON so at least it's readable
   */
  function extractIntentionDisplay(raw: unknown): { title: string | null; intention: string | null } {
    if (raw == null) return { title: null, intention: null };
    if (typeof raw !== 'string') {
      if (typeof raw === 'object') {
        const obj = raw as Record<string, unknown>;
        const intention = typeof obj.intention === 'string' ? obj.intention : null;
        const title = typeof obj.title === 'string' ? obj.title : null;
        return { title, intention };
      }
      return { title: null, intention: String(raw) };
    }
    const trimmed = raw.trim();
    if (!trimmed) return { title: null, intention: null };
    if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
      try {
        const parsed = JSON.parse(trimmed);
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          const intention = typeof parsed.intention === 'string' ? parsed.intention : null;
          const title = typeof parsed.title === 'string' ? parsed.title : null;
          if (intention || title) {
            return { title, intention };
          }
          return { title: null, intention: JSON.stringify(parsed, null, 2) };
        }
      } catch {
        // fall through to raw display
      }
    }
    return { title: null, intention: trimmed };
  }

  async function loadSessionInfo(): Promise<void> {
    const conversationId = currentConversation?.conversation_id;
    const sid = currentConversation?.active_session_id;
    if (!conversationId || !sid) {
      invalidateSessionInfo();
      return;
    }
    const cached = getSessionInfo(conversationId, sid);
    if (cached) {
      sessionInfo = latestRuntimeSelection?.sessionId === sid
        ? mergeRuntimeSelection(cached, latestRuntimeSelection.selection)
        : cached;
      applyCachedSessionDiagnostics(sid, cached);
    }
    const requestId = nextSessionInfoRequestId();
    sessionInfoLoading = true;
    try {
      const detail = await api.sessions.intarisDetail(sid);
      if (isStaleSessionInfoLoad(requestId, conversationId, sid)) {
        return;
      }
      let nextSessionInfo = mergeSessionInfo(
        sessionInfo?.intaris_session_id === sid ? sessionInfo : null,
        sessionInfoFromDetail(detail),
      );
      if (detail.runtime_selection) {
        latestRuntimeSelection = {
          sessionId: sid,
          selection: newestRuntimeSelection(
            latestRuntimeSelection?.sessionId === sid
              ? latestRuntimeSelection.selection
              : null,
            detail.runtime_selection
          )
        };
      }
      if (latestRuntimeSelection?.sessionId === sid) {
        nextSessionInfo = mergeRuntimeSelection(nextSessionInfo, latestRuntimeSelection.selection);
      }
      setSessionInfo(conversationId, sid, nextSessionInfo);
      sessionInfo = nextSessionInfo;
      applyContextUsageSnapshot(nextSessionInfo.context_usage, sid);
      applyLastGenerationSnapshot(nextSessionInfo.last_generation, sid);
    } catch {
      // Retain the last rendered session details when a refresh fails.
    } finally {
      if (!isStaleSessionInfoLoad(requestId, conversationId, sid)) {
        sessionInfoLoading = false;
      }
    }
  }

  async function refreshSessionContextUsage(): Promise<void> {
    const conversationId = currentConversation?.conversation_id;
    const sid = currentConversation?.active_session_id;
    if (!conversationId || !sid) {
      contextUsage = null;
      return;
    }
    const requestId = nextSessionInfoRequestId();
    try {
      const detail = await api.sessions.intarisDetail(sid);
      if (isStaleSessionInfoLoad(requestId, conversationId, sid)) {
        return;
      }
      applyContextUsageSnapshot(detail.context_usage);
      applyLastGenerationSnapshot(detail.last_generation);
      if (sessionInfo?.intaris_session_id === sid) {
        sessionInfo = mergeSessionInfo(sessionInfo, sessionInfoFromDetail(detail));
        setSessionInfo(conversationId, sid, sessionInfo);
      }
    } catch {
      // Context diagnostics are opportunistic; the Info panel can still load details on demand.
    }
  }

  async function reloadConversationSubloads(
    conversationId: string,
    requestId: number,
    options: {
      reloadSessions?: boolean;
      reloadHistory?: boolean;
      preserveScroll?: boolean;
      detailAlreadyLoaded?: boolean;
      initialSnapshot?: Promise<PromiseSettledResult<{ snapshot: ChatSnapshot | null }>>;
    } = {},
  ): Promise<void> {
    const reloadSessions = options.reloadSessions ?? true;
    const reloadHistory = options.reloadHistory ?? true;
    // The reader's place survives the reload: captured right before the snapshot applies, never before the fetch.
    const wantsPreserveScroll = options.preserveScroll === true;
    const refresh = timelineSurface?.beginRefresh();
    const [conversationResult, chatV2SnapshotResult] = await Promise.all([
      settleWithTimeout(
        reloadSessions && !options.detailAlreadyLoaded
          ? api.conversations.detail(conversationId, { includeState: false })
          : Promise.resolve(null),
        CONVERSATION_SUBLOAD_TIMEOUT_MS,
        'Conversation detail',
      ),
      options.initialSnapshot ?? settleWithTimeout(
        reloadHistory
          ? bindTimeline(conversationId).load({ signal: timelineLoadAbort.signal }).then(snapshot => ({ snapshot }))
          : Promise.resolve(null),
        CONVERSATION_SUBLOAD_TIMEOUT_MS,
        'Chat snapshot',
      ),
    ]);

    if (isStaleConversationLoad(requestId)) {
      return;
    }

    sessionsError = '';
    historyError = '';

    const previousConversation = currentConversation;
    const previousActiveSessionId = previousConversation?.active_session_id ?? null;
    let nextActiveSessionId = previousActiveSessionId;

    const conversationDetail = conversationResult.status === 'fulfilled' ? conversationResult.value : null;
    const conversationFailure = reloadSessions && conversationResult.status === 'rejected'
      ? conversationResult.reason
      : null;
    if (reloadSessions && conversationDetail) {
      currentConversation = conversationDetail;
      patchConversationInList(conversationDetail.conversation_id, conversationDetail);
      if (conversationDetail.active_session_id) {
        nextActiveSessionId = conversationDetail.active_session_id;
      }
    }

    const timelineLoaded = chatV2SnapshotResult.status === 'fulfilled' && chatV2SnapshotResult.value !== null;
    const chatV2Snapshot = chatV2SnapshotResult.status === 'fulfilled'
      ? chatV2SnapshotResult.value?.snapshot
      : null;
    if (reloadHistory && !timelineLoaded) {
      const failure = chatV2SnapshotResult.status === 'rejected'
        ? chatV2SnapshotResult.reason
        : new Error('Chat v2 snapshot unavailable');
      const failureMessage = asApiError(failure).message;
      historyError = failureMessage;
      if (markControllerUnavailable(failure)) {
        return;
      }
      if (!chatV2OwnsActiveConversation(conversationId) || chatV2Store.visibleItems.length === 0) {
        applyChatV2StateToTimeline();
        queuedMessages = [];
        queuedCount = 0;
        awaitingAssistantStart = false;
        turnInProgress = false;
        currentActiveTurnId = null;
      }
      reportError(failure);
      if (!isConnectivityError(failure)) addToast(failureMessage, 'error');
      return;
    }
    let chatV2SnapshotApplied = false;
    if (reloadHistory && chatV2Snapshot) {
      refresh?.capture(wantsPreserveScroll);
      chatV2SnapshotApplied = applyChatV2Snapshot(chatV2Snapshot, {
        routeGeneration: requestId,
      });
      if (chatV2SnapshotApplied) {
        void conversationController(conversationId)?.send.resume();
        nextActiveSessionId = chatV2Snapshot.conversation.active_session_id ?? nextActiveSessionId;
        setConversationTurnIndicator(currentConversation?.conversation_id, turnInProgress);
      } else {
        scheduleChatV2CanonicalRecovery(conversationId);
      }
    } else if (reloadHistory && timelineLoaded) {
      chatV2SnapshotApplied = true;
      applyChatV2StateToTimeline();
      canonicalTimelineAuthority = acceptCanonicalTimelineBase(canonicalTimelineAuthority, conversationId, requestId);
    }

    if (conversationFailure) {
      const nextError = asApiError(conversationFailure).message;
      sessionsError = nextError;
      if (!markControllerUnavailable(conversationFailure)) {
        reportError(conversationFailure);
      }
    }

    if (reloadHistory && chatV2Snapshot && chatV2SnapshotApplied) {
      criticalEventStoreError = '';
      refresh?.applied();
      syncConversationActiveSession(nextActiveSessionId);
      if (!headerInfoOpen) {
        void refreshSessionContextUsage();
      }
      if (currentConversation) {
        saveCurrentConversationView();
      }
    }
    if (reloadHistory) {
      cachedConversationRefreshing = false;
    }

    refresh?.settle();
  }

  async function retryConversationSubloads(): Promise<void> {
    if (!currentConversation) return;
    const requestId = beginConversationLoad();
    const conversationId = currentConversation.conversation_id;
    error = '';
    const retryScope = getConversationRetryScope({
      sessionsError,
      historyError,
    });
    if (retryScope.history) {
      setCanonicalTimelineAuthority(conversationId, requestId, 'loading');
    }
    conversationSubloadsLoading = true;
    try {
      const reload = () => reloadConversationSubloads(
        conversationId,
        requestId,
        {
          reloadSessions: retryScope.sessions,
          reloadHistory: retryScope.history,
        },
      );
      await (
        retryScope.history
          ? chatV2CanonicalRecoveryCoalescer.run(conversationId, reload)
          : reload()
      );
      if (retryScope.history && !isStaleConversationLoad(requestId)) {
        if (historyError) {
          setCanonicalTimelineAuthority(conversationId, requestId, 'error');
        } else {
          settleCanonicalTimeline(conversationId, requestId);
        }
      }
    } catch (caughtError) {
      if (retryScope.history && !isStaleConversationLoad(requestId)) {
        historyError = asApiError(caughtError).message;
        setCanonicalTimelineAuthority(conversationId, requestId, 'error');
      }
      throw caughtError;
    } finally {
      if (!isStaleConversationLoad(requestId)) {
        conversationSubloadsLoading = false;
      }
    }
  }

  function appendLocalSystemMessage(text: string): void {
    // Chat v2 owns the canonical timeline; local-only notices are surfaced as
    // a transient toast instead of being injected into the timeline store.
    addToast(text, 'warning');
  }

  function hasActiveTurnTimelineItem(): boolean {
    const lastItem = renderableVisibleItems[renderableVisibleItems.length - 1];
    return Boolean(lastItem && isInlineLiveTimelineItem(lastItem));
  }

  function hasAnyActiveTurnTimelineItem(): boolean {
    return renderableVisibleItems.some((item) => (
      isInlineLiveTimelineItem(item) || isActiveDelegationItem(item)
    ));
  }

  // Project readers get no live socket fan-out for another member's chat, so
  // refresh the durable snapshot while a shared read-only conversation is open.
  const SHARED_READER_REFRESH_MS = 8_000;
  $effect(() => {
    const conversationId = currentConversation?.is_readonly_for_caller
      ? currentConversation.conversation_id
      : null;
    // Hidden tabs do not poll; the visibility handler refreshes on return.
    if (!conversationId || !browserVisible || typeof window === 'undefined') return;
    const timer = window.setInterval(() => {
      if (currentConversation?.conversation_id === conversationId) {
        void refreshConversationView('shared-reader-poll');
      }
    }, SHARED_READER_REFRESH_MS);
    return () => window.clearInterval(timer);
  });

  // The stale-runtime guard runs only while a turn or timeline item is active in a visible tab;
  // an idle chat runs no timer. Settled work re-arms the refresh attempt budget.
  const staleRuntimeWork = $derived(Boolean(currentConversation) && (turnInProgress || hasAnyActiveTurnTimelineItem()));
  $effect(() => {
    if (!staleRuntimeWork) { staleRuntimeRefreshAttempts = 0; return; }
    if (!browserVisible) return;
    const timer = window.setInterval(checkStaleRuntime, 5000);
    return () => window.clearInterval(timer);
  });

  function checkStaleRuntime(): void {
    if (!currentConversation || document.hidden) return;
    const lastRuntimeAt = Math.max(lastRuntimeSnapshotAt, lastConversationViewRefreshAt);
    if (!shouldRefreshForStaleRuntime({
      turnInProgress,
      hasActiveTimelineItem: true,
      lastRuntimeAt,
      now: Date.now(),
      staleMs: STALE_RUNTIME_REFRESH_MS,
    })) return;
    // Normal cadence for the first attempts, then a slow backoff: a
    // persistently "active" item after several refreshes is usually a
    // leaked non-terminal timeline item that refreshing cannot fix, and a
    // tight refresh loop keeps disrupting the user's scroll position. The
    // backoff never stops entirely — with a silently broken WebSocket the
    // periodic canonical sync is the only way a really-completed turn ever
    // settles in the UI. Keep this recovery scoped to Chat v2; a full
    // conversation refresh also rebuilds an unchanged Activity Overview.
    if (!shouldAttemptStaleRuntimeRefresh({
      attempts: staleRuntimeRefreshAttempts,
      lastAttemptAt: lastStaleRuntimeRefreshAttemptAt,
      now: Date.now(),
      intervalMs: STALE_RUNTIME_REFRESH_MS,
    })) return;
    staleRuntimeRefreshAttempts += 1;
    lastStaleRuntimeRefreshAttemptAt = Date.now();
    void recoverChatV2Canonical(currentConversation.conversation_id);
  }

  async function refreshConversationView(reason: string, options: { reloadHistory?: boolean } = {}): Promise<void> {
    if (switchingConversation) {
      expireStaleConversationSwitch();
    }
    if (!currentConversation || document.hidden || initializing || switchingConversation) {
      return;
    }
    // Debounce opportunistic refreshes (focus/visibility/online/stale-*): each
    // one replaces the timeline from a fresh snapshot and restores scroll,
    // which is disruptive while the user is reading or scrolling. Gap-driven
    // refreshes (websocket-reconnect-gap) are never debounced.
    if (
      shouldDebounceConversationViewRefresh({
        reason,
        lastRefreshAt: lastConversationViewRefreshAt,
        now: Date.now(),
      })
    ) {
      return;
    }
    if (viewRefreshInFlight) {
      await viewRefreshInFlight;
      return;
    }

    const requestId = beginConversationLoad();
    conversationSubloadsLoading = true;
    viewRefreshInFlight = (async () => {
      wsClient.connect();
      await chatV2CanonicalRecoveryCoalescer.run(
        currentConversation.conversation_id,
         () => reloadConversationSubloads(currentConversation!.conversation_id, requestId, {
           reloadSessions: true,
           reloadHistory: options.reloadHistory ?? true,
           preserveScroll: true,
         }),
      );

      if (!isStaleConversationLoad(requestId) && (historyError || sessionsError)) {
        appendLocalSystemMessage(`Chat refresh failed (${reason}). History may be stale.`);
      }
    })();
    try {
      await viewRefreshInFlight;
    } finally {
      viewRefreshInFlight = null;
      if (!isStaleConversationLoad(requestId)) {
        conversationSubloadsLoading = false;
      }
    }
  }

  async function reconcileActiveConversation(): Promise<void> {
    await refreshConversationView('foreground');
  }

  function scheduleForegroundReconcile(delayMs = 150): void {
    if (typeof window === 'undefined') return;
    if (foregroundSyncTimer !== null) {
      window.clearTimeout(foregroundSyncTimer);
    }
    foregroundSyncTimer = window.setTimeout(() => {
      foregroundSyncTimer = null;
      void refreshConversationView('foreground');
    }, delayMs);
  }

  async function openConversation(conversationId: string): Promise<void> {
    const opening = openConversationView(conversationId);
    const requestId = conversationLoadRequestId;
    try {
      await opening;
    } catch (caught) {
      if (!pageAlive || requestId !== conversationLoadRequestId
        || conversationId !== conversationIdFromRoute()) return;
      if (caught instanceof TimelineOwnershipError) {
        requireTimelineIdentity(caught);
      } else if (!(caught instanceof DOMException && caught.name === 'AbortError')) {
        error = asApiError(caught).message;
        initializing = false;
        initialConversationResolved = true;
        conversationSubloadsLoading = false;
        cachedConversationRefreshing = false;
        stopInitialLoadTimeout();
        resetConversationSwitch();
      }
    }
  }

  async function openConversationView(conversationId: string): Promise<void> {
    if (timelineIdentityRequired) {
      // Navigation still supersedes explicit verification while the identity
      // panel owns rendering; do not revive an obsolete route after it settles.
      ++conversationLoadRequestId;
      initialTimelineLoad?.abort();
      timelineOwnerRecovery?.abort();
      return;
    }
    if (!conversationId) {
      initializing = false;
      resetConversationSwitch();
      initialConversationResolved = true;
      return;
    }

    let reversedSwitchGeneration: number | null = null;
    if (switchingConversationId && switchingConversationId !== conversationId) {
      const routeGeneration = beginConversationLoad(conversationId);
      beginTimelineViewportTransition(conversationId, routeGeneration);
      resetConversationSwitch();
      reversedSwitchGeneration = routeGeneration;
    }

    if (
      conversationId === activeConversationId
      && currentConversation
      && canonicalTimelineIsReady(conversationId)
      && !historyError
      && !sessionsError
      && !chatV2CanonicalRecoveryCoalescer.has(conversationId)
    ) {
      if (
        reversedSwitchGeneration !== null
        && !await settleTimelineViewportTransition(conversationId, reversedSwitchGeneration)
      ) return;
      initializing = false;
      resetConversationSwitch();
      initialConversationResolved = true;
      return;
    }

    if (conversationId === activeConversationId && currentConversation) {
      if (appContactBindingId(currentConversation)) {
        initializing = false;
        initialConversationResolved = true;
        stopInitialLoadTimeout();
        resetConversationSwitch();
        return;
      }
      const requestId = conversationLoadRequestId;
      setCanonicalTimelineAuthority(conversationId, requestId, 'loading');
      historyError = '';
      cachedRefreshStarted = true;
      cachedConversationRefreshing = true;
      try {
        await recoverChatV2Canonical(conversationId, requestId);
      } catch (caughtError) {
        if (!isStaleConversationLoad(requestId)) {
          historyError = asApiError(caughtError).message;
          setCanonicalTimelineAuthority(conversationId, requestId, 'error');
        }
      } finally {
        if (!isStaleConversationLoad(requestId)) {
          cachedConversationRefreshing = false;
          await settleTimelineViewportTransition(conversationId, requestId);
          resetConversationSwitch();
        }
      }
      return;
    }

    const requestId = beginConversationLoad(conversationId);
    const clientPerformance = createClientPerformanceTiming(
      performance.now(),
      () => performance.now(),
      (metric, durationMs) => {
        void chatV2Api.clientPerformance(metric, durationMs);
      }
    );
    const previousConversationId = activeConversationId;
    if (previousConversationId && previousConversationId !== conversationId) {
      // A genuine switch away from `previousConversationId` starts here.
      // Any pending-notification consumer (refreshEscalations,
      // refreshPendingDirectQuestion, refreshPendingNotifications) still
      // in flight for it must be treated as stale immediately, even before
      // this switch resolves and even if nothing else ever refreshes or
      // pushes state for that conversation again (A→B→A).
      observePendingNotificationServerPush(previousConversationId);
    }
    if (
      previousConversationId
      && currentConversation?.conversation_id === previousConversationId
      && !conversationMatchesSidebarProjectionFilter(
        currentConversation,
        currentSidebarProjectionFilter()
      )
    ) {
      // A deep-linked managed conversation is intentionally made visible while
      // open, even when it falls outside the current sidebar filter. Restore
      // the filtered projection as soon as the user leaves it.
      removeConversationFromSidebar(previousConversationId);
    }
    if (
      controllerRecoveryConversationId !== null
      && controllerRecoveryConversationId !== conversationId
    ) {
      clearControllerRecovery();
    }
    const isInitialLoad = !initialConversationResolved && !currentConversation;
    const switchRequestId = beginConversationSwitch(conversationId, !isInitialLoad);
    conversationPreloader.setExcluded(conversationId);
    saveCurrentConversationView();
    beginTimelineViewportTransition(conversationId, requestId);

    showAgentProfile = null;
    error = '';
    historyError = '';
    sessionsError = '';
    cachedConversationRefreshing = false;
    invalidateSessionInfo();
    mobileListOpen = false;

    // A cached view is restored for every conversation kind, including
    // agent-direct: it paints the previously-seen timeline/state immediately
    // (see restoreConversationView()), which is the primary win for slow
    // repeat switching into long agent-direct conversations. Any transient
    // open/send/modal state from the previously active conversation that is
    // not part of the cache entry is reset inside restoreConversationView()
    // itself, so cached restore cannot leak conversation A's ephemeral state
    // into conversation B.
    if (!conversationViewCache.has(conversationId)) {
      // Cold start / PWA relaunch: paint the device-cached view first.
      try {
        await hydratePersistedConversationView(conversationId);
      } catch (caught) {
        if (timelineIdentityRequired || isStaleConversationLoad(requestId)) return;
        throw caught;
      }
      if (isStaleConversationLoad(requestId)) return;
    }
    const cachedView = restoreConversationView(conversationId);
    if (cachedView) {
      if (appContactBindingId(cachedView.conversation)) {
        activeConversationId = conversationId;
        currentConversation = cachedView.conversation;
        timelineInitialPositionSettled = true;
        initializing = false;
        initialConversationResolved = true;
        stopInitialLoadTimeout();
        resetConversationSwitch();
        return;
      }
      // Keep an empty cached view in its loading state until canonical history
      // has confirmed whether this is genuinely a new conversation.
      cachedRefreshStarted = false;
      cachedConversationRefreshing = true;
      if (isAgentDirectConversation(cachedView.conversation)) {
        await clearSelectedAgentFilterForDirectChat();
        if (isStaleConversationLoad(requestId)) {
          return;
        }
      }
      initializing = false;
      initialConversationResolved = true;
      stopInitialLoadTimeout();
      error = '';
      historyError = '';
      sessionsError = '';
      mobileListOpen = false;
      await tick();
      if (isStaleConversationLoad(requestId)) {
        return;
      }
      if (await settleTimelineViewportTransition(conversationId, requestId)) {
        finishConversationSwitch(conversationId, switchRequestId);
      }
      clientPerformance.cachedRestore();
      // Shown now, sent once canonical history is current again.
      void conversationController(conversationId)?.send.show();
      markConversationReadLocally(conversationId);
       acknowledgeOpenedConversation(conversationId);
       conversationSubloadsLoading = true;
       setCanonicalTimelineAuthority(conversationId, requestId, 'loading');
       // A restored, non-empty canonical timeline with a sync cursor only
       // needs a cursor delta; empty views still hydrate from a snapshot.
       const trustedBase = Boolean(
         chatV2Store.snapshot.conversationId === conversationId
         && chatV2Store.snapshot.cursor
         && chatV2Store.visibleItems.length > 0
       );
       const switchStartedAt = performance.now();
       let refreshPath = 'error';
       cachedRefreshStarted = true;
       const canonicalTimelineRefresh = startCachedTimelineRefresh(
         async () => {
            const appliedBefore = canonicalTimelineApplyRevision;
             await recoverChatV2Canonical(conversationId, requestId);
             refreshPath = 'shared-timeline';
             if (!isStaleConversationLoad(requestId) && historyError) {
               throw new Error(historyError);
             }
             clientPerformance.timelineFresh(
               !isStaleConversationLoad(requestId)
                 && canonicalTimelineApplyRevision > appliedBefore
             );
          },
         () => {
           recordPerf({
             kind: 'switch',
             path: refreshPath,
             ms: performance.now() - switchStartedAt,
             detail: cachedRefreshBannerVisible ? 'banner' : undefined,
           });
           cachedConversationRefreshing = false;
         },
         () => !isStaleConversationLoad(requestId),
        );
       void canonicalTimelineRefresh.catch((caughtError) => {
         if (isStaleConversationLoad(requestId)) return;
         if (isOfflineError(caughtError)) {
           // Offline: keep showing the saved view; reconnect resyncs it.
           setCanonicalTimelineAuthority(conversationId, requestId, 'error');
           historyError = '';
           return;
         }
         setCanonicalTimelineAuthority(conversationId, requestId, 'error');
         historyError = asApiError(caughtError).message;
         reportError(caughtError);
       });
      if (trustedBase) {
        // The cached conversation metadata is already shown; let the timeline
        // delta use the link first instead of racing it on slow networks.
        await canonicalTimelineRefresh.catch(() => undefined);
        if (isStaleConversationLoad(requestId)) return;
      }
      try {
        const [conversation] = await Promise.all([
          api.conversations.detail(conversationId, { includeState: false }),
          reloadConversationSubloads(conversationId, requestId, {
            reloadSessions: true,
            reloadHistory: false,
            preserveScroll: true,
          }),
        ]);
        if (isStaleConversationLoad(requestId)) {
          return;
        }
        currentConversation = withKnownRead(conversation);
        if (shouldInsertDirectlyLoadedConversation(currentConversation, currentSidebarProjectionFilter())) {
          mergeConversationList([currentConversation]);
        } else {
          removeConversationFromSidebar(currentConversation.conversation_id);
        }
        patchAgentDirectChat(currentConversation);
        persistLastOpenedConversation(currentConversation);
        void refreshQueuedMessages(conversationId);
        // Timeline reconciliation starts immediately above and runs independently
        // from conversation/session metadata. Its banner clears on canonical
        // completion rather than waiting for either metadata request.
        saveCurrentConversationView();
        markConversationReadLocally(conversationId);
        patchConversationInList(conversationId, {
          active_session_id: currentConversation?.active_session_id,
        });
      } catch (caughtError) {
        if (!isStaleConversationLoad(requestId)) {
          if (isOfflineError(caughtError)) {
            // Cached view stays usable; reconnect refreshes metadata.
            cachedConversationRefreshing = false;
            return;
          }
          if (markControllerUnavailable(caughtError, conversationId)) {
            error = '';
            return;
          }
          historyError = asApiError(caughtError).message;
        }
      } finally {
        if (!isStaleConversationLoad(requestId)) {
          conversationSubloadsLoading = false;
        }
      }
      return;
    }

    clearConversationViewState();

    const initialTimeline = initialTimelineLoad = new AbortController();
    let releaseInitialTimeline: (() => void) | undefined;
    try {
      const { controller, release } = acquireTimeline(conversationTimelineScope(conversationId));
      releaseInitialTimeline = release;
      const initialSnapshot = settleWithTimeout(
        controller.load({ signal: initialTimeline.signal })
          .then(snapshot => ({ snapshot })),
        CONVERSATION_SUBLOAD_TIMEOUT_MS,
        'Chat snapshot',
      );
      const conversation = await api.conversations.detail(conversationId, { includeState: false });
      if (isStaleConversationLoad(requestId) || !controller.current) {
        return;
      }

      const desiredStatusFilter = conversationStatusFilterForConversation(conversation, selectedConversationStatus);
      const statusChanged = selectedConversationStatus !== desiredStatusFilter;
      if (statusChanged) {
        selectedConversationStatus = desiredStatusFilter;
      }
      const agentFilterCleared = isAgentDirectConversation(conversation) && clearSelectedAgentFilter();
      if (agentFilterCleared) resetConversationSearchResults();
      if (statusChanged || agentFilterCleared) {
        const sidebarScope = sidebarProjectionCacheKey();
        const pushSequence = sidebarRevisionAdmission.pushSequence;
        void (async () => {
          if (statusChanged) await replaceConversationStatusUrl(desiredStatusFilter);
          if (isStaleConversationLoad(requestId) || sidebarScope !== sidebarProjectionCacheKey()) return;
          await loadConversationPage(true);
          const opened = currentConversation;
          if (isStaleConversationLoad(requestId) || sidebarScope !== sidebarProjectionCacheKey()
            || opened?.conversation_id !== conversationId) return;
          // A reset can drop a deep-linked row outside its first page. Do
          // not reinsert it over a newer live update or removal.
          if (sidebarRevisionAdmission.pushedSince(pushSequence).has(conversationId)) return;
          if (!conversations.some(row => row.conversation_id === conversationId)
            && shouldInsertDirectlyLoadedConversation(opened, currentSidebarProjectionFilter())) {
            mergeConversationList([opened]);
          }
          if (!agentDirectChats.some(item => item.conversation.conversation_id === conversationId)) {
            patchAgentDirectChat(opened);
          }
        })().catch(reportError);
      }

       if (appContactBindingId(conversation)) {
         activeConversationId = conversationId;
         currentConversation = conversation;
         error = '';
         conversationSubloadsLoading = false;
         timelineInitialPositionSettled = true;
         persistLastOpenedConversation(conversation);
         mergeConversationList([conversation]);
         markConversationReadLocally(conversationId);
         acknowledgeOpenedConversation(conversationId);
         return;
       }
       bindTimeline(conversationId);
       activeConversationId = conversationId;
       setCanonicalTimelineAuthority(conversationId, requestId, 'loading');
       currentConversation = conversation;
      error = '';
      initialLoadTimedOut = false;
      persistLastOpenedConversation(conversation);
      if (shouldInsertDirectlyLoadedConversation(conversation, currentSidebarProjectionFilter())) {
        mergeConversationList([conversation]);
      } else {
        removeConversationFromSidebar(conversation.conversation_id);
      }
      patchAgentDirectChat(conversation);
      void refreshQueuedMessages(conversationId);

      conversationSubloadsLoading = true;
      try {
         await chatV2CanonicalRecoveryCoalescer.run(
           conversationId,
           () => reloadConversationSubloads(conversationId, requestId, {
             reloadSessions: true,
             reloadHistory: true,
              detailAlreadyLoaded: true,
             initialSnapshot,
           }),
          );
          if (!isStaleConversationLoad(requestId) && !historyError) {
            settleCanonicalTimeline(conversationId, requestId);
          }
      } finally {
        if (!isStaleConversationLoad(requestId)) {
          conversationSubloadsLoading = false;
        }
      }
      if (isStaleConversationLoad(requestId)) {
        return;
      }

      markConversationReadLocally(conversationId);
      acknowledgeOpenedConversation(conversationId);
      currentConversation = {
        ...(currentConversation ?? conversation),
        has_unread: hostAllowsObservation() ? false : currentConversation?.has_unread,
      };
      markConversationReadLocally(conversationId);
      patchConversationInList(conversationId, {
        active_session_id: currentConversation.active_session_id,
      });
    } catch (caughtError) {
      if (isStaleConversationLoad(requestId)) {
        return;
      }
      if (isOfflineError(caughtError)) {
        // Keep the last-opened pointer: this conversation is fine, the
        // device just never cached it.
        error = 'This conversation is not available offline yet. It will load when you are back online.';
        initializing = false;
        initialConversationResolved = true;
        resetConversationSwitch();
        return;
      }
      if (markControllerUnavailable(caughtError, conversationId)) {
        error = '';
        return;
      }
      error = asApiError(caughtError).message;
      clearLastOpenedConversation(conversationId);
      currentConversation = null;
      chatV2Store = new ChatV2Store();
      conversationSubloadsLoading = false;
    } finally {
      initialTimeline.abort();
      if (initialTimelineLoad === initialTimeline) initialTimelineLoad = null;
      releaseInitialTimeline?.();
      if (!isStaleConversationLoad(requestId)) {
        if (!appContactBindingId(currentConversation)) {
          await settleTimelineViewportTransition(conversationId, requestId);
        }
        initializing = false;
        initialConversationResolved = true;
        if (currentConversation || error) {
          stopInitialLoadTimeout();
        }
      }
      if (timelineInitialPositionSettled || error) {
        finishConversationSwitch(conversationId, switchRequestId);
      }
    }
  }

  async function initialize(): Promise<void> {
    initializing = true;
    error = '';
    beginInitialLoadTimeout();
    const hasConversationRoute = Boolean(conversationIdFromRoute());

    // Render the chat shell immediately for deep links so mobile users don't
    // stare at a full-screen blocking card while the sidebar and history load.
    if (hasConversationRoute) {
      initializing = false;
    }

    try {
      await refreshSidebarData();
      if (!hasConversationRoute) {
        initializing = false;
        initialConversationResolved = true;
        stopInitialLoadTimeout();
      }
    } catch (caughtError) {
      error = asApiError(caughtError).message;
      initializing = false;
      initialConversationResolved = true;
      stopInitialLoadTimeout();
    }

  }

  function openNewConversationModal(): void {
    // On mobile the conversation list is a sliding overlay; hide it so it does not cover the composer.
    mobileListOpen = false;
    openQuickChat();
  }

  function startHandoffConversation(item: import('$lib/chat-v2/types').HandoffTimelineItem): void {
    const source = currentConversation;
    if (!source) return;
    const options = handoffChat(item, source, activeAgentProfileLabel(),
      () => scheduleChatV2CanonicalRecovery(source.conversation_id, { immediate: true }));
    if (!options) {
      addToast('Handoff source is unavailable.', 'error');
      return;
    }
    // On mobile the conversation list is a sliding overlay; hide it so it does not cover the composer.
    mobileListOpen = false;
    openQuickChat(options);
  }

  async function archiveConversation(): Promise<void> {
    if (!currentConversation) return;

    const confirmed = await confirmAction({
      title: 'Archive conversation?',
      message: 'The conversation will become read-only until you manually reactivate it.',
      confirmLabel: 'Archive conversation'
    });
    if (!confirmed) return;

    archivingConversation = true;
    try {
      const archivedConversation = await api.conversations.update(currentConversation.conversation_id, { archived: true });
      clearLastOpenedConversation(archivedConversation.conversation_id);
      selectedConversationStatus = 'active';
      await replaceConversationStatusUrl('active');
      await refreshSidebarData();
      const nextConversationId = nextVisibleConversationId(archivedConversation.conversation_id);
      addToast('Conversation archived.', 'success');
      await goto(nextConversationId ? conversationUrl(nextConversationId) : '/chat/new');
    } catch (caughtError) {
      error = asApiError(caughtError).message;
      addToast(error, 'error', 4_000, 'Unable to archive conversation');
    } finally {
      archivingConversation = false;
    }
  }

  async function deleteConversation(): Promise<void> {
    if (!currentConversation) return;

    const confirmed = await confirmAction({
      title: 'Delete conversation?',
      message: 'This removes the conversation from the workspace. Use purge from the API only when you need permanent deletion.',
      confirmLabel: 'Delete conversation'
    });
    if (!confirmed) return;

    deletingConversation = true;
    try {
      const deletedConversationId = currentConversation.conversation_id;
      try {
        await api.conversations.remove(deletedConversationId);
      } catch (caughtError) {
        const problem = asApiError(caughtError);
        if (problem.code !== 'still_shared_elsewhere') throw caughtError;
        const onlyHere = await confirmAction({ title: 'Delete it only here?', message: problem.message, confirmLabel: 'Delete only here' });
        if (!onlyHere) return;
        await api.conversations.remove(deletedConversationId, true);
      }
      clearLastOpenedConversation(deletedConversationId);
      selectedConversationStatus = 'active';
      await replaceConversationStatusUrl('active');
      await refreshSidebarData();
      const nextConversationId = nextVisibleConversationId(deletedConversationId);
      addToast('Conversation deleted.', 'success');
      await goto(nextConversationId ? conversationUrl(nextConversationId) : '/chat/new');
    } catch (caughtError) {
      error = asApiError(caughtError).message;
      addToast(error, 'error', 4_000, 'Unable to delete conversation');
    } finally {
      deletingConversation = false;
    }
  }

  async function restoreConversation(): Promise<void> {
    if (!currentConversation || currentConversation.status !== 'archived') return;

    archivingConversation = true;
    try {
      currentConversation = await api.conversations.update(currentConversation.conversation_id, { archived: false });
      selectedConversationStatus = 'active';
      await replaceConversationStatusUrl('active');
      await refreshSidebarData();
      if (currentConversation) {
        persistLastOpenedConversation(currentConversation);
      }
      addToast('Conversation restored.', 'success');
    } catch (caughtError) {
      error = asApiError(caughtError).message;
      addToast(error, 'error', 4_000, 'Unable to restore conversation');
    } finally {
      archivingConversation = false;
    }
  }

  async function setConversationStatusFilter(status: ConversationStatusFilter): Promise<void> {
    if (selectedConversationStatus === status) return;
    selectedConversationStatus = status;
    await replaceConversationStatusUrl(status);
    resetConversationSearchResults();
    await loadConversationPage(true);
  }

  async function saveTitle(): Promise<void> {
    // Enter, a blur and the editor's own removal can all finish one edit.
    if (!currentConversation || !editingTitle) return;
    const newTitle = editTitleValue.trim();
    editingTitle = false;
    if (!newTitle || newTitle === (currentConversation.title ?? '').trim()) return;

    const conversationId = currentConversation.conversation_id;
    try {
      const updated = await api.conversations.update(conversationId, { title: newTitle });
      mergeConversationList([updated]);
      // The user may have opened another chat while the save was in flight.
      if (currentConversation?.conversation_id === conversationId) currentConversation = updated;
    } catch (caughtError) {
      addToast(asApiError(caughtError).message, 'error', 4_000, 'Unable to update title');
    }
  }

  async function saveIcon(icon: string | null): Promise<void> {
    if (!currentConversation) return;
    const conversationId = currentConversation.conversation_id;
    try {
      const updated = await api.conversations.update(conversationId, { icon });
      mergeConversationList([updated]);
      // The user may have opened another chat while the save was in flight.
      if (currentConversation?.conversation_id === conversationId) currentConversation = updated;
    } catch (caughtError) {
      addToast(asApiError(caughtError).message, 'error', 4_000, 'Unable to update icon');
    }
    // The picker took focus from the title editor; finish that edit as a blur would.
    if (editingTitle && currentConversation?.conversation_id === conversationId) await saveTitle();
  }

  async function refreshTitleSuggestion(): Promise<void> {
    if (!currentConversation || titleSuggestionLoading) return;
    titleSuggestionLoading = true;
    try {
      const suggestion = await api.conversations.titleSuggestion(currentConversation.conversation_id);
      if (suggestion.available && suggestion.title?.trim()) {
        editTitleValue = suggestion.title.trim();
      } else {
        addToast(suggestion.reason ?? 'No Intaris title suggestion is available yet.', 'info', 3_000);
      }
    } catch (caughtError) {
      addToast(asApiError(caughtError).message, 'error', 4_000, 'Unable to load title suggestion');
    } finally {
      titleSuggestionLoading = false;
    }
  }

  function startEditTitle(): void {
    if (!currentConversation) return;
    editTitleValue = currentConversation.title ?? '';
    // The picker unmounts with the previous editor without reporting a close.
    titleIconPickerOpen = false;
    editingTitle = true;
  }

  function handleTitleRefreshPointerDown(event: PointerEvent): void {
    event.preventDefault();
    ignoreNextTitleBlur = true;
  }

  // Focus moving between the title input and its icon button, or into the open
  // icon picker, keeps the editor open; a dismissed picker hands focus back to
  // the icon button.
  function handleTitleFocusOut(event: FocusEvent): void {
    const next = event.relatedTarget;
    if (titleIconPickerOpen || (next instanceof Node && (event.currentTarget as HTMLElement).contains(next))) return;
    handleTitleBlur();
  }

  function handleTitleBlur(): void {
    if (ignoreNextTitleBlur) {
      ignoreNextTitleBlur = false;
      return;
    }
    void saveTitle();
  }

  function handleTitleKeydown(event: KeyboardEvent): void {
    if (event.key === 'Enter') {
      event.preventDefault();
      void saveTitle();
    }
    if (event.key === 'Escape') {
      editingTitle = false;
    }
  }

  async function copySessionId(): Promise<void> {
    const sid = currentConversation?.active_session_id;
    if (!sid) return;
    try {
      await navigator.clipboard.writeText(sid);
      sessionIdCopied = true;
      setTimeout(() => { sessionIdCopied = false; }, 2000);
    } catch {
      addToast('Failed to copy session ID', 'error');
    }
  }

  async function openIntarisSession(sessionId: string): Promise<void> {
    if (!sessionId) return;
    try {
      const exchange = await api.auth.exchangeToken('intaris');
      openUrlInNewTab(
        buildLinkedServiceUrl('intaris', {
          token: exchange.token,
          tab: 'sessions',
          session_id: sessionId
        }, exchange.ui_url)
      );
    } catch (caughtError) {
      addToast(asApiError(caughtError).message, 'error', 4_000, 'Unable to open Intaris');
    }
  }

  let pageComposer = $state<SurfaceComposer | undefined>();
  let dragDepth = $state(0);
  function focusActiveComposer(): void {
    pageComposer?.focus();
  }

  async function retryFailedTurn(turnId: string | null): Promise<void> {
    if (!currentConversation || !turnId || turnInProgress || awaitingAssistantStart) return;
    error = '';
    awaitingAssistantStart = true;
    try {
      await chatV2Api.retryTurn(currentConversation.conversation_id, turnId, {
        client_txn_id: crypto.randomUUID()
      });
      suppressedRecoverableTurnId = turnId;
      lastRecoverableMessage = '';
      lastRecoverableTurnId = null;
      await recoverChatV2Canonical(currentConversation.conversation_id);
    } catch (caughtError) {
      const apiError = asApiError(caughtError);
      error = apiError.message;
      if (shouldClearRecoverableRetry(caughtError)) {
        suppressedRecoverableTurnId = turnId;
        lastRecoverableMessage = '';
        lastRecoverableTurnId = null;
      }
      awaitingAssistantStart = false;
      turnInProgress = chatV2Store.snapshot.runtime?.has_active_turn === true;
      currentActiveTurnId = chatV2Store.snapshot.runtime?.active_turn?.turn_id ?? null;
      await recoverChatV2Snapshot(currentConversation.conversation_id).catch(() => undefined);
      reportError(caughtError);
    }
  }

  async function retryLastTurn(): Promise<void> {
    await retryFailedTurn(lastRecoverableTurnId);
  }

  async function continueFailedTurn(): Promise<void> {
    await retryFailedTurn(retryableFailedTurnId);
  }

  async function sendConversationModeText(text: string): Promise<string | null> {
    const conversationId = currentConversation?.conversation_id;
    const owner = conversationId ? await loadedConversationController(conversationId) : null;
    if (!owner || !text.trim()) throw new Error('No active voice conversation.');
    const normalized = normalizeChatComposerInput({ content: text });
    try {
      if (normalized.kind === 'command') {
        await dispatchChatComposerMessage({ conversationId: owner.conversationId, content: text.trim() });
        return null;
      }
      // Behind anything queued earlier from this page, a window or a panel.
      return await owner.send.submit(normalized.content, normalized.chatMode);
    } catch (caughtError) {
      addToast(asApiError(caughtError).message, 'error', 4000, 'Unable to send message');
      throw caughtError;
    }
  }

  async function reconcileConversationModeTurn(clientMessageId: string) {
    if (!currentConversation) throw new Error('Voice conversation is no longer active.');
    const conversationId = currentConversation.conversation_id;
    const admission = await chatV2Api.messageAdmission(conversationId, clientMessageId);
    if (!['completed', 'failed', 'cancelled', 'absorbed'].includes(admission.status)) return null;
    const recovered = await recoverChatV2Snapshot(conversationId);
    if (!recovered || chatV2Store.snapshot.conversationId !== conversationId) {
      throw new Error('Voice response recovery is not complete.');
    }
    return { turn_id: admission.turn_id, items: chatV2Store.visibleItems };
  }

  async function openCreatedConversation(conversationId: string): Promise<void> {
    let createdConversation: Conversation | null = null;

    try {
      createdConversation = await api.conversations.detail(conversationId, { includeState: false });
      const desiredStatusFilter = conversationStatusFilterForConversation(createdConversation, selectedConversationStatus);
      if (selectedConversationStatus !== desiredStatusFilter) {
        selectedConversationStatus = desiredStatusFilter;
      }
      mergeConversationList([createdConversation]);
      patchAgentDirectChat(createdConversation);
    } catch {
      // Navigation will let the regular conversation loader surface detail
      // failures; the sidebar refresh below is only opportunistic.
    }

    await goto(conversationUrl(conversationId));

    void refreshSidebarData()
      .then(() => {
        if (createdConversation) {
          mergeConversationList([createdConversation]);
          patchAgentDirectChat(createdConversation);
        }
      })
      .catch(() => {
        if (createdConversation) {
          mergeConversationList([createdConversation]);
          patchAgentDirectChat(createdConversation);
        }
      });
  }

  async function patchCreatedConversationRow(conversationId: string): Promise<void> {
    try {
      const createdConversation = await api.conversations.detail(conversationId, { includeState: false });
      if (!conversationMatchesSidebarProjectionFilter(createdConversation, currentSidebarProjectionFilter())) {
        return;
      }
      mergeConversationList([createdConversation]);
      patchAgentDirectChat(createdConversation);
      rememberSidebarProjection();
    } catch {
      await refreshSidebarData();
    }
  }

  function handleSocketEvent(event: import('$lib/types/api').CognisWebSocketEvent | ChatRealtimeFrame): void {
    if (!pageAlive || timelineController?.current === false) return;
    const currentId = conversationIdFromRoute();
    if (currentId && event.type !== 'work_invalidated' && eventNeedsTreeRefresh(event as { type: string } & Record<string, unknown>)) {
      invalidateWorkScope(conversationTimelineScope(currentId).key);
    }
    if (event.type === 'work_invalidated') {
      // Conversation-scoped invalidations announce projected Work content for
      // one conversation; sidebar rows change only with owner-wide ones. The
      // shared background-work store reads running work for both.
      if (event.work_scope_key !== '*') {
        void waitingReconciliation.request(sidebarProjectionCacheKey());
        return;
      }
      if (!sidebarRevisionAdmission.observeInvalidation(event.revision)) return;
      scheduleSidebarReconciliation('work-invalidation');
    } else if (
      currentId
      && (!('conversation_id' in event) || event.conversation_id === currentId)
      && event.type === 'scope_invalidated'
      && event.reason === 'chat_scope_changed'
    ) {
      invalidateWorkScope(conversationTimelineScope(currentId).key);
    }
    const chatV2OwnsCurrent = chatV2OwnsActiveConversation(currentId);
    // The conversation's timeline applies its frames and reloads after invalidations, turn and session
    // lifecycle events and reconnects (`attachLive` above); this listener keeps the page chrome current.
    if (event.type === 'chat_v2_frame') return;
    if (event.type === 'scope_invalidated') {
      if (event.reason === 'sidebar_changed' && !event.conversation_id) {
        scheduleSidebarReconciliation('owner-sidebar-invalidation');
      }
      if (event.reason === 'executor_state_changed') {
        scheduleSidebarReconciliation('cluster-invalidation');
      }
      return;
    }
    const eventSessionId = 'session_id' in event && typeof event.session_id === 'string' ? event.session_id : null;
    if (event.type === 'recap_available' || event.type === 'handoff_available') return;
    const eventPreviousSessionId = event.type === 'session_compacted' ? event.previous_session_id : null;
    // A new conversation was created on another device/tab. Newer servers send
    // the hydrated sidebar row so this can stay local; fall back to a full
    // projection refresh for older/no-row payloads.
    if (event.type === 'sidebar_conversation_upsert') {
      const upsert = event as typeof event & {
        conversation?: Conversation | null;
        revision?: string;
      };
      if (upsert.conversation) {
        applySidebarConversationUpsert(upsert.conversation, upsert.revision);
        const row = upsert.conversation;
        if (row.conversation_id !== currentId && (row.has_active_turn || row.has_unread)) {
          requestActivityPreload(row.conversation_id, row.has_active_turn === true);
        }
      } else {
        scheduleSidebarReconciliation('missing-sidebar-upsert');
      }
      return;
    }
    if (event.type === 'sidebar_conversation_removed') {
      const removal = event as typeof event & { revision?: string };
      const admission = sidebarRevisionAdmission.admitPush(
        removal.conversation_id,
        removal.revision,
      );
      if (admission.reconcile) scheduleSidebarReconciliation('sidebar-removal-gap');
      if (!admission.apply) return;
      sidebarNetworkProjectionApplied = true;
      removeConversationFromSidebar(removal.conversation_id, {
        markCurrentDeleted: removal.conversation_id === currentId,
        canonicalRemoval: true,
      });
      return;
    }
    if (event.type === 'conversation_created') {
      void openCreatedConversation(event.conversation_id);
      return;
    }
    if (
      event.type === 'conversation_updated'
      && typeof (event as { created_conversation_id?: unknown }).created_conversation_id === 'string'
    ) {
      void patchCreatedConversationRow((event as { created_conversation_id: string }).created_conversation_id);
    }

    if ('conversation_id' in event && event.conversation_id && event.conversation_id !== currentId) {
      // Canonical sidebar upserts own unread and lifecycle state. Scoped
      // conversation events only drive secondary UI such as notifications.
      const otherConvId = event.conversation_id;
      if (event.type === 'conversation_state_snapshot') {
        const todos = backendTodoSnapshot(event.state);
        if (todos !== null) {
          setConversationTodoSnapshot(otherConvId, todos);
        }
        patchConversationInList(
          otherConvId,
          conversationStateConversationPatch(event.state),
          { pendingNotificationSource: 'server' },
        );
        return;
      }
      if (event.type === 'conversation_state_delta') {
        const replacement = event.replace?.state;
        if (replacement && typeof replacement === 'object') {
          const state = replacement as ConversationStateEnvelope;
          const todos = backendTodoSnapshot(state);
          if (todos !== null) {
            setConversationTodoSnapshot(otherConvId, todos);
          }
          patchConversationInList(
            otherConvId,
            conversationStateConversationPatch(state),
            { pendingNotificationSource: 'server' },
          );
        }
        return;
      }
      if (event.type === 'conversation_updated' && event.conversation_id) {
        if (event.has_active_turn === true || typeof event.last_message_at === 'string') {
          requestActivityPreload(event.conversation_id, event.has_active_turn === true);
        }
        const { patch } = orderedConversationRuntimePatch(event.conversation_id, event);
        if (Object.keys(patch).length > 0) {
          patchConversationInList(event.conversation_id, patch, {
            touchUpdatedAt: typeof event.title === 'string' || typeof event.updated_at === 'string',
            touchLastMessageAt: typeof event.last_message_at === 'string',
            pendingNotificationSource: Array.isArray(event.pending_notification_types) ? 'server' : undefined,
          });
        }
      }
      if (event.type === 'message_complete' || event.type === 'workflow_completed' || event.type === 'workflow_failed') {
        // Turn finished elsewhere: land its final state in the background.
        requestActivityPreload(otherConvId, false);
        const idx = conversations.findIndex((c) => c.conversation_id === otherConvId);
        const agentDirectConversation = agentDirectChats.find(
          (item) => item.conversation.conversation_id === otherConvId
        )?.conversation;
        const conversation = idx >= 0 ? conversations[idx] : agentDirectConversation ?? null;
        const agentWorkConversation = isManagedConversation(conversation);
        if (agentWorkConversation) {
          return;
        }
        // Browser notification
        const convTitle = conversation?.title ?? 'Conversation';
        const agentId = conversation?.agent_id ?? '';
        const agentObj = agents.find((a) => a.agent_id === agentId);
        const agentLabel = agentObj?.display_name ?? agentObj?.name ?? 'Cognis';
        if (event.type === 'workflow_completed') {
          notifyIfHidden(agentLabel, `Task completed in "${convTitle}"`, otherConvId, currentId);
        } else if (event.type === 'workflow_failed') {
          notifyIfHidden(agentLabel, `Task failed in "${convTitle}"`, otherConvId, currentId);
        } else {
          notifyIfHidden(agentLabel, `New message in "${convTitle}"`, otherConvId, currentId);
        }
      }
      return;
    }

    if (
      isForeignSessionTimelineEvent({
        eventType: event.type,
        eventSessionId,
        eventPreviousSessionId,
        rootSessionId: currentConversation?.active_session_id,
      })
    ) {
      return;
    }

    if (event.type === 'session_compaction_started') {
      // Chat v2 surfaces compaction lifecycle via canonical frames.
      return;
    }

    if (event.type === 'session_compaction_finished') {
      // Chat v2 surfaces compaction lifecycle via canonical frames.
      return;
    }

    if (currentConversation) {
      if (event.type === 'message_complete') {
        patchConversationInList(
          currentConversation.conversation_id,
          { last_message_at: event.completed_at ?? undefined },
          { touchLastMessageAt: true }
        );
      }
    }

    // The conversation's timeline and controller own turn lifecycle, queue, failures and the requests waiting for
    // the user; the page keeps only its own chrome (sidebar rows, plan/build mode, active session, recovery).
    if (
      event.type === 'delegation_completed'
      || event.type === 'delegation_failed'
      || event.type === 'workflow_step_completed'
      || event.type === 'workflow_completed'
      || event.type === 'workflow_failed'
      || event.type === 'workflow_cancelled'
      || event.type === 'message_complete'
      || event.type === 'turn_settled'
      || event.type === 'queued_messages_updated'
      || event.type === 'conversation_runtime_snapshot'
    ) return;

    if (event.type === 'system_message' && event.command_result === true) {
      if (
        currentConversation &&
        currentConversation.conversation_id === event.conversation_id &&
        (event.chat_mode === 'plan' || event.chat_mode === 'build' || event.chat_mode === 'default')
      ) {
        const platformData = { ...(currentConversation.context?.platform_data ?? {}) };
        if (event.chat_mode === 'default') {
          delete platformData.chat_mode;
        } else {
          platformData.chat_mode = event.chat_mode;
        }
        const context = { ...currentConversation.context, platform_data: platformData };
        currentConversation = { ...currentConversation, context };
        patchConversationInList(currentConversation.conversation_id, { context });
      }
      if (currentConversation && event.resolved_agent_profile_id) {
        patchConversationInList(currentConversation.conversation_id, {
          agent_profile_id: event.resolved_agent_profile_id
        });
      }
      if (currentConversation && event.executor_id) {
        patchConversationInList(currentConversation.conversation_id, {
          active_executor_id: event.executor_id,
          active_executor_source: 'user'
        });
      }
      // A profile switch is a runtime change the controller follows; it shows no notice.
      if (event.command === '/profile' && event.resolved_agent_profile_id && event.conversation_id) return;
      appendChatV2LocalSystemMessage(
        event.text,
        `system:${event.command ?? event.code ?? 'message'}`,
        event.notice_id
      );
      return;
    }

    if (event.type === 'queued' && event.command_result === true) {
      appendChatV2LocalSystemMessage(commandQueuedMessage(event), `queued:${event.command ?? event.task_id ?? 'task'}`);
      return;
    }

    if (event.type === 'error') {
      // Turn failures reach the timeline as canonical rows with their own recovery.
      if (event.code === 'session_ended') shownController?.refreshLineage();
      return;
    }

    if (event.type === 'conversation_state_snapshot') {
      applyConversationStateSnapshot(event.state);
      return;
    }

    if (event.type === 'conversation_state_delta') {
      applyConversationStateDelta(event);
      return;
    }

    const pendingNotificationType = notificationTypeForEvent(event.type);
    if (pendingNotificationType) {
      if (event.type.endsWith('_resolved')) {
        refreshConversationPendingNotificationTypes(currentConversation?.conversation_id);
      } else {
        patchConversationPendingNotificationType(
          currentConversation?.conversation_id,
          pendingNotificationType,
          true,
        );
      }
    }

    if (
      'session_id' in event
      && shouldAdoptConversationSessionId(currentConversation?.active_session_id, event.type, event.session_id)
    ) {
      syncConversationActiveSession(event.session_id);
    }

    // Handle conversation_updated for title and activity changes.
    if (event.type === 'conversation_updated') {
      if (currentConversation && event.conversation_id === currentConversation.conversation_id) {
        const { patch } = orderedConversationRuntimePatch(
          currentConversation.conversation_id,
          event,
        );
        if (chatV2OwnsCurrent) {
          delete patch.has_active_turn;
          delete patch.active_turn_chat_mode;
          delete patch.active_turn_chat_mode_source;
        }
        if (Object.keys(patch).length > 0) {
          patchConversationInList(currentConversation.conversation_id, patch, {
            touchUpdatedAt: typeof event.title === 'string' || typeof event.updated_at === 'string',
            touchLastMessageAt: typeof event.last_message_at === 'string',
            pendingNotificationSource: Array.isArray(event.pending_notification_types) ? 'server' : undefined,
          });
        }
      }
      return;
    }

    // Chat v2 frames carry the compaction summary and the reset; the page follows the active session.
    if (event.type === 'session_compacted' || event.type === 'session_reset') {
      syncConversationActiveSession(event.session_id);
      return;
    }

    // Handle history_rebased: reload the same conversation in place.
    if (event.type === 'history_rebased') {
      if (event.session_id) {
        syncConversationActiveSession(event.session_id);
      }
      if (event.message) {
        addToast(event.message, 'info', 2_000);
      }
      if (currentConversation) {
        const requestId = beginConversationLoad();
        void reloadConversationSubloads(currentConversation.conversation_id, requestId, {
          reloadSessions: true,
          reloadHistory: true,
        });
      }
      return;
    }

    if (event.type === 'reconnected') {
      if (currentId) {
        invalidateWorkScope(conversationTimelineScope(currentId).key, { reconnect: true });
      }
      void resyncSidebarData('websocket-reconnect', { force: true });
      // The conversation's timeline catches its history up after a reconnect; the page refreshes the rest.
      if (currentConversation) void refreshConversationView('websocket-reconnect', { reloadHistory: false });
      return;
    }

    if (
      event.type === 'system_message' &&
      currentConversation &&
      currentConversation.conversation_id === event.conversation_id &&
      (event.chat_mode === 'plan' || event.chat_mode === 'build' || event.chat_mode === 'default')
    ) {
      const platformData = { ...(currentConversation.context?.platform_data ?? {}) };
      if (event.chat_mode === 'default') {
        delete platformData.chat_mode;
      } else {
        platformData.chat_mode = event.chat_mode;
      }
      const context = { ...currentConversation.context, platform_data: platformData };
      currentConversation = { ...currentConversation, context };
      patchConversationInList(currentConversation.conversation_id, { context });
    }

    scheduleCurrentConversationViewSave();
  }

  async function loadProjects(): Promise<void> {
    try {
      projects = await api.projects.list();
    } catch {
      projects = [];
    }
    if (selectedProjectId && !projects.some((project) => project.project_id === selectedProjectId)) {
      selectedProjectId = '';
      persistSelectedProject();
    }
  }

  function persistSelectedProject(): void {
    if (typeof window === 'undefined') return;
    if (selectedProjectId) {
      window.localStorage.setItem(CHAT_STORAGE_KEYS.selectedProject, selectedProjectId);
    } else {
      window.localStorage.removeItem(CHAT_STORAGE_KEYS.selectedProject);
    }
  }

  async function handleProjectFilterChange(): Promise<void> {
    persistSelectedProject();
    resetConversationSearchResults();
    await loadSidebarProjection();
  }

  function toggleSidebarProject(projectId: string): void {
    selectedProjectId = selectedProjectId === projectId ? '' : projectId;
    void handleProjectFilterChange();
  }

  function patchCurrentConversation(updated: Conversation): void {
    if (currentConversation?.conversation_id === updated.conversation_id) {
      currentConversation = { ...currentConversation, ...updated };
    }
    patchConversationInList(updated.conversation_id, updated);
  }

  async function changeConversationProject(projectId: string | null): Promise<void> {
    const conversation = currentConversation;
    if (!conversation) return;
    projectChangeBusy = true;
    try {
      const updated = await moveConversationToProject(conversation, projects, projectId,
        () => currentConversation?.conversation_id === conversation.conversation_id);
      if (updated) patchCurrentConversation(updated);
    } finally {
      projectChangeBusy = false;
    }
  }

  async function changeConversationVisibility(visibility: ResourceVisibility): Promise<void> {
    const conversation = currentConversation;
    if (!conversation) return;
    projectChangeBusy = true;
    try {
      const updated = await setConversationVisibility(conversation, visibility);
      if (updated) patchCurrentConversation(updated);
    } finally {
      projectChangeBusy = false;
    }
  }

  let stepProfileChangeBusy = $state(false);

  async function changeConversationStepProfile(stepProfileId: string | null): Promise<void> {
    if (!currentConversation) return;
    stepProfileChangeBusy = true;
    try {
      const updated = await setConversationStepProfile(currentConversation.conversation_id, stepProfileId);
      if (updated) patchCurrentConversation(updated);
    } finally {
      stepProfileChangeBusy = false;
    }
  }

  function sharedConversationAuthor(conversation: Conversation | null): string | null {
    if (!conversation?.is_readonly_for_caller) return null;
    // A member on another instance wrote it. It is kept under the owner of the agent, who did not.
    return conversation.author ? `${conversation.author.display_name} (${conversation.author.handle})` : conversation.user_email;
  }

  function canContinueSharedConversation(conversation: Conversation | null): boolean {
    return Boolean(conversation?.is_readonly_for_caller && conversation.can_continue);
  }

  function continueAgentIds(conversation: Conversation | null): string[] {
    if (!conversation) return [];
    const ids = conversation.continue_agent_ids ?? [];
    return ids.length > 0 ? ids : conversation.can_continue ? [conversation.agent_id] : [];
  }

  function continueAgentLabel(agentId: string): string {
    const agent = agents.find((candidate) => candidate.agent_id === agentId);
    return agent?.display_name || agent?.name || agentId;
  }

  async function continueSharedConversation(agentId?: string): Promise<void> {
    const source = currentConversation;
    if (!source || !canContinueSharedConversation(source)) return;
    const targetAgentId = agentId ?? continueAgentIds(source)[0];
    if (!targetAgentId) return;
    newChatCreating = true;
    try {
      const conversation = await api.conversations.create({
        agent_id: targetAgentId,
        project_id: source.project_id,
        title: `Continue: ${conversationTitle(source)}`,
        context: {
          type: 'web',
          ref: null,
          platform_data: { continued_from_conversation_id: source.conversation_id },
          memory_labels: {}
        }
      });
      mergeConversationList([conversation]);
      // The new chat's composer opens with this text as its draft.
      conversationComposer().update(conversation.conversation_id, {
        ...emptyComposerInput(),
        text: `Continuing from the shared conversation "${conversationTitle(source)}" by ${source.user_email} (/chat/${source.conversation_id}). `,
      });
      await goto(conversationUrl(conversation.conversation_id));
    } catch (caughtError) {
      addToast(asApiError(caughtError).message, 'error', 4_000, 'Unable to continue');
    } finally {
      newChatCreating = false;
    }
  }

  async function handleAgentFilterChange(): Promise<void> {
    persistSelectedAgent();
    resetConversationSearchResults();
    await loadConversationPage(true);
  }

  $effect(() => {
    const conversationId = routeConversationId;
    untrack(() => {
      if (conversationId) {
        void openConversation(conversationId);
      } else {
        initializing = false;
        resetConversationSwitch();
        initialConversationResolved = true;
      }
    });
  });

  $effect(() => {
    currentConversation?.conversation_id;
    conversationModeOpen;
    syncServiceWorkerActiveConversation();
  });

  $effect(() => {
    const latestTodos = selectLatestTodoState(chatV2Store.visibleItems, currentConversation?.context?.type === 'web');
    if (latestTodos.length > 0) {
      retainedChatTodos = latestTodos;
      return;
    }
    if (!turnInProgress && !hasVisiblePending) {
      retainedChatTodos = [];
    }
  });

  $effect(() => {
    if (mobileListOpen) {
      const handle = registerOverlay({ kind: 'sheet', blocksChrome: false, root: () => conversationSidebar });
      mobileListOverlayCleanup = handle.unregister;
      return () => {
        handle.unregister();
        mobileListOverlayCleanup = null;
      };
    }

    mobileListOverlayCleanup?.();
    mobileListOverlayCleanup = null;
  });

  $effect(() => {
    if (!mobileListOpen) {
      return;
    }

    const handleKeydown = (event: KeyboardEvent): void => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeMobileList();
      }
    };

    window.addEventListener('keydown', handleKeydown);
    return () => {
      window.removeEventListener('keydown', handleKeydown);
    };
  });

  $effect(() => {
    if (conversationSearchSubmitted && conversationSearch.trim() !== conversationSearchSubmitted) {
      resetConversationSearchResults();
    }
  });

  let visibleConversationList = $derived.by(() => {
    if (conversationSearch.trim() && !conversationSearchSubmitted) {
      return conversationTitleSearchResults.filter(
        (conversation) => !isAgentDirectConversation(conversation),
      );
    }
    return sortConversationsByActivity(mergeWaitingConversations(conversations, waitingConversations))
      .filter((conversation) => !isAgentDirectConversation(conversation)
        && conversationMatchesSidebarProjectionFilter(conversation, currentSidebarProjectionFilter()));
  });
  let visibleConversationSections = $derived.by(() => groupConversationsByActivity(visibleConversationList, historySectionNow));
  let visibleConversationLanes = $derived.by(() =>
    partitionSidebarConversationLanes(visibleConversationList, chatWorkItems)
  );
  let visibleHistorySections = $derived.by(() => groupConversationsByActivity(
    visibleConversationLanes.recent,
    historySectionNow,
  ));

  function openSidebarAttention(action: AttentionActionSummary, origin: HTMLElement): void {
    selectedSidebarAttentionOrigin = origin;
    selectedSidebarAttentionTitle = action.title;
    selectedSidebarAttentionId = action.action_id;
  }

  function closeSidebarAttention(): void {
    selectedSidebarAttentionId = null;
    selectedSidebarAttentionTitle = '';
    const origin = selectedSidebarAttentionOrigin;
    selectedSidebarAttentionOrigin = null;
    queueMicrotask(() => {
      if (origin?.isConnected) origin.focus({ preventScroll: true });
    });
  }

  async function sidebarAttentionSettled(action: AttentionActionDetail): Promise<void> {
    if (selectedSidebarAttentionId === action.action_id) closeSidebarAttention();
    await forceRefreshConversationHistory();
  }

  async function sidebarAttentionUnavailable(): Promise<void> {
    await forceRefreshConversationHistory();
  }

  async function toggleConversationSearch(): Promise<void> {
    conversationSearchOpen = !conversationSearchOpen;
    if (conversationSearchOpen) {
      await tick();
      document.getElementById('conversation-sidebar-search')?.focus();
    } else {
      clearConversationSearch();
    }
  }

  function loadMoreVisibleConversations(): void {
    if (!visibleConversationsHaveMore || conversationListLoading || conversationTitleSearchLoading) return;
    if (conversationSearch.trim() && !conversationSearchSubmitted) {
      void loadConversationTitleSearch(conversationSearch, false);
    } else {
      void loadConversationPage(false);
    }
  }

  function automaticConversationPageKey(): string {
    const query = conversationSearch.trim();
    return JSON.stringify({
      mode: query && !conversationSearchSubmitted ? 'title' : 'list',
      query,
      cursor: query && !conversationSearchSubmitted
        ? conversationTitleSearchCursor
        : conversationCursor,
      channels: selectedChannels,
      agents: selectedAgentIds,
      status: selectedConversationStatus,
    });
  }

  function observeConversationListEnd(node: HTMLElement): { destroy: () => void } {
    if (typeof IntersectionObserver === 'undefined') return { destroy: () => {} };
    const root = node.closest<HTMLElement>('[data-pull-to-refresh-scroller]');
    const observer = new IntersectionObserver((entries) => {
      conversationListEndVisible = entries.some((entry) => entry.isIntersecting);
      if (!conversationListEndVisible) lastAutomaticConversationPageKey = null;
    }, { root, rootMargin: '160px 0px' });
    observer.observe(node);
    return {
      destroy: () => {
        conversationListEndVisible = false;
        observer.disconnect();
      },
    };
  }

  let visibleConversationsHaveMore = $derived(
    conversationSearchSubmitted
      ? false
      : conversationSearch.trim()
        ? conversationTitleSearchHasMore
        : conversationsHasMore,
  );

  $effect(() => {
    if (
      conversationListEndVisible
      && visibleConversationsHaveMore
      && !conversationListLoading
      && !conversationTitleSearchLoading
    ) {
      const pageKey = automaticConversationPageKey();
      if (lastAutomaticConversationPageKey === pageKey) return;
      lastAutomaticConversationPageKey = pageKey;
      loadMoreVisibleConversations();
    }
  });

  let visibleAgentDirectChats = $derived.by(() => {
    if (selectedProjectId || (selectedChannels.length > 0 && !selectedChannels.includes('web'))) return [];
    return sortAgentDirectChats(agentDirectChats.filter(
      item => selectedAgentIds.length === 0 || selectedAgentIds.includes(item.agent.agent_id),
    ));
  });

  $effect(() => {
    const query = conversationSearch.trim();
    const filterKey = sidebarProjectionCacheKey();
    if (!query || conversationSearchSubmitted) {
      conversationTitleSearchRequestId += 1;
      conversationTitleSearchResults = [];
      conversationTitleSearchCursor = null;
      conversationTitleSearchHasMore = false;
      conversationTitleSearchLoading = false;
      conversationTitleSearchError = '';
      return;
    }
    conversationTitleSearchRequestId += 1;
    conversationTitleSearchResults = [];
    conversationTitleSearchCursor = null;
    conversationTitleSearchHasMore = false;
    conversationTitleSearchError = '';
    conversationTitleSearchLoading = true;
    const timer = window.setTimeout(() => {
      void loadConversationTitleSearch(query, true, filterKey);
    }, 250);
    return () => {
      window.clearTimeout(timer);
    };
  });
  // Canonical Chat v2 visible items are the single source of truth for the
  // rendered timeline. Native selectors operate on the same canonical union;
  // there is no legacy render projection or structural cast.
  //
  // Window over explicitly renderable canonical items only. The policy is
  // exhaustive, so newly added kinds cannot silently create blank rows.
  let allRenderableVisibleItems = $derived.by<ChatV2TimelineItem[]>(() =>
    overlayManagedConversationStatus(
        chatV2Store.visibleItems.filter(isRenderableTimelineItem),
        backgroundWork.items,
      )
  );
  let pinnedTransientNotice = $derived(
    selectActivePinnedTransientNotice(chatV2Store.snapshot.runtime)
  );
  let renderableVisibleItems = $derived(
    allRenderableVisibleItems.filter((item) => !isPinnedTransientNotice(item))
  );
  const failedTurnRecovery = $derived.by(() =>
    currentConversation
      && !turnInProgress
      && !awaitingAssistantStart
      && !hasVisiblePending
      && !isReadOnly(currentConversation)
      ? selectFailedTurnRecovery(chatV2Store.visibleItems, chatV2Store.snapshot.runtime, {
          suppressedTurnId: suppressedRecoverableTurnId,
        })
      : null
  );
  const retryableFailedTurnId = $derived(failedTurnRecovery?.turnId ?? null);
  $effect(() => {
    if (lastRecoverableTurnId && (
      turnInProgress || awaitingAssistantStart
      || suppressedRecoverableTurnId === lastRecoverableTurnId
      || (chatV2Store.snapshot.runtime?.authority
        && chatV2Store.snapshot.runtime.authority.turn_id !== lastRecoverableTurnId)
    )) {
      error = '';
      lastRecoverableTurnId = null;
      lastRecoverableMessage = '';
    }
  });

  onMount(() => {
    browserVisible = document.visibilityState === 'visible' && hostAllowsObservation();
    const handleTaskControlEscape = (event: KeyboardEvent): void => {
      if (!isTaskControlMode || event.key !== 'Escape') return;
      event.preventDefault();
      requestTaskAgentDockMinimize();
    };
    window.addEventListener('keydown', handleTaskControlEscape);
    window.addEventListener('keydown', handleTaskControlFocusBoundary, true);
    void loadUserPreferences(auth.getSnapshot().user?.email);
    selectedProjectId = window.localStorage.getItem(CHAT_STORAGE_KEYS.selectedProject) ?? '';
    void loadProjects();
    restoreSelectedChannel();
    conversationFiltersOpen = initialConversationFiltersOpen(window.innerWidth);
    mobileListOpen = !conversationIdFromRoute();
    unsubscribeWs = wsClient.subscribe(handleSocketEvent);
    visibilityHandler = () => {
      browserVisible = document.visibilityState === 'visible' && hostAllowsObservation();
      syncServiceWorkerActiveConversation();
      if (!document.hidden) {
        resumeControllerRecoveryIfPending();
        void refreshConversationView('visibility');
        drainShownConversation();
        void pendingModel?.refresh();
        // Give the sidebar refresh a moment, then catch up running turns.
        window.setTimeout(preloadActiveConversations, 1_500);
      } else {
        void conversationComposer().flush();
        saveCurrentConversationView();
        flushSidebarDeviceCopies();
      }
    };
    pageHideHandler = () => {
      void conversationComposer().flush();
      flushSidebarDeviceCopies();
    };
    focusHandler = () => {
      syncServiceWorkerActiveConversation();
      void refreshConversationView('focus');
      drainShownConversation();
    };
    pageShowHandler = (event: PageTransitionEvent) => {
      if (event.persisted) void resyncSidebarData('pageshow-bfcache', { force: true });
      void refreshConversationView('pageshow');
      drainShownConversation();
    };
    onlineHandler = () => {
      void resyncSidebarData('online');
      void refreshConversationView('online');
      drainShownConversation();
    };
    document.addEventListener('visibilitychange', visibilityHandler);
    window.addEventListener('focus', focusHandler);
    window.addEventListener('pageshow', pageShowHandler);
    window.addEventListener('online', onlineHandler);
    window.addEventListener('pagehide', pageHideHandler);
    // Keep files still referenced by queued messages or by compact-chat
    // composer drafts (see chat-v2/unsent-recovery.ts).
    void createIndexedDbChatV2Outbox().list()
      .then((entries) => attachmentUploads.prune([
        ...entries.map((entry) => entry.attachments ?? []),
        ...allDraftAttachmentLists(conversationComposer().drafts),
      ]))
      .catch(() => undefined);
    scheduleHistorySectionDayRefresh();
    void reconcileChatNotifications();
    void refreshSearchHealth();

    void initialize();
    // Same-tab tap on the Chat tab:
    //   * Mobile: open the conversation list drawer so the user can
    //     switch conversations or start a new one without retyping.
    //   * Desktop: just scroll the timeline to the newest message.
    const unsubTabReset = onTabReset('/chat', () => {
      if (isMobileViewport()) {
        conversationFiltersOpen = false;
        mobileListOpen = true;
      } else {
        timelineSurface?.scrollToBottom(true);
      }
    });

    return () => {
      window.removeEventListener('keydown', handleTaskControlEscape);
      window.removeEventListener('keydown', handleTaskControlFocusBoundary, true);
      saveCurrentConversationView();
      mobileListOverlayCleanup?.();
      mobileListOverlayCleanup = null;
      stopInitialLoadTimeout();
      unsubscribeWs?.();
      unsubTabReset();
      if (conversationViewSaveTimer !== null) {
        window.clearTimeout(conversationViewSaveTimer);
        conversationViewSaveTimer = null;
      }
      flushSidebarDeviceCopies();
      stopHistorySectionDayTimer();
      if (visibilityHandler) {
        document.removeEventListener('visibilitychange', visibilityHandler);
      }
      if (focusHandler) {
        window.removeEventListener('focus', focusHandler);
      }
      if (pageShowHandler) {
        window.removeEventListener('pageshow', pageShowHandler);
      }
      if (onlineHandler) {
        window.removeEventListener('online', onlineHandler);
      }
      if (pageHideHandler) {
        window.removeEventListener('pagehide', pageHideHandler);
      }
      if (foregroundSyncTimer !== null) {
        window.clearTimeout(foregroundSyncTimer);
        foregroundSyncTimer = null;
      }
      clearControllerRecovery();
      clearConversationSwitchTimeout();
      for (const timer of chatV2CanonicalRecoveryTimers.values()) {
        window.clearTimeout(timer);
      }
      chatV2CanonicalRecoveryTimers.clear();
      chatV2CanonicalRecoveryCoalescer.clear();
      syncServiceWorkerActiveConversation(false);
    };
  });
</script>

{#snippet agentIdentity(location: 'header' | 'sidebar')}
  {#if currentConversation}
    {@const agent = conversationAgentForDisplay(currentConversation)}
    <div class="relative min-w-0 max-w-full">
      <Button variant="ghost" size="inline" class="max-w-full gap-1.5 rounded-lg px-1 py-0.5 text-muted hover:bg-surface-hover"
        onclick={() => { showAgentProfile = showAgentProfile === location ? null : location; }}>
        <AgentAvatar name={agent.display_name ?? agent.name} avatarUrl={agent.avatar_url ?? null} class="h-5 w-5" />
        <span class="truncate">{agent.display_name ?? agent.name}</span>
      </Button>
      {#if showAgentProfile === location}
        <DeferredView load={() => import('$lib/components/AgentProfilePopover.svelte')}
          label="Loading agent profile…" onCancel={() => { showAgentProfile = null; }}>
          {#snippet children(loaded)}
            <loaded.default {agent} onClose={() => { showAgentProfile = null; }} />
          {/snippet}
        </DeferredView>
      {/if}
    </div>
  {/if}
{/snippet}

{#snippet stepProfileControl()}
  {#if currentConversation}
    <!-- Lazy: the control is not on the chat critical path (bundle budget). -->
    {#await import('$lib/components/ConversationStepProfileControl.svelte') then { default: ConversationStepProfileControl }}
      <ConversationStepProfileControl conversation={currentConversation} busy={stepProfileChangeBusy}
        onchange={(stepProfileId) => void changeConversationStepProfile(stepProfileId)} />
    {/await}
  {/if}
{/snippet}

<!-- Header: identity plus the few facts that change how the chat behaves. Details live in the sidebar. -->
{#snippet conversationHeaderMetadata()}
  {#if currentConversation}
    {@const runtime = activeRuntimeModel()}
    {@const profileLabel = activeAgentProfileLabel() ?? runtime.model}
    <div class="flex min-w-0 flex-wrap items-center gap-2 text-sm text-muted" data-testid="conversation-metadata">
      {@render agentIdentity('header')}
      {#if currentConversation.remote_agent}
        <RemoteAgentLabel remote={currentConversation.remote_agent} named={false} />
        {#if currentConversation.remote_agent.project_id}
          <a class="min-w-0 rounded-full hover:underline" href={`/projects/${encodeURIComponent(currentConversation.remote_agent.project_id)}`} data-sveltekit-preload-data="off" data-testid="conversation-project-chip"><Badge class="max-w-[14rem] py-0.5"><bdi class="truncate">{currentConversation.remote_agent.project_name}</bdi></Badge></a>
        {/if}
      {:else}
      {#if profileLabel}
        <Tooltip text={runtimeProfileDetails(runtime)} placement="bottom">
          <Button variant="link" size="inline" aria-label={`Agent profile ${profileLabel}`} onclick={(event) => { if (!headerInfoOpen) toggleHeaderInfo(event); }}
            data-testid="chat-header-profile">
            <Badge class="max-w-[14rem] truncate border-blue-border bg-blue-subtle py-0.5 text-blue-tone">{profileLabel}</Badge>
          </Button>
        </Tooltip>
      {/if}
      <ConversationProjectControl
        conversation={currentConversation} {projects} busy={projectChangeBusy} compact
        onchangeProject={(projectId) => void changeConversationProject(projectId)}
        onchangeVisibility={(visibility) => void changeConversationVisibility(visibility)}
      />
      {#if currentConversation.step_profile_id}
        {@render stepProfileControl()}
      {/if}
      {/if}
    </div>
  {/if}
{/snippet}

{#snippet conversationSidebarMetadata()}
  {#if currentConversation}
    {@const conversation = currentConversation}
    <!-- Lazy: sidebar details are not on the chat critical path (bundle budget). -->
    {#await import('$lib/components/ConversationDetails.svelte') then { default: ConversationDetails }}
      <ConversationDetails
        sessionId={conversation.active_session_id} {sessionIdCopied}
        backingSessions={backingSessionBadge} profileLabel={activeAgentProfileLabel()}
        runtime={activeRuntimeModel()} channelLabel={conversationChannelLabel(conversation)}
        taskId={conversationTaskId(conversation)} oncopySessionId={() => void copySessionId()}
      >
        {#snippet identity()}{@render agentIdentity('sidebar')}{/snippet}
        {#snippet project()}
          {#if conversation.remote_agent}
            {#await import('$lib/components/shared-projects/ProjectChatVisibility.svelte') then { default: ProjectChatVisibility }}
              <ProjectChatVisibility {conversation} busy={projectChangeBusy} onchange={(visibility) => void changeConversationVisibility(visibility)} />
            {/await}
          {:else}
          <ConversationProjectControl
            {conversation} {projects} busy={projectChangeBusy}
            onchangeProject={(projectId) => void changeConversationProject(projectId)}
            onchangeVisibility={(visibility) => void changeConversationVisibility(visibility)}
          />
          {/if}
        {/snippet}
        {#snippet tools()}{#if conversation.remote_agent}On {conversation.remote_agent.instance}{:else}{@render stepProfileControl()}{/if}{/snippet}
      </ConversationDetails>
    {/await}
  {/if}
{/snippet}

<svelte:head>
  <title>{currentConversation ? `${conversationTitle(currentConversation)} · Chat · Cognis` : 'Chat · Cognis'}</title>
</svelte:head>

{#if timelineIdentityRequired}
  <div class="space-y-3 p-6" role="alert" data-testid="timeline-identity-required">
    <p>{timelineIdentityError}</p>
    <Button variant="secondary" disabled={recoveringTimelineOwner} onclick={recoverTimelineOwner}>Verify session and retry</Button>
  </div>
{:else if initializing && !conversationIdFromRoute()}
  <LoadingState label="Loading conversation" description="Fetching history, restoring workflow prompts, and preparing the live stream." />
{:else}
  <div
    bind:this={chatShellElement}
    class={`relative flex h-full min-h-0 min-w-0 flex-col overflow-hidden lg:flex-row ${isWindowMode ? '' : `gap-3 ${chatSidebarCollapsed ? '' : 'lg:gap-4'}`}`}
    data-testid="chat-shell"
    use:edgeSwipe={{ edge: 'left', onTrigger: handleChatLeftEdgeSwipe, disabled: $documentReturn !== null }}
    use:edgeSwipe={{
      edge: 'right',
      onTrigger: handleChatRightEdgeSwipe,
      disabled: !mobileListOpen,
    }}
  >
    {#if mobileListOpen && !isWindowMode}
      <button
        aria-label="Close conversation list"
        data-edge-swipe-surface="true"
        class="fixed inset-0 z-30 bg-scrim/80 backdrop-blur-sm lg:hidden"
        onclick={closeMobileList}
        type="button"
        transition:fade={{ duration: 180 }}
      ></button>
    {/if}

    <!--
      Sidebar: overlay card on mobile (needs its own chrome so it floats
      over the chat), flat column with a subtle right divider on lg+.
      Dropping the rounded card background on lg lets the conversation
      list feel like part of the page instead of a box inside a box.
    -->
    <!--
      Conversation list on mobile floats over the chat area as a card.
      Its top is pushed below the Dynamic Island by a generous 16px
      buffer on top of `env(safe-area-inset-top)` so notification
      banners and the status bar always have room above the card.
    -->
    <!--
      On mobile, the conversation list is a floating card. When closed it is
      translated off-screen. We also mark it `inert` so assistive technologies
      skip it entirely while it is hidden — this prevents the aside from
      appearing as an active landmark in the accessibility tree when the
      conversation is in focus.
    -->
    {#if !isWindowMode}
    <aside
      bind:this={conversationSidebar}
      data-find-scope
      aria-label="Conversation list"
      aria-modal={mobileListOpen ? 'true' : undefined}
      class={`chat-history-sidebar fixed left-3 right-3 top-[calc(1rem+var(--app-safe-area-top))] bottom-3 z-40 flex max-w-[22rem] min-h-0 flex-col rounded-[1.75rem] border border-separator bg-chrome/95 shadow-card backdrop-blur transition-transform duration-200 ease-out lg:static lg:right-auto lg:max-w-none lg:translate-x-0 lg:rounded-none lg:border-0 lg:border-r lg:border-separator lg:bg-transparent lg:shadow-none lg:backdrop-blur-0 ${chatSidebarCollapsed ? 'lg:hidden' : 'lg:flex'} ${mobileListOpen || conversationListIsPage ? 'translate-x-0' : '-translate-x-[120%] pointer-events-none lg:pointer-events-auto'}`}
      style:--chat-sidebar-width={`${chatSidebarWidth}px`}
      inert={(!mobileListOpen && !conversationListIsPage && isMobileViewport()) || undefined}
      role={mobileListOpen ? 'dialog' : undefined}
    >
      <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
      <div
        class="chat-sidebar-resizer touch-resize-handle touch-resize-handle--right absolute -right-1 top-0 z-30 hidden h-full w-2 cursor-col-resize touch-none focus-visible:bg-accent/40 lg:block"
        role="separator"
        tabindex="0"
        aria-label="Resize conversation history"
        aria-orientation="vertical"
        aria-valuemin={CHAT_SIDEBAR_MIN_WIDTH}
        aria-valuemax={CHAT_SIDEBAR_MAX_WIDTH}
        aria-valuenow={chatSidebarWidth}
        data-testid="chat-sidebar-resizer"
        onpointerdown={startChatSidebarResize}
        onkeydown={resizeChatSidebarWithKeyboard}
      ></div>
      <!-- Static top: filters -->
      <WaitingRefreshStatus
        error={waitingSnapshotScope === sidebarProjectionCacheKey() ? waitingLoadError : null}
        scope={sidebarProjectionCacheKey()}
        onRetry={() => void waitingReconciliation.request(
          sidebarProjectionCacheKey(), { manual: true, urgent: true },
        )}
      />
      <div class={`shrink-0 space-y-2 p-4 ${visibleAgentDirectChats.length > 0 ? 'pb-0 sm:pb-0' : 'pb-2 sm:pb-2'}`}>
        <div class="flex items-center justify-between gap-3 border-b border-separator pb-2" role="group" aria-label="Conversation controls">
          <div class="flex items-center gap-1">
            <Tooltip placement="bottom" text={conversationFiltersOpen ? 'Collapse filters' : 'Expand filters'} showOnTouch={false}>
              <button
                class={`grid h-9 w-9 place-items-center rounded-lg transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${conversationFiltersOpen ? 'bg-accent-subtle text-accent' : 'text-quiet hover:bg-surface-hover hover:text-accent'}`}
                type="button"
                aria-label={conversationFiltersOpen ? 'Collapse conversation filters' : 'Expand conversation filters'}
                aria-expanded={conversationFiltersOpen}
                onclick={() => (conversationFiltersOpen = !conversationFiltersOpen)}
              ><Filter class="h-4 w-4" /></button>
            </Tooltip>
            <Tooltip placement="bottom" text={conversationSearchOpen ? 'Collapse search' : 'Search conversations'} showOnTouch={false}>
              <button
                class={`grid h-9 w-9 place-items-center rounded-lg transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent ${conversationSearchOpen ? 'bg-accent-subtle text-accent' : 'text-quiet hover:bg-surface-hover hover:text-accent'}`}
                type="button"
                aria-label={conversationSearchOpen ? 'Collapse conversation search' : 'Expand conversation search'}
                aria-expanded={conversationSearchOpen}
                onclick={() => void toggleConversationSearch()}
              ><Search class="h-4 w-4" /></button>
            </Tooltip>
          </div>
          <div class="flex items-center gap-1">
            <Tooltip placement="bottom" text="Refresh conversations" showOnTouch={false}>
              <button
                class="grid h-9 w-9 place-items-center rounded-lg text-quiet transition hover:bg-surface-hover hover:text-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent disabled:cursor-not-allowed disabled:opacity-50"
                disabled={conversationListRefreshing || conversationListLoading}
                onclick={() => void forceRefreshConversationHistory()}
                type="button"
                aria-label="Refresh conversation history"
              ><RefreshCw class={`h-4 w-4 ${conversationListRefreshing ? 'animate-spin' : ''}`} /></button>
            </Tooltip>
            <Tooltip placement="bottom" text={`New conversation (${quickChatShortcutLabel()})`} showOnTouch={false}>
              <button
                 class="grid h-9 w-9 shrink-0 place-items-center rounded-lg border border-accent bg-accent-subtle text-accent transition hover:bg-surface-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent focus-visible:ring-offset-2 focus-visible:ring-offset-canvas disabled:cursor-not-allowed disabled:bg-raised disabled:text-quiet"
                disabled={newChatCreating}
                onclick={openNewConversationModal}
                type="button"
                aria-label="New conversation"
               ><Plus class="h-4 w-4" strokeWidth={2.5} /></button>
            </Tooltip>
            <button
              aria-label="Close conversation list"
              class="rounded-lg p-1.5 text-muted transition hover:bg-surface-hover hover:text-strong lg:hidden"
              type="button"
              onclick={closeMobileList}
            ><X class="h-4 w-4" /></button>
          </div>
        </div>

        {#if conversationSearchOpen}
          <form class="relative" onsubmit={(event) => { event.preventDefault(); void submitConversationSearch(); }}>
            <Search class="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-quiet" />
            <Input find={{ scopeOnly: !!currentConversation && !mobileListOpen }} id="conversation-sidebar-search" bind:value={conversationSearch} class="pl-9 pr-20" placeholder={searchEnabled ? 'Search conversations' : 'Filter by title'} />
            {#if conversationSearch}
              <button aria-label="Clear search" class="absolute right-10 top-1.5 rounded-lg p-1 text-quiet transition hover:bg-surface-hover hover:text-foreground" type="button" onclick={clearConversationSearch}>
                <X class="h-4 w-4" />
              </button>
            {/if}
            <button aria-label="Search conversations" class="absolute right-2 top-1.5 rounded-lg p-1 text-accent transition hover:bg-surface-hover hover:text-accent-hover disabled:text-quiet" type="submit" disabled={!searchEnabled || !conversationSearch.trim() || conversationSearchLoading}>
              <Search class={`h-4 w-4 ${conversationSearchLoading ? 'animate-pulse' : ''}`} />
            </button>
          </form>
          {#if !searchEnabled}
            <p class="text-xs text-quiet">Content search disabled; title search remains available.</p>
          {/if}
        {/if}

        {#if !sidebarProjectionLoaded && conversationListLoading}
          <div class="space-y-3">
            <p class="text-xs font-medium uppercase tracking-[0.25em] text-muted">Loading setup</p>
            <p class="text-sm leading-6 text-muted">Loading agents and conversations…</p>
          </div>
        {:else if sidebarProjectionFailed && agents.length === 0}
          <div class="space-y-3">
            <p class="text-xs font-medium uppercase tracking-[0.25em] text-muted">Setup unavailable</p>
            <p class="text-sm leading-6 text-muted">Could not load agents and setup state.</p>
            <Button class="w-full justify-center" size="sm" variant="secondary" onclick={() => void loadSidebarProjection({ manual: true })}>Retry</Button>
          </div>
        {:else if sidebarProjectionLoaded && agents.length === 0}
          <div class="space-y-3">
            <p class="text-xs font-medium uppercase tracking-[0.25em] text-muted">Setup incomplete</p>
            <p class="text-sm leading-6 text-muted">Create an agent to start chatting.</p>
            <Button class="w-full justify-center" size="sm" onclick={() => goto('/agents/new')}>Create agent</Button>
          </div>
        {:else if isLlmUnavailableForSetup()}
          <div class="space-y-3">
            <p class="text-xs font-medium uppercase tracking-[0.25em] text-muted">Setup incomplete</p>
            <p class="text-sm leading-6 text-muted">Configure an LLM provider first.</p>
            <Button class="w-full justify-center" size="sm" onclick={() => goto('/settings?tab=providers')}>Open provider settings</Button>
          </div>
        {:else}
          <div class={`${conversationFiltersOpen ? 'grid' : 'hidden'} grid-cols-1 gap-2 sm:grid-cols-2`}>
            <div class="relative">
              <label class="mb-1 block text-xs font-medium uppercase tracking-widest text-quiet" for="conversation-agent-filter">Agent</label>
              <button
                id="conversation-agent-filter"
                type="button"
                class="flex w-full items-center justify-between gap-2 rounded-lg border border-control-border bg-surface px-3 py-2 text-left text-xs font-medium text-foreground transition hover:border-border-strong"
                onclick={() => {
                  agentFilterDropdownOpen = !agentFilterDropdownOpen;
                  channelFilterDropdownOpen = false;
                }}
                aria-haspopup="listbox"
                aria-expanded={agentFilterDropdownOpen}
              >
                <span class="truncate">{selectedAgentFilterLabel()}</span>
                <ChevronDown class="h-3.5 w-3.5 shrink-0 text-quiet" />
              </button>
              {#if agentFilterDropdownOpen}
                <div class="absolute left-0 right-0 z-40 mt-1 max-h-64 overflow-y-auto rounded-xl border border-control-border bg-elevated p-1 shadow-xl shadow-black/40" role="listbox" aria-multiselectable="true">
                  <button
                    type="button"
                    class={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition ${selectedAgentIds.length === 0 ? 'bg-accent-subtle text-foreground' : 'text-secondary hover:bg-surface-hover hover:text-strong'}`}
                    onclick={() => { selectedAgentIds = []; void handleAgentFilterChange(); }}
                    aria-selected={selectedAgentIds.length === 0}
                    role="option"
                  >
                    <span class="grid h-4 w-4 shrink-0 place-items-center">{#if selectedAgentIds.length === 0}<Check class="h-3 w-3" />{/if}</span>
                    <span>All agents</span>
                  </button>
                  {#each activePrimaryAgents() as agent}
                    {@const selected = selectedAgentIds.includes(agent.agent_id)}
                    <button
                      type="button"
                      class={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition ${selected ? 'bg-accent-subtle text-foreground' : 'text-secondary hover:bg-surface-hover hover:text-strong'}`}
                      onclick={() => void toggleSelectedAgent(agent.agent_id)}
                      aria-selected={selected}
                      role="option"
                      title={agent.display_name ?? agent.name ?? agent.agent_id}
                    >
                      <span class="grid h-4 w-4 shrink-0 place-items-center">{#if selected}<Check class="h-3 w-3" />{/if}</span>
                      <AgentAvatar name={agent.display_name ?? agent.name ?? agent.agent_id} avatarUrl={agent.avatar_url ?? null} class="h-4 w-4" />
                      <span class="truncate">{agent.display_name ?? agent.name ?? agent.agent_id}</span>
                    </button>
                  {/each}
                </div>
              {/if}
            </div>

            <div class="relative">
              <label class="mb-1 block text-xs font-medium uppercase tracking-widest text-quiet" for="conversation-channel-filter">Channel</label>
              <button
                id="conversation-channel-filter"
                type="button"
                class="flex w-full items-center justify-between gap-2 rounded-lg border border-control-border bg-surface px-3 py-2 text-left text-xs font-medium text-foreground transition hover:border-border-strong"
                onclick={() => {
                  channelFilterDropdownOpen = !channelFilterDropdownOpen;
                  agentFilterDropdownOpen = false;
                }}
                aria-haspopup="listbox"
                aria-expanded={channelFilterDropdownOpen}
              >
                <span class="truncate">{selectedChannelFilterLabel()}</span>
                <ChevronDown class="h-3.5 w-3.5 shrink-0 text-quiet" />
              </button>
              {#if channelFilterDropdownOpen}
                <div class="absolute left-0 right-0 z-40 mt-1 max-h-64 overflow-y-auto rounded-xl border border-control-border bg-elevated p-1 shadow-xl shadow-black/40" role="listbox" aria-multiselectable="true">
                  <button
                    type="button"
                    class={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition ${selectedChannels.length === 0 ? 'bg-accent-subtle text-foreground' : 'text-secondary hover:bg-surface-hover hover:text-strong'}`}
                    onclick={() => { selectedChannels = []; void persistSelectedChannels(); }}
                    aria-selected={selectedChannels.length === 0}
                    role="option"
                  >
                    <span class="grid h-4 w-4 shrink-0 place-items-center">{#if selectedChannels.length === 0}<Check class="h-3 w-3" />{/if}</span>
                    <span>All channels</span>
                  </button>
                  {#each channelTypes() as ch}
                    {@const selected = selectedChannels.includes(ch)}
                    <button
                      type="button"
                      class={`flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition ${selected ? 'bg-accent-subtle text-foreground' : 'text-secondary hover:bg-surface-hover hover:text-strong'}`}
                      onclick={() => void toggleSelectedChannel(ch)}
                      aria-selected={selected}
                      role="option"
                    >
                      <span class="grid h-4 w-4 shrink-0 place-items-center">{#if selected}<Check class="h-3 w-3" />{/if}</span>
                      <span class="truncate">{channelDisplayLabel(ch)}</span>
                    </button>
                  {/each}
                </div>
              {/if}
            </div>
          </div>
          {#if conversationFiltersOpen && projects.length > 0}
            <div data-testid="conversation-project-filter">
              <label class="mb-1 block text-xs font-medium uppercase tracking-widest text-quiet" for="conversation-project-filter">Project</label>
              <select
                id="conversation-project-filter"
                class="w-full rounded-lg border border-control-border bg-surface px-3 py-2 text-xs font-medium text-foreground focus:border-accent"
                bind:value={selectedProjectId}
                onchange={() => void handleProjectFilterChange()}
              >
                <option value="">All projects</option>
                {#each projects.filter((project) => project.status === 'active') as project (project.project_id)}
                  <option value={project.project_id}>{project.name}</option>
                {/each}
              </select>
            </div>
          {/if}
          {#if conversationFiltersOpen}
            <label class="flex items-center gap-2 text-xs text-secondary">
              <input type="checkbox" bind:checked={includeSharedChats} onchange={() => void handleProjectFilterChange()} />
              Shared with me
            </label>
            <div class="grid grid-cols-3 gap-1.5 sm:gap-2">
              <Button size="sm" variant={selectedConversationStatus === 'active' ? 'primary' : 'secondary'} onclick={() => void setConversationStatusFilter('active')}>Active</Button>
              <Button size="sm" variant={selectedConversationStatus === 'starred' ? 'primary' : 'secondary'} onclick={() => void setConversationStatusFilter('starred')}>Starred</Button>
              <Button size="sm" variant={selectedConversationStatus === 'archived' ? 'primary' : 'secondary'} onclick={() => void setConversationStatusFilter('archived')}>Archived</Button>
            </div>
          {/if}
        {/if}

        {#if visibleAgentDirectChats.length > 0}
          <section class="border-b border-separator pb-0 pt-1" aria-labelledby="sidebar-agents-heading">
            <div class="mb-2 flex items-center justify-between px-1">
              <p id="sidebar-agents-heading" class="text-[10px] font-semibold uppercase tracking-[0.24em] text-muted">Agents</p>
            </div>
            <div class="flex gap-2 overflow-x-auto pb-1">
              {#each visibleAgentDirectChats as item}
                {@const conversation = item.conversation}
                {@const isActive = conversation.conversation_id === currentConversation?.conversation_id}
                   {@const inProgress = conversation.has_active_turn || (isActive && turnInProgress)}
                   {@const avatarState = conversationActivityState(conversation, {
                     open: isActive,
                     runtimeActive: inProgress,
                     backgroundWork: chatWorkItems,
                   })}
                {@const showAttentionDot = conversationShowsAttentionDot(conversation, isActive, inProgress)}
                {@const attentionDescription = conversationAttentionDescription(conversation)}
                 <a
                  class={`group flex min-w-[4.5rem] flex-col items-center gap-1 rounded-2xl px-2 py-1 transition ${isActive ? 'bg-accent-subtle text-strong' : 'text-secondary hover:bg-surface-hover'}`}
                  href={conversationUrl(conversation.conversation_id)}
                  onclick={closeMobileList}
                  aria-current={isActive ? 'page' : undefined}
                  aria-label={`Open direct chat with ${agentLabel(item.agent)}${isActive ? ', current conversation' : ''}${showAttentionDot ? `, ${attentionDescription}` : ''}`}
                  title={`Open direct chat with ${agentLabel(item.agent)}`}
                >
                  <ActivityAvatar
                    name={agentLabel(item.agent)}
                    avatarUrl={item.agent.avatar_url ?? null}
                    state={avatarState}
                    class="h-10 w-10 rounded-2xl"
                  />
                  <span class="max-w-[4rem] truncate text-center text-[11px] font-medium">{agentLabel(item.agent)}</span>
                </a>
              {/each}
            </div>
          </section>
        {/if}

      </div>

      <!-- Scrollable middle: conversation list -->
      <PullToRefresh
        class="min-h-0 flex-1 px-4 pb-2 pt-2"
        disabled={!isMobileViewport()}
        onRefresh={forceRefreshConversationHistory}
      >
        <div class="space-y-1 pb-3">
          {#if (conversationListLoading || conversationListRefreshing) && visibleConversationList.length === 0 && !(conversationSearchSubmitted && searchEnabled)}
            <div class="rounded-2xl border border-separator bg-surface/40 px-4 py-6 text-center text-sm text-muted">
              <RefreshCw class="mx-auto mb-2 h-4 w-4 animate-spin text-quiet" />
              Loading conversation history...
            </div>
          {/if}
          {#if conversationSearchSubmitted && conversationSearchLoading && searchEnabled}
            <p class="mb-3 rounded-2xl border border-separator px-4 py-4 text-center text-sm text-muted">
              Searching conversation history...
            </p>
          {:else if conversationSearchSubmitted && conversationSearchError && searchEnabled}
            <p class="mb-3 rounded-2xl border border-danger-border bg-danger-subtle px-4 py-4 text-center text-sm text-danger">
              {conversationSearchError}
            </p>
          {:else if conversationSearchSubmitted && conversationSearchResults.length > 0}
            <div class="mb-3 space-y-1">
              <p class="px-2 text-[10px] font-semibold uppercase tracking-[0.24em] text-quiet">Search results</p>
              {#each conversationSearchResults as result}
                {@const agent = searchResultAgent(result)}
                {@const canExpand = result.match_count > 1 && result.extra_matches.length > 0}
                {@const expanded = searchResultExpanded(result.intaris_session_id)}
                {@const resultTime = searchMatchTime(result.top_match)}
                <div class="rounded-xl transition hover:bg-surface-hover">
                  <div class="group flex items-start gap-3 rounded-xl px-3 py-2.5 text-left text-foreground transition hover:bg-surface-hover">
                    <button
                      class="flex min-w-0 flex-1 items-start gap-3 text-left"
                      type="button"
                      onclick={() => void openConversationSearchResult(result)}
                    >
                      <AgentAvatar name={agent?.display_name ?? agent?.name ?? result.agent_id} avatarUrl={agent?.avatar_url ?? null} class="h-8 w-8 shrink-0" />
                      <span class="min-w-0 flex-1">
                        <span class="block break-words text-sm font-medium text-strong">{searchResultConversationTitle(result)}</span>
                        <span class="mt-0.5 flex items-center gap-2">
                          <span class="truncate text-xs text-muted">{agent?.display_name ?? agent?.name ?? result.agent_id}</span>
                          {#if result.match_count > 1}
                            <span class="shrink-0 text-[10px] font-medium text-quiet">{result.match_count} matches</span>
                          {/if}
                          {#if resultTime}
                            <span class="shrink-0 text-[10px] text-quiet">{resultTime}</span>
                          {/if}
                          <span class="shrink-0 text-[10px] text-quiet">{searchMatchScore(result.top_match)}</span>
                        </span>
                        <span class="mt-1 line-clamp-2 text-xs leading-5 text-muted">{searchResultSnippet(result)}</span>
                      </span>
                    </button>
                    {#if canExpand}
                      <button
                        aria-label={expanded ? 'Collapse matches' : 'Expand matches'}
                        class="mt-1 shrink-0 rounded-lg p-1 text-quiet transition hover:bg-surface-hover hover:text-foreground"
                        type="button"
                        onclick={() => toggleSearchResultExpanded(result.intaris_session_id)}
                      >
                        {#if expanded}
                          <ChevronUp class="h-4 w-4" />
                        {:else}
                          <ChevronDown class="h-4 w-4" />
                        {/if}
                      </button>
                    {/if}
                  </div>
                  {#if expanded}
                    <div class="ml-11 mr-3 mb-2 space-y-1 border-l border-separator pl-2">
                      {#each result.extra_matches as match}
                        {@const matchTime = searchMatchTime(match)}
                        <button
                          class="block w-full rounded-lg px-2 py-1.5 text-left text-xs leading-5 text-muted transition hover:bg-surface-hover hover:text-foreground"
                          type="button"
                          onclick={() => void openConversationSearchResult(result, match)}
                        >
                          <span class="mb-0.5 block text-[10px] text-quiet">
                            {#if matchTime}{matchTime} · {/if}{searchMatchScore(match)}
                          </span>
                          <span>{searchMatchSnippet(match)}</span>
                        </button>
                      {/each}
                    </div>
                  {/if}
                </div>
              {/each}
            </div>
          {:else if conversationSearchSubmitted && !conversationSearchLoading && searchEnabled}
            <p class="mb-3 rounded-2xl border border-dashed border-control-border px-4 py-4 text-center text-sm text-muted">
              No content matches found.
            </p>
          {/if}

          {#if conversationSearchSubmitted && searchEnabled}
            <!-- Content search replaces the normal list; empty state is handled above. -->
          {:else}
            {#if conversationTitleSearchError}
            <p class="rounded-2xl border border-danger-border bg-danger-subtle px-4 py-4 text-center text-sm text-danger">
              {conversationTitleSearchError}
            </p>
            {/if}
            {#if visibleConversationList.length === 0 && !(conversationListLoading || conversationListRefreshing || conversationTitleSearchLoading) && !conversationTitleSearchError}
            <p class="rounded-2xl border border-dashed border-control-border px-4 py-6 text-center text-sm text-muted">
              No conversations found.
            </p>
            {:else if visibleConversationList.length > 0}
            {@const sidebarSectionsEnabled = $userPreferences.display.conversation_sidebar_sections}
            {#if sidebarSectionsEnabled && visibleConversationLanes.active.length > 0}
              <section class="mb-3 flex min-h-0 flex-col" aria-labelledby="sidebar-active-heading" data-testid="sidebar-conversations-active">
                <div id="sidebar-active-heading" class="mb-1 flex shrink-0 items-center justify-between gap-2 px-2 text-[10px] font-semibold uppercase tracking-[0.24em] text-info">
                  <span>Active</span>
                  <span class="rounded-full bg-info-subtle px-1.5 py-0.5 text-[9px] tabular-nums tracking-normal" aria-label={`${visibleConversationLanes.active.length} active conversations`}>
                    {visibleConversationLanes.active.length}
                  </span>
                </div>
                <div class="space-y-1">
                  {#each visibleConversationLanes.active as conversation (conversation.conversation_id)}
                    {@const agent = conversationAgentForDisplay(conversation)}
                    {@const isActive = conversation.conversation_id === currentConversation?.conversation_id}
                    {@const inProgress = conversation.has_active_turn || (isActive && turnInProgress)}
                    <SidebarConversationRow
                      {selectedProjectId} onToggleProject={toggleSidebarProject}
                      {conversation}
                      href={conversationUrl(conversation.conversation_id)}
                      agentName={agent?.display_name ?? agent?.name ?? conversation.agent_id}
                      agentAvatarUrl={agent?.avatar_url ?? null}
                      avatarState={conversationActivityState(conversation, { open: isActive, runtimeActive: inProgress, backgroundWork: chatWorkItems })}
                      active={isActive}
                      unread={conversation.has_unread && !isActive}
                      dense={$userPreferences.display.conversation_sidebar_dense}
                      canStar={canStarConversation(conversation)}
                      starBusy={starringConversationId === conversation.conversation_id}
                      todoProgress={conversationTodoProgressTodos(conversation)}
                      showTodoProgress={shouldShowConversationTodoProgress(conversation)}
                      contextBadge={isWebContextType(conversation.context?.type ?? 'web') ? null : conversationChannelLabel(conversation)}
                      onNavigate={closeMobileList}
                      onToggleStar={(event) => { event.preventDefault(); event.stopPropagation(); void toggleConversationStar(conversation); }}
                      onOpenAttention={openSidebarAttention}
                    />
                  {/each}
                </div>
              </section>
            {/if}
            {#if sidebarSectionsEnabled && visibleConversationLanes.waiting.length > 0}
              <section class="mb-3 flex min-h-0 flex-col" aria-labelledby="sidebar-waiting-heading" data-testid="sidebar-conversations-waiting">
                <div id="sidebar-waiting-heading" class="mb-1 flex shrink-0 items-center justify-between gap-2 px-2 text-[10px] font-semibold uppercase tracking-[0.24em] text-warning">
                  <span>Waiting</span>
                  <span class="rounded-full bg-warning-subtle px-1.5 py-0.5 text-[9px] tabular-nums tracking-normal" aria-label={`${visibleConversationLanes.waiting.length} waiting conversations`}>
                    {visibleConversationLanes.waiting.length}
                  </span>
                </div>
                <div class="space-y-1">
                  {#each visibleConversationLanes.waiting as conversation (conversation.conversation_id)}
                    {@const agent = conversationAgentForDisplay(conversation)}
                    {@const isActive = conversation.conversation_id === currentConversation?.conversation_id}
                    {@const inProgress = conversation.has_active_turn || (isActive && turnInProgress)}
                    <SidebarConversationRow
                      {selectedProjectId} onToggleProject={toggleSidebarProject}
                      {conversation}
                      href={conversationUrl(conversation.conversation_id)}
                      agentName={agent?.display_name ?? agent?.name ?? conversation.agent_id}
                      agentAvatarUrl={agent?.avatar_url ?? null}
                      avatarState={conversationActivityState(conversation, { open: isActive, runtimeActive: inProgress, backgroundWork: chatWorkItems })}
                      active={isActive}
                      unread={conversation.has_unread && !isActive}
                      dense={$userPreferences.display.conversation_sidebar_dense}
                      waitingReason={dashboardConversationWaitingReason(conversation)}
                      canStar={canStarConversation(conversation)}
                      starBusy={starringConversationId === conversation.conversation_id}
                      todoProgress={conversationTodoProgressTodos(conversation)}
                      showTodoProgress={shouldShowConversationTodoProgress(conversation)}
                      contextBadge={isWebContextType(conversation.context?.type ?? 'web') ? null : conversationChannelLabel(conversation)}
                      onNavigate={closeMobileList}
                      onToggleStar={(event) => { event.preventDefault(); event.stopPropagation(); void toggleConversationStar(conversation); }}
                      onOpenAttention={openSidebarAttention}
                    />
                  {/each}
                </div>
              </section>
            {/if}
            {#if !sidebarSectionsEnabled || visibleHistorySections.length > 0}
            <section aria-labelledby={sidebarSectionsEnabled ? 'sidebar-history-heading' : undefined} data-testid="sidebar-conversations-history">
              {#if sidebarSectionsEnabled}
              <p id="sidebar-history-heading" class="mb-1 shrink-0 px-2 text-[10px] font-semibold uppercase tracking-[0.24em] text-muted">History</p>
              {/if}
              <div class="space-y-1">
            {#each (sidebarSectionsEnabled ? visibleHistorySections : visibleConversationSections) as section (section.key)}
              <section class="space-y-1" aria-labelledby={`history-section-${section.key}`}>
                <p id={`history-section-${section.key}`} class="sticky top-0 z-10 py-0.5 pr-2 text-right text-[10px] font-medium italic tracking-wide text-muted first:mt-0">{section.label}</p>
                {#each section.conversations as conversation (conversation.conversation_id)}
                  {@const agent = conversationAgentForDisplay(conversation)}
                  {@const isActive = conversation.conversation_id === currentConversation?.conversation_id}
                  {@const inProgress = conversation.has_active_turn || (isActive && turnInProgress)}
                  <SidebarConversationRow
                    {selectedProjectId} onToggleProject={toggleSidebarProject}
                    {conversation}
                    href={conversationUrl(conversation.conversation_id)}
                    agentName={agent?.display_name ?? agent?.name ?? conversation.agent_id}
                    agentAvatarUrl={agent?.avatar_url ?? null}
                    avatarState={conversationActivityState(conversation, { open: isActive, runtimeActive: inProgress, backgroundWork: chatWorkItems })}
                    active={isActive}
                    unread={conversation.has_unread && !isActive}
                    dense={$userPreferences.display.conversation_sidebar_dense}
                    canStar={canStarConversation(conversation)}
                    starBusy={starringConversationId === conversation.conversation_id}
                    todoProgress={conversationTodoProgressTodos(conversation)}
                    showTodoProgress={shouldShowConversationTodoProgress(conversation)}
                    contextBadge={isWebContextType(conversation.context?.type ?? 'web') ? null : conversationChannelLabel(conversation)}
                    onNavigate={closeMobileList}
                    onToggleStar={(event) => { event.preventDefault(); event.stopPropagation(); void toggleConversationStar(conversation); }}
                    onOpenAttention={openSidebarAttention}
                  />
                {/each}
              </section>
            {/each}
                {#if visibleConversationsHaveMore}
                  <div class="flex h-8 items-center justify-center" use:observeConversationListEnd role="status" aria-live="polite">
                    {#if conversationListLoading || conversationTitleSearchLoading}
                      <RefreshCw class="h-4 w-4 animate-spin text-quiet" />
                      <span class="sr-only">Loading more conversations</span>
                    {/if}
                  </div>
                {/if}
              </div>
            </section>
            {/if}
            {/if}
          {/if}

          {#if visibleConversationsHaveMore && $userPreferences.display.conversation_sidebar_sections && visibleHistorySections.length === 0}
            <div class="flex h-8 items-center justify-center" use:observeConversationListEnd role="status" aria-live="polite">
              {#if conversationListLoading || conversationTitleSearchLoading}
                <RefreshCw class="h-4 w-4 animate-spin text-quiet" />
                <span class="sr-only">Loading more conversations</span>
              {/if}
            </div>
          {/if}
        </div>
      </PullToRefresh>

    </aside>
    {#if selectedSidebarAttentionId}
      {@const attentionId = selectedSidebarAttentionId}
      <DeferredView load={loadAttentionActionDialog} label="Loading action…" overlay onCancel={closeSidebarAttention}>
        {#snippet children(AttentionActionDialog)}
          <AttentionActionDialog
            actionId={attentionId}
            title={selectedSidebarAttentionTitle}
            onClose={closeSidebarAttention}
            onSettled={sidebarAttentionSettled}
            onUnavailable={sidebarAttentionUnavailable}
          />
        {/snippet}
      </DeferredView>
    {/if}
    {/if}

    <!--
      Main chat area: flat column directly on the page background. The
      previous lg: card with border/backdrop-blur/shadow created a
      redundant dark container inside the app frame. Content hierarchy
      is established by the header border-b, the message list, and the
      composer border-t — no extra wrapper needed.
    -->
    <!-- svelte-ignore a11y_no_static_element_interactions -->
    <section
      class={`app-keyboard-avoiding-chat relative min-h-0 min-w-0 flex-1 bg-transparent ${inspectorPinned && !appContactBindingId(currentConversation) ? 'grid grid-cols-[minmax(32rem,1fr)_auto] grid-rows-[auto_auto_minmax(0,1fr)]' : 'flex flex-col'}`}
      data-testid="chat-main" data-find-container
      inert={(mobileListOpen && !isWindowMode && isMobileViewport()) || undefined}
      use:keyboardAvoidance
      ondragenter={(event) => { event.preventDefault(); dragDepth += 1; }}
      ondragleave={(event) => { event.preventDefault(); dragDepth = Math.max(0, dragDepth - 1); }}
      ondragover={(event) => event.preventDefault()}
      ondrop={(event) => {
        event.preventDefault();
        dragDepth = 0;
        // Dropped files join the shared composer's attachments.
        const files = event.dataTransfer?.files;
        if (files?.length) pageComposer?.addFiles(Array.from(files));
      }}
    >
      {#if appContactBindingId(currentConversation)}
        {#key currentConversation?.conversation_id}
          <DeferredView load={() => import('$lib/components/AppContactChat.svelte')} label="Loading contact chat…">
          {#snippet children(loaded)}
          <loaded.default
            contactId={appContactBindingId(currentConversation) ?? ''}
            agent={currentConversation ? conversationAgentForDisplay(currentConversation) : null}
            onOpenSidebar={() => { mobileListOpen = true; }}
          />
          {/snippet}
          </DeferredView>
        {/key}
      {:else}
      {#if switchingConversation}
        <div class="pointer-events-none absolute inset-0 z-20 bg-canvas/35 backdrop-blur-[1px]"></div>
      {/if}
      {#if dragDepth > 0 && pageComposer}
        <div class="pointer-events-none absolute inset-0 z-50 flex items-center justify-center rounded-3xl border-2 border-dashed border-accent bg-accent-subtle backdrop-blur-sm">
          <div class="rounded-2xl bg-elevated/90 px-6 py-4 text-center">
            <p class="text-lg font-medium text-accent">Drop files here to attach</p>
            <p class="mt-1 text-sm text-muted">Images, PDFs, audio, and other files</p>
          </div>
        </div>
      {/if}
      {#if !navigation.selected}
      <!-- Shared CSS assigns status clearance to this header in mobile standalone
           mode and to the route frame otherwise. -->
      <div
        class="app-keyboard-stable-header chat-header-shell relative z-20 border-b border-separator px-2.5 py-1 sm:px-3 sm:py-1.5 lg:px-4 lg:py-1.5"
        style="padding-left: max(0.625rem, env(safe-area-inset-left)); padding-right: max(0.625rem, env(safe-area-inset-right));"
        data-testid="chat-header" data-find-toolbar
      >
        <div class="flex min-w-0 items-center gap-1.5 sm:items-start sm:justify-between sm:gap-3">
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-2">
              <!--
                Desktop-only toggle for the conversation sidebar. Sits in
                the top-left corner of the chat header, next to the
                title, so both states (expand / collapse) appear in the
                same place instead of the expand button living in the
                header while the collapse button hid in the sidebar
                footer.
              -->
              {#if !isWindowMode}
              <button
                class="hidden rounded-lg p-1.5 text-muted transition hover:bg-surface-hover hover:text-strong lg:inline-flex"
                onclick={toggleChatSidebar}
                type="button"
                title={chatSidebarCollapsed ? 'Show conversations' : 'Hide conversations'}
                aria-label={chatSidebarCollapsed ? 'Show conversations' : 'Hide conversations'}
              >
                {#if chatSidebarCollapsed}
                  <ChevronsRight class="h-4 w-4" />
                {:else}
                  <ChevronsLeft class="h-4 w-4" />
                {/if}
              </button>
              {/if}
              <div class="flex items-center gap-1.5 lg:hidden">
                {#if !isWindowMode}
                  <button type="button" class="flex h-11 w-10 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-surface-hover hover:text-foreground focus-visible:ring-2 focus-visible:ring-accent"
                    aria-label="Navigation" title="Navigation" onclick={requestOpenMobileNav}>
                    <svg class="h-5 w-5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16" /></svg>
                  </button>
                  {#if returnParentId}
                  <Button variant="ghost" size="icon" class="h-11 w-10 shrink-0 text-muted" data-testid="chat-return"
                    aria-label="Back to the parent conversation" title="Back to the parent conversation" onclick={leaveForParent}>
                    <ArrowLeft class="h-4 w-4" />
                  </Button>
                  {:else if $documentReturn}
                  <!-- Opened from another page (the dashboard on a phone): back returns there. -->
                  <Button variant="ghost" size="icon" class="h-11 w-10 shrink-0 text-muted" data-testid="chat-return"
                    aria-label={`Back to ${documentReturnLabel($documentReturn.href)}`} title={`Back to ${documentReturnLabel($documentReturn.href)}`} onclick={leaveChat}>
                    <ArrowLeft class="h-4 w-4" />
                  </Button>
                  {:else}
                  <button type="button" aria-label="Open conversations" class="flex h-11 w-10 shrink-0 items-center justify-center rounded-lg text-muted hover:bg-surface-hover hover:text-foreground" onclick={openMobileList}>
                    <ArrowLeft class="h-4 w-4" />
                  </button>
                  {/if}
                {/if}
              </div>
              <!-- Editable title -->
              {#if editingTitle}
                <!-- svelte-ignore a11y_autofocus -->
                <div class="flex min-w-0 flex-1 items-center gap-1.5" onfocusout={handleTitleFocusOut}>
                  {#if currentConversation && !isAgentDirectConversation(currentConversation)}
                    <ConversationIconButton
                      icon={currentConversation.icon ?? null}
                      title={editTitleValue || currentConversation.title}
                      onOpenChange={(open) => { titleIconPickerOpen = open; }}
                      onChange={saveIcon}
                    />
                  {/if}
                  <input
                    class="min-w-0 flex-1 rounded-lg border border-accent bg-surface px-2 py-1 text-lg font-semibold text-strong focus:outline-none focus:ring-1 focus:ring-accent sm:text-xl"
                    bind:value={editTitleValue}
                    onkeydown={handleTitleKeydown}
                    autofocus
                  />
                  <button
                    class="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-control-border text-muted transition hover:bg-surface-hover hover:text-accent disabled:cursor-not-allowed disabled:opacity-50"
                    onpointerdown={handleTitleRefreshPointerDown}
                    onclick={() => void refreshTitleSuggestion()}
                    type="button"
                    title="Load latest Intaris title"
                    aria-label="Load latest Intaris title"
                    disabled={titleSuggestionLoading}
                  >
                    <RefreshCw class={`h-4 w-4 ${titleSuggestionLoading ? 'animate-spin' : ''}`} />
                  </button>
                </div>
              {:else}
                <div class="flex min-w-0 flex-1 flex-col justify-center">
                  <!-- The conversation title is the page heading. -->
                  <h1 class="flex min-w-0 items-center gap-1.5">
                  {#if currentConversation && !isAgentDirectConversation(currentConversation)}
                    <TopicIcon icon={currentConversation.icon} title={currentConversation.title} />
                  {/if}
                  <button
                    class="min-w-0 truncate text-left text-[15px] font-semibold leading-5 text-strong transition hover:text-accent sm:text-lg sm:leading-6"
                    onclick={startEditTitle}
                    type="button"
                    title={currentConversation ? `${conversationTitle(currentConversation)} - click to edit title` : 'Click to edit title'}
                  >
                    {currentConversation ? conversationTitle(currentConversation) : 'Conversation'}
                  </button>
                  </h1>
                  {#if currentConversation?.remote_agent}
                    <!-- Wider headers name it in the row below. -->
                    <span class="min-w-0 sm:hidden"><RemoteAgentLabel remote={currentConversation.remote_agent} /></span>
                  {:else if currentConversation}<ManagedChannelBadge conversation={currentConversation} />{/if}
                  {#if currentConversation}
                    <span
                      class="truncate text-[10px] font-medium uppercase leading-4 tracking-[0.12em] text-quiet sm:hidden"
                      role="status"
                      aria-live="polite"
                    >
                      {mobileConversationStatusLabel(
                        currentConversation.status,
                        turnInProgress,
                        hasVisiblePending,
                      )}
                    </span>
                  {/if}
                </div>
              {/if}
              {#if conversationYoloEnabled(currentConversation, currentConversation ? conversationAgent(currentConversation) ?? null : null)}
                <span
                  class="shrink-0 rounded-full border border-warning-border bg-warning-subtle px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide text-warning"
                  role="status"
                  title="Dangerous: Intaris still evaluates and audits calls, but policy may allow evaluated denials."
                  data-testid="chat-header-yolo-badge"
                >Yolo mode</span>
              {/if}
            </div>

            <!-- Sub-header info row -->
            <div class="chat-header-meta mt-1.5 hidden items-center justify-between gap-3 text-sm text-muted sm:flex">
              {@render conversationHeaderMetadata()}
            </div>

          </div>

          <!--
            Keep mobile actions in the title row. The 44px targets stay
            touch-safe without creating a second info-only header band.
          -->
          <div data-find-actions class="flex shrink-0 items-center gap-0 sm:items-start sm:gap-2" data-testid="chat-header-controls"
            use:findTarget={{
              primary: true, enabled: !!currentConversation, identity: () => currentConversation?.conversation_id,
              open: async () => await timelineSurface?.openFind() ?? null,
            }}>
            {#if isTaskControlMode && !isStandalonePwa}
              <Button variant="ghost" size="glyph" onclick={requestTaskAgentDockMinimize} title="Return to task" aria-label="Return to task">
                <X />
              </Button>
            {/if}
            {#if !isWindowMode && canOpenAuxiliaryWindow}
              <Button variant="ghost" size="glyph" class="hidden sm:inline-flex" onclick={openCurrentConversationInSeparateWindow}
                title="Open in separate window" aria-label="Open conversation in separate window" disabled={!currentConversation}>
                <ExternalLink />
              </Button>
            {/if}
            <ChatHeaderActions conversation={currentConversation} keepInDock={!isTaskControlMode}
              origin={isTaskControlMode ? null : conversationOrigin(currentConversation)}
              searchOpen={chatSearchOpen}
              onToggleSearch={() => { if (chatSearchOpen) timelineSurface?.closeSearch(); else timelineSurface?.openSearch(); }}
              onOpenSearch={() => timelineSurface?.openSearch()}
              comments={commentWorkspace}
              infoOpen={headerInfoOpen} infoLoading={sessionInfoLoading} infoControls="conversation-info-drawer" onToggleInfo={toggleHeaderInfo} />
          </div>
        </div>
      </div>

      {/if}

      {#if currentConversation && ($commentState.active || $commentState.list)}
        <DeferredView load={() => import('$lib/components/feedback/FeedbackConversationWorkspace.svelte')} label="Loading comments…">
          {#snippet children(loaded)}<loaded.default workspace={commentWorkspace} conversationId={currentConversation!.conversation_id} viewport={timelineEl} />{/snippet}
        </DeferredView>
      {/if}

      {#if currentConversation}
        {@const shownConversation = currentConversation}
        <ConversationInfoDrawer
          open={headerInfoOpen}
          presentation={inspectorPresentation}
          width={effectiveInspectorWidth}
          onWidthChange={(width) => conversationInfoDrawer.setWidth(width, false)}
          onWidthCommit={(width) => conversationInfoDrawer.setWidth(width)}
           onFocusChange={setInspectorFocus}
           onClose={() => closeHeaderInfo(true)}
         >
           {#snippet header()}
               <div class="min-w-0 flex-1">
                 <h2 id="conversation-info-heading" class="sr-only">Conversation inspector</h2>
                 <InspectorTabStrip
                   activeTab={inspectorTab}
                   idPrefix="conversation-info"
                   testIdPrefix="conversation-info"
                   onChange={selectInspectorTab}
                 />
               </div>
           {/snippet}
           {@const rootUsage = activeContextUsage()}
           <DeferredView load={loadInspectorTabs} label="Loading inspector…">
             {#snippet children(Inspector)}
               <Inspector
                 bind:this={pageInspector}
                 bind:activeTab={() => inspectorTab, selectInspectorTab}
                 tabStrip={false}
                 idPrefix="conversation-info"
                 testIdPrefix="conversation-info"
                 scope={navigation.scope}
                 treeScope={conversationTimelineScope(shownConversation.conversation_id)}
                 sessionId={navigation.selected?.sessionId ?? shownConversation.active_session_id ?? ''}
                 {agents}
                 initialTab={inspectorTab}
                 narrow={inspectorPresentation === 'overlay'}
                 {runtimeActiveSessionIds}
                 contextUsage={navigation.selected ? openedDiagnostics.contextUsage : rootUsage}
                 diagnosticsFreshness={navigation.selected
                   ? openedDiagnostics.freshness
                   : diagnosticsFreshness(rootUsage, null, $socketState.status === 'connected')}
                 sessionDetail={navigation.selected ? undefined : sessionInfo}
                 sessionDetails={inspectorSessionDetails(shownConversation)}
                 diagnosticStore={() => navigation.selected ? openedSession?.diagnosticStore() ?? null : chatV2Store}
                 onSourceFocus={requestWorkSourceFocus}
                 onViewSession={viewSession}
               >
                 {#snippet lead()}
                   {#if navigation.selected}
                      {@const opened = navigation.selected}
                      <SelectedSessionLead title={opened.title} node={opened.node} {agents} onBack={() => { void navigation.back(); }} />
                   {:else}
                     <section class="mb-4 min-w-0 border-b border-separator pb-4" aria-label="Conversation details" data-testid="conversation-sidebar-metadata">
                       <h3 class="mb-2 text-xs font-semibold uppercase tracking-widest text-quiet">Conversation</h3>
                       {@render conversationSidebarMetadata()}
                     </section>
                     {#if inspectorTab === 'session'}
                       {#if !sessionInfo && latestRuntimeSelection && latestRuntimeSelection.sessionId === currentConversation?.active_session_id}
                         {@const selection = latestRuntimeSelection.selection}
                         <section class="text-xs text-secondary" data-testid="pending-session-selected-runtime">
                           <p>Selected for next message</p>
                           <p>Profile: {selection.profile_id}</p>
                           <p>Model: {selection.provider_id ? `${selection.provider_id}/` : ''}{selection.model ?? 'Provider default'}</p>
                           <p>Thinking: {selection.reasoning_effort ?? 'Default'}</p>
                         </section>
                       {/if}
                       {#if sessionInfoLoading && !sessionInfo}
                         <p class="text-xs text-quiet">Loading session details…</p>
                       {:else if !sessionInfo}
                         <p class="text-xs text-quiet">Unable to load session details.</p>
                       {/if}
                     {/if}
                   {/if}
                 {/snippet}
               </Inspector>
             {/snippet}
           </DeferredView>
        </ConversationInfoDrawer>
      {/if}

      <div
        class:contents={!navigation.selected}
        class:hidden={Boolean(navigation.selected)}
        inert={navigation.selected ? true : undefined}
        aria-hidden={navigation.selected ? 'true' : undefined}
        data-testid="parent-chat-surface"
      >
      <!-- Message area + composer -->
      <div class="col-start-1 row-start-3 flex min-h-0 min-w-0 flex-1 flex-col overflow-x-hidden">
        <div class="shrink-0 space-y-2 px-3 empty:hidden">
        <ProviderUnavailableNotices />

        {#if showPushPrompt}
          <div class="rounded-2xl border border-info-border bg-info-subtle px-4 py-3 text-sm text-foreground">
            <div class="flex flex-wrap items-center justify-between gap-3">
              <div class="min-w-0 flex-1">
                <p class="font-medium">Native notifications</p>
                <p class="mt-1 text-secondary">{pushPromptText()}</p>
                {#if pushPromptError}
                  <p class="mt-2 text-xs text-danger">{pushPromptError}</p>
                {/if}
                {#if pushDeliveryError}
                  <p class="mt-2 break-words font-mono text-xs text-warning">Last delivery error: {pushDeliveryError}</p>
                {/if}
                <button class="mt-2 text-xs font-medium text-accent hover:text-accent-hover underline-offset-4 hover:underline" type="button" onclick={() => goto('/settings?tab=notifications')}>
                  Manage in Settings
                </button>
              </div>
              <div class="flex shrink-0 items-center gap-2">
                {#if !needsIosHomeScreenInstall()}
                  <Button size="sm" variant="secondary" disabled={pushPromptBusy} onclick={() => void enableChatNotifications()}>
                    {pushPromptBusy ? 'Enabling…' : 'Enable'}
                  </Button>
                {/if}
                <button
                  aria-label="Dismiss notification prompt"
                  class="inline-flex h-8 w-8 items-center justify-center rounded-lg text-foreground transition hover:bg-surface-hover"
                  onclick={() => {
                    pushPromptDismissed = true;
                    setWebPushPromptDismissed(true);
                  }}
                  type="button"
                >
                  <X class="h-4 w-4" />
                </button>
              </div>
            </div>
          </div>
        {/if}

        {#if retryWaitingTurn}
          <div class="rounded-2xl border border-warning-border bg-warning-subtle px-3 py-3 text-sm text-warning">
            <p>
              Waiting to retry at {new Date(retryWaitingTurn.retry_at ?? '').toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
              because {retryWaitingTurn.retry_reason === 'rate_limit' ? 'the provider rate-limited this turn' : 'the provider requested a retry'}.
              {#if queuedCount > 0}
                {queuedCount} later message{queuedCount === 1 ? ' is' : 's are'} queued behind it.
              {/if}
            </p>
            {#if retryWaitingTurn.retry_reason === 'rate_limit' && currentConversation && !isReadOnly(currentConversation)}
              {@const retryConversationId = currentConversation.conversation_id}
              <DeferredView load={loadRateLimitProviderSwitch} label="Loading providers…">
                {#snippet children(RateLimitProviderSwitch)}
                  <RateLimitProviderSwitch
                    conversationId={retryConversationId}
                    turnId={retryWaitingTurn.turn_id}
                    providerId={retryWaitingTurn.provider_id ?? null}
                    model={retryWaitingTurn.model ?? null}
                    retryAt={retryWaitingTurn.retry_at ?? null}
                    onResponse={async (response) => {
                      if (currentConversation?.conversation_id === retryConversationId) await applyCommandResponse(response);
                    }}
                  />
                {/snippet}
              </DeferredView>
            {/if}
          </div>
        {/if}

        {#if error && !failedTurnRecovery && !lastRecoverableTurnId}
          <div class="rounded-2xl border border-danger-border bg-danger-subtle px-3 py-3 text-sm text-danger">
            <div class="flex flex-wrap items-center justify-between gap-3">
              <p class="min-w-0 flex-1 break-words">{error}</p>
              <div class="flex shrink-0 items-center gap-2">
                {#if lastRecoverableTurnId}
                  <Button size="sm" variant="secondary" onclick={retryLastTurn}>Retry</Button>
                {/if}
                <button
                  aria-label="Dismiss error"
                  class="inline-flex h-8 w-8 items-center justify-center rounded-lg text-danger transition hover:bg-surface-hover"
                  onclick={() => { error = ''; lastRecoverableMessage = ''; lastRecoverableTurnId = null; }}
                  type="button"
                >
                  <X class="h-4 w-4" />
                </button>
              </div>
            </div>
          </div>
        {/if}

        {#if failedTurnRecovery}
          <RecoveryBanner message={failedTurnRecovery.message} actionLabel="Retry failed turn" onRetry={continueFailedTurn}>
            {#if failedTurnRecovery.providerId && failedTurnRecovery.model && currentConversation}
              {@const retryConversationId = currentConversation.conversation_id}
              <DeferredView load={loadRateLimitProviderSwitch} label="Loading providers…">
                {#snippet children(RateLimitProviderSwitch)}
                  <RateLimitProviderSwitch
                    conversationId={retryConversationId}
                    turnId={failedTurnRecovery.turnId}
                    providerId={failedTurnRecovery.providerId ?? null}
                    model={failedTurnRecovery.model ?? null}
                    onResponse={async (response) => {
                      if (currentConversation?.conversation_id === retryConversationId) await applyCommandResponse(response);
                    }}
                  />
                {/snippet}
              </DeferredView>
            {/if}
          </RecoveryBanner>
        {:else if error && lastRecoverableTurnId && !turnInProgress && !awaitingAssistantStart}
          <RecoveryBanner message={error} onRetry={retryLastTurn} />
        {/if}

        {#if initialLoadTimedOut && !currentConversation && !error && !connectivityOwnsNotices}
          <div class="rounded-2xl border border-info-border bg-info-subtle px-4 py-4 text-sm text-foreground">
            <div class="flex flex-wrap items-center justify-between gap-3">
              <div>
                <p class="font-medium">Still loading conversation</p>
                <p class="mt-1 text-secondary">History or live session setup is taking longer than expected.</p>
              </div>
              <div class="flex gap-2">
                <Button size="sm" variant="secondary" onclick={() => void openConversation(conversationIdFromRoute())}>Retry</Button>
                <Button size="sm" variant="secondary" onclick={() => goto('/settings/system')}>Diagnostics</Button>
              </div>
            </div>
          </div>
        {/if}

        {#if controllerRecoveryPending && (criticalEventStoreError || !connectivityOwnsNotices)}
          <div class={criticalEventStoreError
            ? 'rounded-2xl border border-danger-border bg-danger-subtle px-4 py-3 text-sm text-danger'
            : 'rounded-2xl border border-info-border bg-info-subtle px-4 py-3 text-sm text-foreground'}>
            <div class="flex flex-wrap items-center justify-between gap-3">
              <p>
                {criticalEventStoreError
                  ? `Critical service failure: ${criticalEventStoreError}. Cognis cannot load authoritative conversation history.`
                  : shouldContinueControllerRecovery(controllerRecoveryAttempts)
                  ? 'Controller is reconnecting. Your saved conversation remains visible and updates will retry automatically.'
                  : 'Controller is still unavailable. Your saved conversation remains visible; retry when it is back.'}
              </p>
              <Button size="sm" variant="secondary" onclick={() => void retryControllerRecoveryNow()}>Retry now</Button>
            </div>
          </div>
        {/if}

        {#if sessionsError && !isPreSessionConversation && !controllerRecoveryPending && !connectivityOwnsNotices}
          <div class="rounded-2xl border border-info-border bg-info-subtle px-3 py-3 text-sm text-foreground">
            <div class="flex flex-wrap items-center justify-between gap-3">
              <p>Session details are temporarily unavailable: {sessionsError}</p>
              <Button size="sm" variant="secondary" onclick={retryConversationSubloads}>Retry</Button>
            </div>
          </div>
        {/if}

        {#if historyError && !isPreSessionConversation && !controllerRecoveryPending && !connectivityOwnsNotices}
          <div class="rounded-2xl border border-info-border bg-info-subtle px-4 py-3 text-sm text-foreground">
            <div class="flex flex-wrap items-center justify-between gap-3">
              <p>{historyError}</p>
              <Button size="sm" variant="secondary" onclick={retryConversationSubloads}>Retry history</Button>
            </div>
          </div>
        {/if}

        {#if cachedRefreshBannerVisible && cachedConversationRefreshing && currentConversation && !historyError && !sessionsError && !connectivityOwnsNotices}
          <div class="rounded-2xl border border-info-border bg-info-subtle px-3 py-2 text-sm text-foreground">
            <div class="flex items-center gap-2">
              <RefreshCw class="h-3.5 w-3.5 animate-spin" />
              <span>Showing cached conversation, refreshing latest messages…</span>
            </div>
          </div>
        {/if}
        </div>

        <!-- The transcript; requests waiting for the user float over its bottom edge, as in every window and panel. -->
        <div class="relative isolate flex min-h-0 min-w-0 flex-1 flex-col">
        <SurfaceTimeline
          bind:this={timelineSurface}
          bind:viewportElement={timelineEl}
          bind:positionSettled={timelineInitialPositionSettled}
          bind:searchOpen={chatSearchOpen}
          store={chatV2Store}
          timeline={() => timelineController}
          items={renderableVisibleItems}
          shows={item => isRenderableTimelineItem(item) && !isPinnedTransientNotice(item)}
          scope={currentConversation ? conversationTimelineScope(currentConversation.conversation_id) : null}
          generation={() => conversationLoadRequestId}
          viewportStates={timelineViewportStates}
          hidden={Boolean(navigation.selected)}
          ready={Boolean(currentConversation) && !conversationSubloadsLoading}
          holdRows={!currentConversation && !error}
          agent={currentConversation ? conversationAgentForDisplay(currentConversation) : null}
          preferences={$userPreferences}
          observe={footerChromeEl}
          serverSearch={searchConversationHistory}
          searchSeed={chatSearchSeed}
          onViewSession={viewSession}
          onOpenWork={(category, sessionId, path, sourceItemId) => openInspectorWork(category, path && sourceItemId ? { workItemId: sourceItemId, files: [{ path }] } : undefined, sessionId)}
          onHandoffConversation={startHandoffConversation}
          onProviderSwitchResponse={currentConversation && !isReadOnly(currentConversation)
            ? async (response) => {
              if (response.conversation_id === currentConversation?.conversation_id) await applyCommandResponse(response);
            } : undefined}
          onPointerDown={() => { if (inspectorPresentation === 'overlay') closeHeaderInfo(false); }}
          onBackfill={() => { applyChatV2StateToTimeline(); saveCurrentConversationView(); }}
          onBackfillRejected={() => {
            const conversationId = currentConversation?.conversation_id;
            if (conversationId) void recoverChatV2Canonical(conversationId, conversationLoadRequestId);
          }}
        >
          {#snippet empty()}
              {#if !currentConversation && !error}
                <div class="rounded-2xl border border-dashed border-control-border px-4 py-10 text-center text-sm text-muted">
                  {#if connectivityOwnsNotices}
                    Waiting for the connection to load this conversation.
                  {:else if initialLoadTimedOut}
                    Conversation data is still loading. Use Retry above if it stays stuck.
                  {:else}
                    Loading conversation history and preparing the live stream.
                  {/if}
                </div>
              {:else}
                {#if connectivityOwnsNotices && (historyError || sessionsError)}
                  <p class="px-4 py-16 text-center text-sm text-quiet" role="status">Waiting for the connection to load this conversation.</p>
                {:else if (conversationSubloadsLoading || cachedConversationRefreshing || !canonicalTimelineIsReady(currentConversation?.conversation_id ?? '')) && !historyError && !sessionsError}
                  <div class="rounded-2xl border border-dashed border-control-border px-4 py-10 text-center text-sm text-muted">
                    {#if initialLoadTimedOut}
                      Conversation data is still loading. Use Retry above if it stays stuck.
                    {:else}
                      Loading conversation history and preparing the live stream.
                    {/if}
                  </div>
                {:else if !historyError && !sessionsError && !chatV2Store.snapshot.hasMoreBefore && !hasAnyActiveTurnTimelineItem() && !turnInProgress && !hasVisiblePending && queuedMessages.length === 0}
                  <p class="px-4 py-16 text-center text-sm text-quiet">
                    Send the first message to start this conversation.
                  </p>
                {:else if !historyError && !sessionsError}
                  <p class="px-4 py-16 text-center text-sm text-quiet" role="status">Loading conversation history.</p>
                {/if}
              {/if}
          {/snippet}
        </SurfaceTimeline>
        {#if pendingModel}
          {@const shownPending = pendingModel}
          <div class="pointer-events-none absolute inset-x-3 bottom-3 top-3 z-30" data-testid="page-pending-interactions">
            <DeferredView load={loadPendingInteractions} label="">
              {#snippet children(PendingRequests)}<PendingRequests pending={shownPending} belongs={pendingBelongs} presentation="floating" />{/snippet}
            </DeferredView>
          </div>
        {/if}
        </div>

        <div bind:this={footerChromeEl} class="shrink-0 space-y-3">
          {#if !navigation.selected}
          {#if pinnedTransientNotice}
            <div class="px-3" data-testid="pinned-transient-notice">
              <ChatV2TimelineItemRenderer
                item={pinnedTransientNotice}
                pinnedTransient={true}
                scope={currentConversation ? { key: `conversation:${currentConversation.conversation_id}`, kind: 'conversation', conversation_id: currentConversation.conversation_id } : undefined}
                agent={currentConversation ? conversationAgentForDisplay(currentConversation) : null}
              />
            </div>
          {/if}
          {#if shouldShowOngoingWorkDrawer}
            <!-- Ongoing work sits on the composer's own chrome, just above it. -->
            <div class="border-t border-separator bg-chrome/95 px-3 pt-2" data-testid="page-ongoing-work">
              <TimelineOngoingWorkDrawer
                todos={chatTodos}
                work={currentConversationWork}
                truncated={backgroundWork.truncated}
                bind:open={ongoingWorkDrawerOpen}
                onViewSession={viewSession}
              />
            </div>
          {/if}
          {/if}

          {#if currentConversation && !isReadOnly(currentConversation) && queuedMessages.length > 0}
            {@const queueConversationId = currentConversation.conversation_id}
            <!-- The queue panel windows and panels use: edit and delete go through the chat's own store. -->
            <DeferredView load={loadQueuedMessagesPanel} label="">
              {#snippet children(QueuedMessagesPanel)}
                <QueuedMessagesPanel
                  conversationId={queueConversationId}
                  messages={queuedMessages}
                  loadGeneration={() => conversationLoadRequestId}
                  onMutation={applyQueuedMutation}
                  onFailed={(failedConversationId: string) => recoverChatV2Snapshot(failedConversationId)}
                />
              {/snippet}
            </DeferredView>
          {/if}

          <!-- Composer or read-only banner -->
          {#if currentConversation && isManagedConversation(currentConversation)}
            {@const managedConversation = currentConversation}
            <DeferredView load={loadManagedConversationControls} label="Loading agent work controls…">
              {#snippet children(ManagedConversationControls)}
                <ManagedConversationControls
                  conversation={managedConversation}
                  busy={managedActionBusy}
                  error={managedActionError}
                  onStop={() => void stopManagedConversation()}
                  onTerminate={() => void terminateManagedConversation()}
                  onSend={(message: string) => {
                    managedInstruction = message;
                    void sendManagedInstruction();
                  }}
                  onTakeControl={() => void takeControlOfManagedConversation()}
                  onNavigateParent={(parentId: string) => {
                    if (!returnParentId) return false;
                    leaveChildConversation(managedConversation.conversation_id, parentId);
                    return true;
                  }}
                />
              {/snippet}
            </DeferredView>
          {:else if currentConversation && currentConversation.is_readonly_for_caller}
            <div class="mx-3 mb-2 flex h-9 items-center justify-between gap-2 rounded-xl border border-control-border bg-surface/60 px-3 text-xs text-muted sm:mx-5" data-testid="shared-conversation-banner">
              <span class="truncate" title={`Shared by ${sharedConversationAuthor(currentConversation)}${canContinueSharedConversation(currentConversation) ? '' : '. Agent access is required to continue in your own chat.'}`}>
                Read-only
                <span class="text-quiet"> · {sharedConversationAuthor(currentConversation)}</span>
              </span>
              {#if canContinueSharedConversation(currentConversation)}
                {@const continueIds = continueAgentIds(currentConversation)}
                {#if continueIds.length > 1}
                  <details class="relative shrink-0" data-testid="continue-agent-menu">
                    <summary class="flex h-7 w-7 cursor-pointer list-none items-center justify-center rounded-lg text-secondary hover:bg-surface-hover hover:text-strong" aria-label="Continue in my chat" title="Continue in my chat"><GitFork class="h-4 w-4" /></summary>
                    <div class="absolute bottom-full right-0 z-20 mb-1 min-w-44 rounded-xl border border-control-border bg-surface p-1 shadow-sm" role="menu">
                      {#each continueIds as agentId (agentId)}
                        <button type="button" role="menuitem" class="block w-full truncate rounded-lg px-3 py-1.5 text-left text-sm text-secondary hover:bg-surface-hover hover:text-strong disabled:opacity-50" disabled={newChatCreating} onclick={(event) => { (event.currentTarget as HTMLElement).closest('details')?.removeAttribute('open'); void continueSharedConversation(agentId); }}>Continue with {continueAgentLabel(agentId)}</button>
                      {/each}
                    </div>
                  </details>
                {:else}
                  <button type="button" class="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-secondary hover:bg-surface-hover hover:text-strong disabled:opacity-50" aria-label="Continue in my chat" title="Continue in my chat" disabled={newChatCreating} onclick={() => void continueSharedConversation()}><GitFork class="h-4 w-4" /></button>
                {/if}
              {/if}
            </div>
          {:else if currentConversation && !isWebConversation(currentConversation)}
            <div class="rounded-2xl border border-control-border bg-surface/60 px-4 py-3 text-center text-sm text-muted">
              {#if currentConversation.context?.type === 'task' && currentConversation.context.ref}
                This is a task step and is read-only here. <a class="font-medium text-accent hover:underline" href={`/tasks/${currentConversation.context.ref}`}>Open the task</a> to follow up or change it.
              {:else}
                This conversation is from <span class="font-medium text-secondary">{conversationChannelLabel(currentConversation)}</span>. Read-only in web UI.
              {/if}
            </div>
          {:else if currentConversation && currentConversation.status === 'archived'}
            <div class="rounded-2xl border border-control-border bg-surface/60 px-4 py-3 text-center text-sm text-muted">
              This conversation is archived.
            </div>
          {:else if currentConversation && currentConversation.status === 'deleted'}
            <div class="rounded-2xl border border-danger-border bg-danger-subtle px-4 py-3 text-center text-sm text-danger">
              This conversation has been deleted.
            </div>
          {:else if isSessionBlocked()}
            <div class="space-y-3 rounded-2xl border border-info-border bg-info-subtle px-4 py-3 text-center text-sm text-info">
              <p>
                {#if activeSessionStatus() === 'suspended'}
                  This session is suspended.
                {:else if activeSessionStatus() === 'terminated'}
                  This session has been terminated.
                {:else}
                  This session has ended ({activeSessionStatus()}).
                {/if}
              </p>
              <Button size="sm" onclick={startNewConversationFromBlockedSession}>
                Start new conversation
              </Button>
            </div>
          {:else if currentConversation && !navigation.selected}
          <!-- The composer windows and panels use; the conversation controller sends what it submits. -->
          <div class={`shrink-0 space-y-2 bg-chrome/95 px-3 ${shouldShowOngoingWorkDrawer && !queuedMessages.length ? '!mt-0 pt-2' : 'border-t border-separator pt-3'}`} style="padding-bottom: var(--app-bottom-control-inset);">
            {#if persistentChatMode === 'plan'}
              <div class="flex items-center justify-between gap-3 rounded-2xl border border-blue-border bg-blue-subtle px-3 py-2 text-xs text-blue-tone" aria-live="polite">
                <span><strong class="font-semibold">Plan mode active.</strong> This chat is read-only until you send <span class="font-mono">/build</span> or <span class="font-mono">/default</span>.</span>
                <span class="rounded-full border border-blue-border bg-blue-subtle px-2 py-0.5 font-mono text-[10px] uppercase tracking-[0.2em] text-blue-tone">Plan</span>
              </div>
            {:else if persistentChatMode === 'build'}
              <div class="flex items-center justify-between gap-3 rounded-2xl border border-orange-border bg-orange-subtle px-3 py-2 text-xs text-orange-tone" aria-live="polite">
                <span><strong class="font-semibold">Build mode active.</strong> This chat is using implementation mode until you send <span class="font-mono">/default</span>.</span>
                <span class="rounded-full border border-orange-border bg-orange-subtle px-2 py-0.5 font-mono text-[10px] uppercase tracking-[0.2em] text-orange-tone">Build</span>
              </div>
            {/if}
            <SurfaceComposer
              bind:this={pageComposer}
              conversationId={currentConversation.conversation_id}
              controller={shownController}
              loadController={() => loadedConversationController(currentConversation?.conversation_id ?? '')}
              agent={conversationAgent(currentConversation)}
              compact={false}
              placeholder={composerBlocked ? 'Configure an LLM provider to start chatting.' : `Message ${currentAgentDisplayName}`}
              disabled={composerBlocked}
              runtimeActive={turnInProgress}
              composerAriaLabel="Chat message"
              composerTestId="chat-composer"
              sendAriaLabel={null}
              drainOnOpen={false}
              onOpenMode={openConversationMode}
              onStopped={async () => {
                haptic.warning();
                const conversationId = currentConversation?.conversation_id;
                if (!conversationId) return;
                if (chatV2OwnsActiveConversation(conversationId)) applyChatV2StateToTimeline();
                await recoverChatV2Snapshot(conversationId);
              }}
              onSubmitted={followComposerSubmission}
              onCommandResponse={applyCommandResponse}
              onFollowTail={() => timelineSurface?.followTail()}
            />
          </div>
          {/if}
        </div>
      </div>

      </div>

      {#if navigation.selected}
        {@const opened = navigation.selected}
        {@const openedAgent = agents.find((agent) => agent.agent_id === opened.node?.agent_id) ?? null}
        <aside class={`${inspectorPinned ? 'relative col-start-1 row-start-1 row-end-4' : 'absolute inset-0'} min-h-0 min-w-0 overflow-hidden`} data-testid="child-middle-column">
          <DeferredView load={loadSurfaceSession} label="Loading child conversation…" onCancel={() => navigation.reset()}>
          {#snippet children(OpenedSession)}
          <OpenedSession
            bind:this={openedSession}
            session={opened}
            scope={navigation.scope}
            parentConversationId={navigation.parentConversationId}
            agent={openedAgent}
            controllerSessionIds={[opened.sessionId, ...(opened.node?.backing_session_ids ?? [])]}
            managedControls
            search
            onBack={() => { void navigation.back(); }}
            onNavigateParent={(id) => navigation.toParentConversation(id)}
            onOpenConversation={(id) => goto(conversationUrl(id))}
            onViewSession={viewSession}
            onOpenWork={(category, sessionId, path, sourceItemId) => openInspectorWork(category, path && sourceItemId ? { workItemId: sourceItemId, files: [{ path }] } : undefined, sessionId)}
            onRuntimeActiveChange={(active) => { openedRuntime = { sessionId: opened.sessionId, active }; }}
          >
            {#snippet actions()}
              <SessionDetailsButton open={headerInfoOpen} ariaControls="conversation-info-drawer" testId="child-header-info" onclick={toggleHeaderInfo} />
            {/snippet}
          </OpenedSession>
          {/snippet}
          </DeferredView>
        </aside>
      {/if}
      {/if}
    </section>
  </div>
{/if}

{#if conversationModeOpen}
<DeferredView load={() => import('$lib/components/ConversationMode.svelte')}
  label="Loading voice conversation…" overlay onCancel={closeConversationMode}>
{#snippet children(loaded)}
<loaded.default
  open={conversationModeOpen}
  cues={conversationCues}
  cycleStates={chatV2Store.cycleStates}
  conversationId={currentConversation?.conversation_id ?? ''}
  agent={currentConversation ? conversationAgentForDisplay(currentConversation) : null}
  onclose={closeConversationMode}
  submitText={sendConversationModeText}
  reconcileTurn={reconcileConversationModeTurn}
  stopAssistant={cancelActiveTurnWithChatV2}
  runtime={chatV2Store.snapshot.conversationId === currentConversation?.conversation_id
    ? chatV2Store.snapshot.runtime : null}
  items={conversationModeOpen ? chatV2Store.visibleItems : []}
/>
{/snippet}
</DeferredView>
{/if}

<style>
  @media (min-width: 1024px) {
    .chat-history-sidebar {
      width: var(--chat-sidebar-width);
      flex: 0 0 var(--chat-sidebar-width);
    }
  }

</style>
