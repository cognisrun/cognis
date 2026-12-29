<script lang="ts">
  /**
   * The timeline view of a chat surface: the rows of one timeline with a bounded render window, reading-position
   * anchoring, live tail follow, history backfill and find in chat. It reads the timeline it is given and never
   * loads or listens itself: the TimelineController owns loading, live frames and catch-up.
   */
  import { onDestroy, tick, untrack, type Snippet } from 'svelte';
  import DeferredView from '$lib/components/DeferredView.svelte';
  import type SurfaceSearch from './SurfaceSearch.svelte';
  import type { SurfaceSearchRequest } from './SurfaceSearch.svelte';
  import ChatV2TimelineList from '$lib/components/chat-v2/ChatV2TimelineList.svelte';
  import TimelineViewport from '$lib/components/timeline/TimelineViewport.svelte';
  import { asApiError } from '$lib/api/client';
  import { isConnectivityError } from '$lib/connectivity';
  import { addToast } from '$lib/stores/toasts';
  import { cleanSearchSnippet } from '$lib/chat-search';
  import {
    CHAT_LIVE_TAIL_BOTTOM_THRESHOLD_PX,
    CHAT_TIMELINE_EXPAND_DOWN_THRESHOLD_PX,
    CHAT_USER_SCROLL_DELTA_THRESHOLD_PX,
    TIMELINE_VIEWPORT_FILL_MAX_ATTEMPTS,
    TIMELINE_WINDOW_MAX_ROWS,
    TIMELINE_WINDOW_TARGET_ROWS,
    anchoredScrollTop,
    chatScrollDimensionsChanged,
    clampWindow,
    distanceFromScrollBottom,
    expandWindowDown,
    expandWindowUp,
    expandWindowUpPreservingLiveTail,
    freezeTailWindow,
    isNearScrollBottom,
    nextChatScrollState,
    reconcileLiveTailWindow,
    reconcileTimelineMembership,
    shouldApplyScrollRestore,
    shouldAutoLoadOlderForViewport,
    shouldPreserveLiveTailOnResize,
    timelineWindowEnd,
    timelineWindowHasHiddenTail,
    timelineWindowSize,
    type TimelineWindow,
  } from '$lib/chat-page';
  import {
    captureTimelineReadingAnchor, protectTimelineReadingWindow,
    timelineReadingScrollTop, timelinePagingDirection, type TimelineReadingAnchor,
  } from '$lib/timeline-reading-anchor';
  import {
    TimelineViewportStateStore,
    type TimelineViewportAnchor,
    type TimelineViewportState,
  } from '$lib/timeline-viewport-state';
  import { isInlineLiveTimelineItem } from '$lib/chat-v2/selectors';
  import type { ChatV2Store } from '$lib/chat-v2/store.svelte';
  import type { TimelineController } from '$lib/chat-v2/timeline-controller.svelte';
  import type {
    CommandV2Response, HandoffTimelineItem, TimelineBackfillResponse, TimelineItem, TimelineScope, WorkCategory,
  } from '$lib/chat-v2/types';
  import type { FeedbackSourceRef } from '$lib/feedback/types';
  import type { Agent, ConversationFlatSearchMatch, TaskDeliverableFreshness, UserPreferences } from '$lib/types/api';

  interface Props {
    /** The shown timeline's store; a new store is a new timeline. */
    store: ChatV2Store;
    /** The shown timeline's owner, for older history. */
    timeline: () => TimelineController | null;
    /** The rows to show, oldest first. */
    items: TimelineItem[];
    /** Whether a row of the store is one of `items`: membership changes are mapped through it. */
    shows?: (item: TimelineItem) => boolean;
    /** The timeline shown; its key is the identity every load, window and search is checked against. */
    scope: TimelineScope | null;
    /** The host's load generation: a window or transition from an older load never applies. */
    generation?: () => number;
    /** Reading positions per scope and the opening in progress; a host that opens timelines before this view mounts
     * owns them. */
    viewportStates?: TimelineViewportStateStore;
    /** Covered by another view; the reading position comes back when it is uncovered. */
    hidden?: boolean;
    /** The host's first loads settled, so the viewport may fill with older history and a seeded search may run. */
    ready?: boolean;
    /** Show the empty content instead of the rows. */
    holdRows?: boolean;
    agent?: Agent | null;
    preferences?: UserPreferences;
    compact?: boolean;
    deliverableFreshness?: Record<string, TaskDeliverableFreshness>;
    /** Host chrome below the timeline whose growth must keep a followed tail in view. */
    observe?: HTMLElement | null;
    testId?: string;
    followPausedLabel?: string;
    class?: string;
    /** The running-turn indicator below the rows, while the reader follows the tail. */
    live?: boolean;
    liveLabel?: string;
    /** A load or its failure covers the rows: no running indicator. */
    loading?: boolean;
    error?: string;
    searchPlaceholder?: string;
    /** Matches in the conversation's whole history, beside the loaded rows. */
    serverSearch?: ((query: string) => Promise<{ matches: ConversationFlatSearchMatch[] }>) | undefined;
    /** A search the address asks for: its query and the match it selects. */
    searchSeed?: { query: string; session: string | null; ref: string | null } | null;
    searchOpen?: boolean;
    positionSettled?: boolean;
    viewportElement?: HTMLDivElement | null;
    /** The reader left the newest rows. */
    userScrolledUp?: boolean;
    onViewSession?: ((sessionId: string) => void | Promise<void>) | undefined;
    onOpenWork?: ((category: WorkCategory, sessionId: string, path?: string, sourceItemId?: string) => void) | undefined;
    onHandoffConversation?: ((item: HandoffTimelineItem) => void) | undefined;
    onProviderSwitchResponse?: ((response: CommandV2Response) => Promise<void>) | undefined;
    onPointerDown?: ((event: PointerEvent) => void) | undefined;
    /** A page of older history landed. */
    onBackfill?: (() => void) | undefined;
    /** Older history did not apply to this timeline's lineage; the host reloads it. */
    onBackfillRejected?: (() => void) | undefined;
    empty?: Snippet;
    /** Content after the rows, inside the scrolling viewport. */
    footer?: Snippet;
  }

  let {
    store,
    timeline,
    items,
    shows = () => true,
    scope,
    generation = () => 0,
    viewportStates = new TimelineViewportStateStore(20),
    hidden = false,
    ready = true,
    holdRows = false,
    agent = null,
    preferences = undefined,
    compact = false,
    deliverableFreshness = undefined,
    observe = null,
    testId = 'timeline-viewport',
    followPausedLabel = 'Scroll to bottom',
    // The gutter is kept so a scrollbar appearing as rows load does not narrow and re-wrap every row.
    class: className = 'relative min-h-0 flex-1 overflow-y-auto overflow-x-hidden overscroll-contain [overflow-anchor:auto] [scrollbar-gutter:stable] px-2.5 pb-1.5 pt-0 sm:px-4 sm:pb-4',
    live = false,
    liveLabel = 'Turn running',
    loading = false,
    error = '',
    searchPlaceholder = undefined,
    serverSearch = undefined,
    searchSeed = null,
    searchOpen = $bindable(false),
    positionSettled = $bindable(false),
    viewportElement = $bindable(null),
    userScrolledUp = $bindable(false),
    onViewSession = undefined,
    onOpenWork = undefined,
    onHandoffConversation = undefined,
    onProviderSwitchResponse = undefined,
    onPointerDown = undefined,
    onBackfill = undefined,
    onBackfillRejected = undefined,
    empty = undefined,
    footer = undefined,
  }: Props = $props();

  const shownKey = $derived(scope?.key ?? null);
  let alive = true;
  // Single window object over the rows. `start` is the first rendered index; `end` null means "render to the
  // tail" (live). Kept in sync with the pure helpers in chat-page.ts so the logic is unit-testable.
  let timelineWindow = $state<TimelineWindow>({ start: 0, end: null });
  let tailWindowRows = TIMELINE_WINDOW_TARGET_ROWS;
  let timelineWindowRevision = 0;
  let timelineWindowPending = false;
  let timelineScrollWriteRevision = 0;
  let visibleStartIndex = $derived(timelineWindow.start);
  let visibleEndIndex = $derived(timelineWindow.end);
  let timelineViewportFillScheduled = false;
  let timelineViewportFillInFlight = false;
  let lastRenderableVisibleCount = 0;
  let timelineMembershipRevision = 0;
  let timelineContentEl = $state<HTMLDivElement | null>(null);
  let tailPinned = $state(false);
  let loadingOlderMessages = $state(false);
  let olderMessagesCursor = $state<string | null>(null);
  let hasOlderMessages = $state(false);
  let olderMessagesAbortController: AbortController | null = null;
  let programmaticScroll = false;
  // The scrollTop value written by the most recent programmatic scroll. Used
  // to suppress the async scroll event that the browser delivers after a
  // programmatic scrollTop write — that event can arrive after programmaticScroll
  // has already been cleared (it is dispatched on the next animation frame, not
  // synchronously), causing handleTimelineScroll to treat the programmatic
  // position as a user gesture and falsely re-pin the tail.
  let programmaticScrollTarget: number | null = null;
  let bottomScrollPending = false;
  let pendingBottomScrollForce = false;
  let userScrollIntentUp = false;
  let lastTimelineTouchY: number | null = null;
  let lastTimelineScrollTop = $state(0);
  let parentSurfaceWasHidden = false;
  let parentSurfaceScrollTop = 0;
  let parentSurfaceAnchor: TimelineScrollAnchor | null = null;
  let parentSurfaceTransitionGeneration = 0;

  onDestroy(() => {
    alive = false;
    olderMessagesAbortController?.abort();
  });

  let displayedTimeline = $derived.by<TimelineItem[]>(() => {
    const end = timelineWindowEndIndex(items.length);
    const start = Math.min(Math.max(0, visibleStartIndex), end);
    return items.slice(start, end);
  });
  let displayedTimelineHasStreaming = $derived(displayedTimeline.some((item) => isInlineLiveTimelineItem(item)));

  // Older history follows the shown timeline, including loads another view of it made.
  $effect(() => {
    const state = store.snapshot;
    if (!state.cursor) return;
    untrack(() => {
      olderMessagesCursor = state.beforeCursor;
      hasOlderMessages = state.hasMoreBefore;
    });
  });

  $effect(() => {
    void items;
    untrack(() => {
      shrinkTailWindowIfPinned();
      lastRenderableVisibleCount = items.length;
    });
  });

  // Membership changes of the shown timeline keep the reader's rows in place, within the window retained for its
  // scope and load generation.
  $effect(() => {
    const attachedStore = store;
    return untrack(() => {
      let attached = true;
      const stop = attachedStore.observeMembership((before, after) => {
        const current = timeline();
        if (!attached || !alive || !current?.current || current.store !== attachedStore
          || shownKey !== current.scope.key
          || !viewportStates.hasRetainedWindow(current.scope.key, generation())) return;
        const revision = ++timelineMembershipRevision;
        const anchor = userScrolledUp && !hidden && positionSettled ? readingAnchorForMutation() : null;
        const beforeItems = before.filter(shows);
        const afterItems = after.filter(shows);
        const window = userScrolledUp
          ? reconcileTimelineMembership(timelineWindow, beforeItems, afterItems, loadingOlderMessages)
          : loadingOlderMessages
            ? { start: Math.max(0, afterItems.length - TIMELINE_WINDOW_MAX_ROWS * 3), end: null }
            : timelineWindow;
        return () => {
          if (!userScrolledUp && loadingOlderMessages) {
            tailWindowRows = Math.min(TIMELINE_WINDOW_MAX_ROWS * 3, afterItems.length);
          }
          lastRenderableVisibleCount = afterItems.length;
          if (attached && current.current && revision === timelineMembershipRevision) {
            void applyAnchoredTimelineWindow(window, anchor);
          }
        };
      });
      return () => { attached = false; stop(); };
    });
  });

  // The reading position is kept while another view covers this one, and comes back when it is uncovered.
  $effect.pre(() => {
    if (!hidden || parentSurfaceWasHidden) return;
    untrack(() => {
      parentSurfaceScrollTop = viewportElement?.scrollTop ?? 0;
      parentSurfaceAnchor = captureTimelineAnchor();
    });
  });
  $effect(() => {
    const covered = hidden;
    const transitionGeneration = ++parentSurfaceTransitionGeneration;
    positionSettled = false;
    if (covered) {
      parentSurfaceWasHidden = true;
      return;
    }
    if (!parentSurfaceWasHidden) return;
    parentSurfaceWasHidden = false;
    const restorePausedPosition = userScrolledUp;
    const loadId = generation();
    const controller = timeline();
    untrack(() => {
      void tick().then(() => {
        requestAnimationFrame(() => {
          if (!alive || loadId !== generation() || !controller?.current
            || !viewportStates.hasRetainedWindow(controller.scope.key, loadId)
            || controller !== timeline() || transitionGeneration !== parentSurfaceTransitionGeneration || hidden) return;
          if (restorePausedPosition) {
            writeProgrammaticScrollTop(parentSurfaceScrollTop);
            restoreTimelineAnchor(parentSurfaceAnchor);
          } else {
            scrollToBottom();
          }
          requestAnimationFrame(() => {
            if (alive && loadId === generation() && controller.current
              && controller === timeline()
              && viewportStates.hasRetainedWindow(controller.scope.key, loadId)
              && transitionGeneration === parentSurfaceTransitionGeneration && !hidden) {
              positionSettled = true;
            }
          });
        });
      });
    });
  });

  /** The host took a new owner of the shown timeline: its window starts over. */
  export function adoptTimeline(): void {
    tailWindowRows = TIMELINE_WINDOW_TARGET_ROWS;
    viewportStates.invalidateWindow();
  }

  /** The reading position of this timeline, for the host's view cache and history entries. */
  export function captureState(): { state: TimelineViewportState; visibleStartIndex: number } {
    const capturedAnchor = userScrolledUp ? captureTimelineAnchor() : null;
    return {
      state: {
        mode: userScrolledUp ? 'paused' : 'following',
        anchor: capturedAnchor
          ? { rowKey: capturedAnchor.key, offsetTop: capturedAnchor.top, scrollTop: capturedAnchor.scrollTop }
          : null,
        scrollTop: viewportElement?.scrollTop ?? lastTimelineScrollTop,
      },
      visibleStartIndex,
    };
  }

  /** A reading position saved with a history entry; an opening of that timeline that has not settled lands there. */
  export function restoreSavedState(scopeKey: string, state: TimelineViewportState): void {
    viewportStates.save(scopeKey, state);
    const transition = viewportStates.current();
    if (transition?.scopeKey === scopeKey) {
      transition.state = { ...state, anchor: state.anchor && { ...state.anchor } };
    }
  }

  /** Remember the reading position of a timeline the host leaves; its next opening lands there. */
  export function rememberState(scopeKey: string, state: TimelineViewportState): void {
    viewportStates.save(scopeKey, state);
  }

  /** Show a cached view of a timeline at the position it was left in (or the one its opening restores). */
  export function restoreWindow(entry: {
    visibleStartIndex: number; userScrolledUp: boolean; viewportAnchor: TimelineViewportAnchor | null; scrollTop: number;
  }): void {
    const viewportState = viewportStates.current()?.state ?? {
      mode: entry.userScrolledUp ? 'paused' as const : 'following' as const,
      anchor: entry.viewportAnchor ?? null,
      scrollTop: entry.scrollTop,
    };
    timelineWindow = viewportState.mode === 'paused'
      ? {
          start: Math.min(entry.visibleStartIndex, Math.max(0, items.length - TIMELINE_WINDOW_TARGET_ROWS)),
          end: null,
        }
      : reconcileLiveTailWindow(
          { start: entry.visibleStartIndex, end: null },
          items.length,
          TIMELINE_WINDOW_TARGET_ROWS,
        );
    userScrolledUp = viewportState.mode === 'paused';
    establishTimelineWindow();
    tailPinned = !userScrolledUp;
    positionSettled = false;
  }

  /** Forget the window of the timeline that was shown: the next one opens at its tail. */
  export function reset(): void {
    viewportStates.invalidateWindow();
    timelineWindow = { start: 0, end: null };
    tailWindowRows = TIMELINE_WINDOW_TARGET_ROWS;
    timelineWindowRevision += 1;
    timelineWindowPending = false;
    timelineReadingPosition = null;
    lastRenderableVisibleCount = 0;
    olderMessagesCursor = null;
    hasOlderMessages = false;
    // Opening/switching a conversation lands at the tail (latest message).
    // Pinning here makes the post-load refresh auto-scroll to bottom.
    userScrolledUp = false;
    tailPinned = true;
    lastTimelineScrollTop = 0;
    positionSettled = false;
  }

  /** A newer load replaces the shown timeline: its older-history request no longer applies. */
  export function cancelBackfill(): void {
    olderMessagesAbortController?.abort();
    olderMessagesAbortController = null;
    loadingOlderMessages = false;
  }

  /** Follow the newest rows again, after the reader sent something. */
  export function followTail(): void {
    syncVisibleWindow();
    userScrolledUp = false;
    tailPinned = true;
    // Once the newest rows render, so the scroll reaches them.
    void tick().then(() => scrollToBottom(true));
  }

  /** Show the newest rows in the window without moving the viewport. */
  export function resetWindow(): void {
    syncVisibleWindow();
  }

  /**
   * Keep the reader's place across a reload of the shown timeline: capture the position right before the reload
   * applies (never before its fetch), then restore it after, unless the reader moved meanwhile.
   */
  export function beginRefresh(): {
    capture(preserve: boolean): void;
    applied(): void;
    settle(): void;
  } {
    const preservedVisibleStartIndex = visibleStartIndex;
    // Capture tail-pinned state before the async fetch so the post-refresh
    // scroll decision reflects where the user was, not where they ended up
    // during the network round-trip. A refresh must never yank a reading user
    // to the bottom.
    const preTailPinned = tailPinned;
    let preservedScrollTop: number | null = null;
    return {
      capture(preserve) {
        if (preserve && userScrolledUp && viewportElement) preservedScrollTop = viewportElement.scrollTop;
      },
      applied() {
        if (preservedScrollTop !== null) {
          timelineWindow = {
            start: Math.min(preservedVisibleStartIndex, Math.max(0, items.length - TIMELINE_WINDOW_TARGET_ROWS)),
            end: null,
          };
          establishTimelineWindow();
        } else {
          syncVisibleWindow();
          userScrolledUp = false;
          tailPinned = true;
        }
      },
      settle() {
        requestAnimationFrame(() => {
          requestAnimationFrame(() => {
            if (preservedScrollTop !== null && viewportElement) {
              // Restore only if the viewport has not moved materially since the
              // capture (taken right before the snapshot apply). If it has, the
              // user kept scrolling while the refresh settled — never fight an
              // active scroll gesture with a stale restore. The write goes through
              // the programmatic guard so the resulting async scroll event is not
              // misread as a user gesture (which could falsely re-attach the tail
              // and trigger a jump to the bottom).
              if (
                // Never restore an old scrolled-up position over a user who is now
                // pinned to the tail: if they jumped to the bottom while the refresh
                // settled, restoring would yank them back up and re-show the jump
                // button. Their current pinned state wins.
                !tailPinned &&
                userScrolledUp &&
                shouldApplyScrollRestore({
                  capturedScrollTop: preservedScrollTop,
                  currentScrollTop: viewportElement.scrollTop,
                })
              ) {
                writeProgrammaticScrollTop(preservedScrollTop);
                userScrolledUp = true;
                tailPinned = false;
              }
              // Restore skipped: the user moved during the refresh (scrolled
              // further, or jumped back to the bottom). Their gesture state
              // (userScrolledUp/tailPinned) already reflects where they are now —
              // forcing userScrolledUp=true here would detach a user who
              // deliberately returned to the tail from live auto-scroll.
              return;
            }
            // Only auto-scroll if the user was pinned to the tail before the
            // refresh. A background refresh must never yank a reading user to the
            // bottom. scrollToBottom() is idempotent: it re-pins iff !userScrolledUp,
            // so if the user scrolled up during the async fetch this is a no-op.
            if (preTailPinned) {
              scrollToBottom(false);
            }
          });
        });
      },
    };
  }

  /** Start opening a timeline: it lands where its scope was last read, or at its tail. */
  export function beginTransition(scopeKey: string, transitionGeneration: number): void {
    // Route ownership supersedes retained parent↔child restoration. A pending
    // callback for the old conversation must never write into the new scope.
    parentSurfaceTransitionGeneration += 1;
    parentSurfaceWasHidden = false;
    parentSurfaceAnchor = null;
    viewportStates.begin(scopeKey, transitionGeneration);
    positionSettled = false;
    programmaticScrollTarget = null;
    userScrollIntentUp = false;
    lastTimelineTouchY = null;
  }

  /** Position an opened timeline once its rows rendered; false when the opening was superseded. */
  export async function settleTransition(
    scopeKey: string,
    transitionGeneration: number,
    current: () => boolean,
  ): Promise<boolean> {
    if (!viewportStates.isCurrent(scopeKey, transitionGeneration)) return false;
    await tick();
    if (
      !current()
      || !viewportStates.isCurrent(scopeKey, transitionGeneration)
      || !viewportElement
    ) return false;

    const state = viewportStates.current()?.state;
    if (state?.mode === 'paused') {
      writeProgrammaticScrollTop(state.scrollTop);
      if (state.anchor) {
        const row = viewportElement.querySelector<HTMLElement>(
          `[data-timeline-row-key="${cssEscape(state.anchor.rowKey)}"]`,
        );
        if (row) {
          const viewportTop = viewportElement.getBoundingClientRect().top;
          const rowTop = row.getBoundingClientRect().top - viewportTop;
          writeProgrammaticScrollTop(
            anchoredScrollTop({
              currentScrollTop: viewportElement.scrollTop,
              anchorTopBefore: state.anchor.offsetTop,
              anchorTopAfter: rowTop,
            }),
          );
        }
      }
      userScrolledUp = true;
      tailPinned = false;
    } else {
      userScrolledUp = false;
      tailPinned = true;
      writeProgrammaticScrollTop(viewportElement.scrollHeight);
    }
    lastTimelineScrollTop = viewportElement.scrollTop;
    positionSettled = true;
    viewportStates.settle(scopeKey, transitionGeneration);
    return true;
  }

  function syncVisibleWindow(): void {
    timelineWindowRevision += 1;
    timelineWindowPending = false;
    timelineReadingPosition = null;
    tailWindowRows = TIMELINE_WINDOW_TARGET_ROWS;
    // Live tail: no upper bound, start a target-sized page from the end.
    timelineWindow = {
      start: Math.max(0, items.length - TIMELINE_WINDOW_TARGET_ROWS),
      end: null,
    };
    establishTimelineWindow();
  }

  function establishTimelineWindow(): void {
    const controller = timeline();
    if (alive && controller?.current
      && store.snapshot.cursor !== null
      && controller.scope.key === shownKey) {
      viewportStates.establishWindow(controller.scope.key, generation());
    }
  }

  function timelineWindowEndIndex(total = items.length): number {
    return timelineWindowEnd(timelineWindow, total);
  }

  function visibleWindowSize(total = items.length): number {
    return timelineWindowSize(timelineWindow, total);
  }

  function shrinkTailWindowIfPinned(): void {
    const total = items.length;
    // Runs on every streamed frame. Every row depends on the window, so an unchanged window keeps its object.
    const keep = (next: TimelineWindow) => {
      if (next.start !== timelineWindow.start || next.end !== timelineWindow.end) timelineWindow = next;
    };
    if (userScrolledUp) {
      // Membership transitions already map the reading range by identity.
      // Retain the count fallback for initial view/cache positioning.
      keep(freezeTailWindow(timelineWindow, total, lastRenderableVisibleCount));
      establishTimelineWindow();
      return;
    }
    keep(reconcileLiveTailWindow(
      timelineWindow,
      total,
      tailWindowRows,
    ));
    establishTimelineWindow();
  }

  function timelineDistanceFromBottom(): number {
    if (!viewportElement) return 0;
    return distanceFromScrollBottom({
      scrollHeight: viewportElement.scrollHeight,
      scrollTop: viewportElement.scrollTop,
      clientHeight: viewportElement.clientHeight,
    });
  }

  function markUserScrollIntentUp(): void {
    if (!viewportElement || hidden || !positionSettled) return;
    userScrolledUp = true;
    userScrollIntentUp = true;
    tailPinned = false;
  }

  function clearUserScrollIntentSoon(): void {
    // 300ms covers typical trackpad inertia/momentum scroll bursts. The
    // previous 120ms window was too short: sparse wheel events during a
    // momentum scroll could let the intent expire between notches, leaving
    // only userScrolledUp as the "scrolling up" signal — which the near-bottom
    // branch could then clear on a reflow-induced position change.
    window.setTimeout(() => {
      userScrollIntentUp = false;
    }, 300);
  }

  function scheduleScrollToBottom(force = false, frames = 2): void {
    if (frames <= 0) {
      scrollToBottom(force);
      return;
    }
    requestAnimationFrame(() => scheduleScrollToBottom(force, frames - 1));
  }

  /** Re-pin the newest rows when the reader follows them (or always, when forced). */
  export function scrollToBottom(force = false): void {
    // Idempotent auto-scroll: if the user is pinned to the tail (or force),
    // re-pin to scrollHeight. Never infer userScrolledUp from a distance
    // measurement — only genuine user gestures (handleTimelineScroll,
    // wheel/touch/key intent) may un-pin. This is the baseline behavior that
    // correctly handles messages taller than the viewport: as streaming content
    // grows, each call simply re-pins to the new scrollHeight without any
    // position-gate that could race the DOM growth and falsely dismount the tail.
    if (!viewportElement || hidden) return;
    if (!force && userScrolledUp) return;
    if (force) {
      userScrolledUp = false;
      tailPinned = true;
    }
    pendingBottomScrollForce = pendingBottomScrollForce || force;
    if (bottomScrollPending) return;
    bottomScrollPending = true;
    requestAnimationFrame(() => {
      const shouldForce = pendingBottomScrollForce;
      pendingBottomScrollForce = false;
      bottomScrollPending = false;
      if (!shouldForce && userScrolledUp) return;
      if (shouldForce) {
        userScrolledUp = false;
        tailPinned = true;
      }
      if (viewportElement) {
        programmaticScroll = true;
        viewportElement.scrollTop = viewportElement.scrollHeight;
        lastTimelineScrollTop = viewportElement.scrollTop;
        // Record the exact scrollTop we wrote so handleTimelineScroll can
        // suppress the async scroll event the browser delivers for this write.
        // The event is dispatched on the next animation frame (not synchronously),
        // so it can arrive after programmaticScroll has been cleared — without
        // this guard it would be processed as a user gesture.
        programmaticScrollTarget = viewportElement.scrollTop;
        tailPinned = true;
      }
      requestAnimationFrame(() => {
        programmaticScroll = false;
        if (viewportElement) {
          lastTimelineScrollTop = viewportElement.scrollTop;
        }
        positionSettled = true;
        // Keep the target alive for one more frame to catch late-delivered
        // scroll events, then clear it.
        requestAnimationFrame(() => {
          programmaticScrollTarget = null;
        });
      });
    });
  }

  /**
   * Write a programmatic scrollTop value with the same guards scrollToBottom
   * uses: the boolean flag for same-frame scroll events plus the written-value
   * target for the async scroll event the browser delivers on a later frame.
   * Every programmatic scrollTop write on the timeline MUST go through this
   * (or scrollToBottom) — an unguarded write is processed by
   * handleTimelineScroll as a user gesture and corrupts the scroll state.
   */
  type TimelineScrollAnchor = TimelineReadingAnchor;
  let timelineReadingPosition: TimelineScrollAnchor | null = null;

  function captureTimelineAnchor(): TimelineScrollAnchor | null {
    return viewportElement ? captureTimelineReadingAnchor(viewportElement) : null;
  }

  function readingAnchorForMutation(): TimelineScrollAnchor | null {
    // Reuse the reader's position across overlapping layout and membership
    // commits, but never reuse it after input has moved the viewport.
    return viewportElement && timelineReadingPosition
      && Math.abs(viewportElement.scrollTop - timelineReadingPosition.scrollTop) < 1
      ? timelineReadingPosition : captureTimelineAnchor();
  }

  function restoreTimelineAnchor(anchor: TimelineScrollAnchor | null): void {
    if (!viewportElement || !anchor) return;
    const target = timelineReadingScrollTop(viewportElement, anchor);
    if (target === null) {
      lastTimelineScrollTop = viewportElement.scrollTop;
      timelineReadingPosition = captureTimelineAnchor();
      return;
    }
    writeProgrammaticScrollTop(target);
    timelineReadingPosition = captureTimelineAnchor();
  }

  async function applyAnchoredTimelineWindow(
    next: TimelineWindow,
    anchor = readingAnchorForMutation(),
  ): Promise<void> {
    const revision = ++timelineWindowRevision;
    const viewport = viewportElement;
    const loadId = generation();
    const transition = parentSurfaceTransitionGeneration;
    const controller = timeline();
    timelineWindowPending = true;
    timelineReadingPosition = anchor;
    timelineWindow = protectTimelineReadingWindow(next, items, anchor);
    await tick();
    if (revision === timelineWindowRevision) timelineWindowPending = false;
    if (revision !== timelineWindowRevision || viewport !== viewportElement
      || loadId !== generation() || hidden || !alive
      || controller !== timeline() || !controller?.current
      || transition !== parentSurfaceTransitionGeneration) return;
    restoreTimelineAnchor(anchor);
  }

  function cssEscape(value: string): string {
    if (typeof CSS !== 'undefined' && typeof CSS.escape === 'function') {
      return CSS.escape(value);
    }
    return value.replace(/["\\]/g, '\\$&');
  }

  function writeProgrammaticScrollTop(value: number): void {
    if (!viewportElement) return;
    const revision = ++timelineScrollWriteRevision;
    programmaticScroll = true;
    viewportElement.scrollTop = value;
    programmaticScrollTarget = viewportElement.scrollTop;
    lastTimelineScrollTop = viewportElement.scrollTop;
    requestAnimationFrame(() => {
      if (revision !== timelineScrollWriteRevision) return;
      programmaticScroll = false;
      requestAnimationFrame(() => {
        if (revision === timelineScrollWriteRevision) programmaticScrollTarget = null;
      });
    });
  }

  function handleTimelineScroll(): void {
    if (!viewportElement || hidden || programmaticScroll || timelineWindowPending || !positionSettled) return;
    const currentScrollTop = viewportElement.scrollTop;
    const pagingDirection = timelinePagingDirection(currentScrollTop, lastTimelineScrollTop,
      viewportElement.scrollHeight - viewportElement.clientHeight);
    // Suppress scroll events whose position matches a recent programmatic write.
    // The browser delivers the scroll event for a scrollTop assignment
    // asynchronously (on the next animation frame), so it can arrive after
    // programmaticScroll has been cleared. Without this guard, the event would
    // be processed as a user gesture and could falsely clear userScrolledUp.
    if (programmaticScrollTarget !== null && currentScrollTop === programmaticScrollTarget) {
      lastTimelineScrollTop = currentScrollTop;
      return;
    }
    const distanceFromBottom = timelineDistanceFromBottom();
    const hasHiddenNewerRows = timelineWindowEndIndex() < items.length;
    const scrollStateDistanceFromBottom = hasHiddenNewerRows
      ? CHAT_LIVE_TAIL_BOTTOM_THRESHOLD_PX + 1
      : distanceFromBottom;

    const nextState = nextChatScrollState({
      currentScrollTop,
      lastScrollTop: lastTimelineScrollTop,
      distanceFromBottom: scrollStateDistanceFromBottom,
      userScrolledUp,
      userScrollIntentUp,
      bottomThresholdPx: CHAT_LIVE_TAIL_BOTTOM_THRESHOLD_PX,
      scrollDeltaThresholdPx: CHAT_USER_SCROLL_DELTA_THRESHOLD_PX,
    });
    userScrolledUp = nextState.userScrolledUp;
    // Keep tailPinned as a strict mirror of !userScrolledUp so there is a
    // single source of truth. Previously tailPinned could diverge from
    // userScrolledUp, causing the ResizeObserver and shouldPreserveLiveTailOnResize
    // to use stale state.
    tailPinned = !userScrolledUp;
    timelineReadingPosition = userScrolledUp ? captureTimelineAnchor() : null;
    if (!hasHiddenNewerRows && isNearScrollBottom(nextState.distanceFromBottom, CHAT_LIVE_TAIL_BOTTOM_THRESHOLD_PX)) {
      userScrollIntentUp = false;
      lastTimelineTouchY = null;
    }

    lastTimelineScrollTop = currentScrollTop;

    if (
      positionSettled
      && pagingDirection < 0
      && currentScrollTop <= 24
      && (visibleStartIndex > 0 || hasOlderMessages)
    ) {
      void loadOlder();
      return;
    }

    // Downward re-expansion: when the user scrolls back toward the tail and
    // newer rows are still unmounted, grow the window so they remount in place.
    // Without this the tail stays hidden until an explicit jump-to-bottom.
    if (pagingDirection > 0 && hasHiddenNewerRows
      && distanceFromBottom <= CHAT_TIMELINE_EXPAND_DOWN_THRESHOLD_PX) {
      void applyAnchoredTimelineWindow(expandWindowDown(timelineWindow, items.length));
    }
  }

  function jumpToBottom(): void {
    userScrolledUp = false;
    userScrollIntentUp = false;
    lastTimelineTouchY = null;
    tailPinned = true;
    syncVisibleWindow();
    void tick().then(() => scrollToBottom(true));
  }

  function jumpToActiveTimelineStart(request: { scrollTop: number; rowKey: string | null }): void {
    if (!viewportElement) return;
    // Treat contextual navigation as explicit upward intent and update every
    // live-tail guard before the programmatic write. Resize/stream growth then
    // preserves this reading position instead of scheduling a bottom re-pin.
    userScrolledUp = true;
    userScrollIntentUp = true;
    tailPinned = false;
    bottomScrollPending = false;
    pendingBottomScrollForce = false;
    writeProgrammaticScrollTop(request.scrollTop);
  }

  function handleTimelineWheel(event: WheelEvent): void {
    if (event.deltaY < 0) {
      markUserScrollIntentUp();
      clearUserScrollIntentSoon();
      if (positionSettled && viewportElement && viewportElement.scrollTop <= 24) void loadOlder();
    } else if (event.deltaY > 0) {
      expandTimelineAtBottom();
    }
  }

  function expandTimelineAtBottom(): void {
    if (!positionSettled || !viewportElement || timelineWindowPending
      || hidden || !timelineWindowHasHiddenTail(timelineWindow, items.length)
      || viewportElement.scrollHeight - viewportElement.clientHeight - viewportElement.scrollTop > 24) return;
    void applyAnchoredTimelineWindow(expandWindowDown(timelineWindow, items.length));
  }

  function handleTimelinePointerDown(event: PointerEvent): void {
    if (event.target === event.currentTarget) {
      userScrollIntentUp = true;
      clearUserScrollIntentSoon();
    }
    onPointerDown?.(event);
  }

  function handleTimelineTouchStart(event: TouchEvent): void {
    lastTimelineTouchY = event.touches[0]?.clientY ?? null;
  }

  function handleTimelineTouchMove(event: TouchEvent): void {
    const currentY = event.touches[0]?.clientY;
    if (currentY == null || lastTimelineTouchY == null) return;
    if (currentY > lastTimelineTouchY + CHAT_USER_SCROLL_DELTA_THRESHOLD_PX) {
      markUserScrollIntentUp();
      clearUserScrollIntentSoon();
      if (positionSettled && viewportElement && viewportElement.scrollTop <= 24) void loadOlder();
    } else if (currentY < lastTimelineTouchY - CHAT_USER_SCROLL_DELTA_THRESHOLD_PX) {
      expandTimelineAtBottom();
    }
    lastTimelineTouchY = currentY;
  }

  function handleTimelineTouchEnd(): void {
    lastTimelineTouchY = null;
    clearUserScrollIntentSoon();
  }

  function handleTimelineKeydown(event: KeyboardEvent): void {
    if ((event.target as HTMLElement | null)?.closest('input, textarea, button, a, [contenteditable="true"]')) return;
    if (['ArrowUp', 'PageUp', 'Home'].includes(event.key)) {
      markUserScrollIntentUp();
      clearUserScrollIntentSoon();
      if (positionSettled && viewportElement && viewportElement.scrollTop <= 24) {
        event.preventDefault();
        void loadOlder();
      }
    } else if (['ArrowDown', 'PageDown', 'End'].includes(event.key)) {
      expandTimelineAtBottom();
    }
  }

  function nextAnimationFrame(): Promise<void> {
    if (typeof requestAnimationFrame === 'undefined') return Promise.resolve();
    return new Promise((resolve) => requestAnimationFrame(() => resolve()));
  }

  function shouldFillTimelineViewport(): boolean {
    if (!ready || userScrolledUp || visibleWindowSize() >= TIMELINE_WINDOW_MAX_ROWS * 3) return false;
    return shouldAutoLoadOlderForViewport({
      visibleStartIndex,
      hasOlderMessages,
      loadingOlderMessages,
      scrollHeight: viewportElement?.scrollHeight ?? 0,
      clientHeight: viewportElement?.clientHeight ?? 0,
    });
  }

  function scheduleTimelineViewportFill(): void {
    if (timelineViewportFillScheduled || timelineViewportFillInFlight) return;
    if (typeof requestAnimationFrame === 'undefined') return;
    timelineViewportFillScheduled = true;
    requestAnimationFrame(() => {
      timelineViewportFillScheduled = false;
      void ensureTimelineViewportFilled();
    });
  }

  /**
   * Fetch the history page before the oldest loaded row: one page while the viewport fills (the fill loop bounds
   * the requests), or enough for new rows to show when the reader pages up. Null when there is none, it failed, or a
   * newer request or another timeline superseded it.
   */
  async function fetchOlderPage(visible: boolean): Promise<TimelineBackfillResponse | null> {
    const owner = timeline();
    const key = shownKey;
    const loadId = generation();
    if (!olderMessagesCursor || !key || !owner) return null;
    const controller = new AbortController();
    olderMessagesAbortController?.abort();
    olderMessagesAbortController = controller;
    loadingOlderMessages = true;
    const superseded = () => controller.signal.aborted || shownKey !== key || generation() !== loadId;
    try {
      const response = visible
        ? await owner.olderVisible(olderMessagesCursor, controller.signal)
        : await owner.older(olderMessagesCursor, controller.signal);
      if (superseded()) return null;
      if (!response) {
        onBackfillRejected?.();
        return null;
      }
      olderMessagesCursor = response.before_cursor ?? null;
      hasOlderMessages = Boolean(response.has_more_before && olderMessagesCursor);
      onBackfill?.();
      await tick();
      return response;
    } catch (caughtError) {
      if (superseded() || (caughtError instanceof DOMException && caughtError.name === 'AbortError')) return null;
      // A stale before-cursor after compaction/lineage change is recoverable:
      // clear it so the next scroll re-fetches from the fresh window instead of
      // failing forever. Only surface a toast for genuinely unexpected errors.
      if (isRecoverableBackfillCursorError(caughtError)) {
        olderMessagesCursor = null;
        hasOlderMessages = false;
      } else if (!isConnectivityError(caughtError)) {
        // Offline/timeouts: the global banner covers it; scrolling retries.
        addToast(`Unable to load older messages: ${asApiError(caughtError).message}`, 'error');
      }
      // No scroll restore on failure: nothing mutated the timeline DOM.
      return null;
    } finally {
      if (olderMessagesAbortController === controller) {
        olderMessagesAbortController = null;
        loadingOlderMessages = false;
      }
    }
  }

  async function backfillOlderForViewportFillPreservingTail(): Promise<boolean> {
    const beforeIds = new Set(items.map(item => item.id));
    const beforeCursor = olderMessagesCursor;
    const response = await fetchOlderPage(false);
    if (!response) return false;
    await nextAnimationFrame();
    scheduleScrollToBottom(false, 1);
    return response.items.some(item => !beforeIds.has(item.id)) || beforeCursor !== olderMessagesCursor;
  }

  async function ensureTimelineViewportFilled(): Promise<void> {
    if (timelineViewportFillInFlight) return;
    timelineViewportFillInFlight = true;
    try {
      for (let attempt = 0; attempt < TIMELINE_VIEWPORT_FILL_MAX_ATTEMPTS; attempt += 1) {
        await tick();
        if (!shouldFillTimelineViewport()) break;
        if (visibleStartIndex <= 0) {
          if (!hasOlderMessages) break;
          if (!userScrolledUp && timelineWindow.end === null) {
            const changed = await backfillOlderForViewportFillPreservingTail();
            if (!changed) break;
            continue;
          }
          await loadOlder();
          await tick();
          await nextAnimationFrame();
          continue;
        }

        const beforeStart = visibleStartIndex;
        const beforeEnd = visibleEndIndex;
        const beforeCount = items.length;
        const wasTailPinned = !userScrolledUp && timelineWindow.end === null;
        const next = expandWindowUpPreservingLiveTail(timelineWindow, items.length);
        if (wasTailPinned) {
          next.start = Math.max(next.start, items.length - TIMELINE_WINDOW_MAX_ROWS * 3);
          tailWindowRows = timelineWindowSize(next, items.length);
        }
        await applyAnchoredTimelineWindow(next, wasTailPinned ? null : captureTimelineAnchor());
        await nextAnimationFrame();
        if (wasTailPinned) {
          scheduleScrollToBottom(false, 1);
        }

        const changed = beforeStart !== visibleStartIndex
          || beforeEnd !== visibleEndIndex
          || beforeCount !== items.length;
        if (!changed) break;
      }
    } finally {
      timelineViewportFillInFlight = false;
    }
  }

  async function loadOlder(): Promise<void> {
    if (!viewportElement || loadingOlderMessages) return;
    // Element-anchored restore: the reference row stays visually fixed across
    // the prepend, immune to a simultaneous tail-window change. The anchor is
    // captured immediately before each DOM-mutating apply — never before the
    // network fetch (capturing before async work snapped actively-scrolling
    // users back to the pre-fetch position).
    if (visibleStartIndex > 0) {
      loadingOlderMessages = true;
      await applyAnchoredTimelineWindow(expandWindowUp(timelineWindow, items.length));
      loadingOlderMessages = false;
    } else if (hasOlderMessages) {
      await fetchOlderPage(true);
    }
  }

  function isRecoverableBackfillCursorError(caughtError: unknown): boolean {
    const apiError = asApiError(caughtError);
    const message = (apiError.message ?? '').toLowerCase();
    return (
      apiError.status === 400
      && (message.includes('lineage') || message.includes('cursor'))
    );
  }

  $effect(() => {
    if ((!viewportElement && !timelineContentEl && !observe) || typeof ResizeObserver === 'undefined') {
      return;
    }
    // Track scroll dimensions so no-op refreshes do not produce spurious
    // bottom re-pins. Include clientHeight: composer/footer growth can shrink
    // the timeline viewport without changing scrollHeight, and a pinned tail
    // should stay pinned through that layout change.
    let lastDimensions = {
      scrollHeight: viewportElement?.scrollHeight ?? 0,
      clientHeight: viewportElement?.clientHeight ?? 0,
    };
    const observer = new ResizeObserver(() => {
      const currentDimensions = {
        scrollHeight: viewportElement?.scrollHeight ?? 0,
        clientHeight: viewportElement?.clientHeight ?? 0,
      };
      if (!chatScrollDimensionsChanged(lastDimensions, currentDimensions)) {
        return;
      }
      lastDimensions = currentDimensions;
      if (viewportElement && positionSettled && userScrolledUp && !timelineWindowPending
        && !hidden && timelineReadingPosition) {
        // Markdown, disclosure and media layout can settle after the window's
        // DOM commit. The same canonical anchor owns that later resize too.
        if (Math.abs(viewportElement.scrollTop - timelineReadingPosition.scrollTop) < 1) {
          restoreTimelineAnchor(timelineReadingPosition);
        } else {
          // Input during the programmatic-scroll guard supersedes our saved
          // position; do not rewind that gesture when late content resizes.
          timelineReadingPosition = captureTimelineAnchor();
        }
      }
      // This observer is the one bottom anchor. While the reader follows the tail (also while an opening that
      // lands at the tail settles), a block that grows after its data, metadata or image arrives is answered in
      // the same frame, after layout and before paint, so the newest message never visibly moves. A deferred
      // re-pin painted the grown block first and the last message jumped.
      // Until an opening settles, its saved mode decides: the live flags may still describe the chat left.
      const opening = positionSettled ? null : viewportStates.current();
      const following = opening !== null
        ? opening.state.mode === 'following'
        : positionSettled && tailPinned && !userScrolledUp;
      if (viewportElement && following && !hidden && !timelineWindowPending) {
        writeProgrammaticScrollTop(viewportElement.scrollHeight);
        lastDimensions = { scrollHeight: viewportElement.scrollHeight, clientHeight: viewportElement.clientHeight };
      } else if (
        // A pending bottom scroll still lands after this resize.
        positionSettled
        && shouldPreserveLiveTailOnResize({ tailPinned, autoScrollPending: bottomScrollPending })
      ) {
        scheduleScrollToBottom(false, 2);
      }
      if (positionSettled) scheduleTimelineViewportFill();
    });
    if (viewportElement) {
      observer.observe(viewportElement);
    }
    if (timelineContentEl) {
      observer.observe(timelineContentEl);
    }
    if (observe) {
      observer.observe(observe);
    }
    return () => observer.disconnect();
  });

  $effect(() => {
    shownKey;
    ready;
    displayedTimeline.length;
    visibleStartIndex;
    visibleEndIndex;
    hasOlderMessages;
    loadingOlderMessages;

    if (!shownKey || !ready || !positionSettled) return;
    scheduleTimelineViewportFill();
  });

  /** Timeline item that renders a commented source, if it is loaded. */
  function commentSourceItemId(source: FeedbackSourceRef): string | null {
    if (source.kind === 'document') {
      return items.find(item => item.kind === 'assistant_deliverable' && item.deliverable_id === source.content_ref)?.id ?? null;
    }
    if (source.kind === 'transcript' && source.conversation_id !== scope?.conversation_id) return null;
    return items.some(item => item.id === source.source_item_id) ? source.source_item_id : null;
  }

  /**
   * Bring a commented source into the rendered timeline: widen the window when it is loaded,
   * otherwise page older history in until it appears or history is exhausted.
   */
  export async function revealCommentSource(source: FeedbackSourceRef): Promise<boolean> {
    const shownConversationId = shownKey;
    if (!shownConversationId || (source.kind === 'transcript' && source.conversation_id !== scope?.conversation_id)) return false;
    for (let page = 0; page < 40; page++) {
      if (shownKey !== shownConversationId) return false;
      const id = commentSourceItemId(source);
      if (id) { scrollToTimelineItem(id); await tick(); return true; }
      if (!hasOlderMessages || !olderMessagesCursor) return false;
      while (loadingOlderMessages) await new Promise(resolve => setTimeout(resolve, 50));
      const before = items.length;
      await loadOlder();
      await tick();
      if (items.length === before && !hasOlderMessages) return false;
    }
    return false;
  }

  function scrollToTimelineItem(id: string): void {
    const total = items.length;
    const fullIndex = items.findIndex((item) => item.id === id);
    if (fullIndex >= 0 && fullIndex < visibleStartIndex) {
      const start = Math.max(0, fullIndex - 5);
      const end = Math.min(total, start + TIMELINE_WINDOW_MAX_ROWS);
      timelineWindow = { start, end: end >= total ? null : end };
    } else if (fullIndex >= 0 && fullIndex >= timelineWindowEndIndex()) {
      const end = Math.min(total, fullIndex + 6);
      const start = Math.max(0, end - TIMELINE_WINDOW_MAX_ROWS);
      timelineWindow = { start, end: end >= total ? null : end };
    }
    // The reader navigated to this row: new rows and history loads keep it in place.
    userScrolledUp = true;
    tailPinned = false;
    bottomScrollPending = false;
    pendingBottomScrollForce = false;
    void tick().then(() => {
      const node = viewportElement?.querySelector<HTMLElement>(`[data-message-id="${CSS.escape(id)}"]`);
      if (!node || !viewportElement) return;
      const viewportTop = viewportElement.getBoundingClientRect().top;
      writeProgrammaticScrollTop(Math.max(0, viewportElement.scrollTop + node.getBoundingClientRect().top - viewportTop
        - viewportElement.clientHeight / 3));
      timelineReadingPosition = captureTimelineAnchor();
    });
  }

  // ---- Find in chat (loaded when it opens) -----------------------------------
  let searchView = $state<SurfaceSearch | null>(null);
  let searchOpener: HTMLElement | null = null;
  let searchRequest = $state<SurfaceSearchRequest | null>(null);
  let searchRequests = 0;
  let searchQuery = $state('');
  let searchMatchedIds = $state(new Set<string>());
  let searchSelectedId = $state<string | null>(null);
  let searchRemoteMatch = $state<ConversationFlatSearchMatch['match'] | null>(null);
  const emptySearchMatchedIds = new Set<string>();
  let lastSeededSearchKey = '';
  const loadSearch = () => import('./SurfaceSearch.svelte');

  function showSearchMatch(targetId: string, loaded: boolean): void {
    if (loaded) {
      scrollToTimelineItem(targetId);
      return;
    }
    // A history match outside the loaded rows shows above them.
    void tick().then(() => {
      if (searchOpen && searchSelectedId === targetId) jumpToActiveTimelineStart({ scrollTop: 0, rowKey: null });
    });
  }

  function beginSearch(opener: HTMLElement | undefined): void {
    if (!searchOpen) searchOpener = opener ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    searchOpen = true;
  }

  /** Open find in chat and run it, with `seed` as its query when given. */
  export function openSearch(seed = ''): void {
    beginSearch(undefined);
    searchRequest = { id: ++searchRequests, query: seed, session: null, ref: null };
  }

  /**
   * Open find in chat without running a search and focus its field. Closing returns focus to `opener`, or to the
   * element focused before (Safari does not focus a clicked button).
   */
  export async function openFind(opener?: HTMLElement): Promise<HTMLInputElement | null> {
    beginSearch(opener);
    await loadSearch();
    await tick();
    await tick();
    const field = searchView?.field() ?? null;
    field?.focus();
    return field;
  }

  /** Earlier history to page in (loaded rows above the window, or older pages) and whether a page is loading. */
  export function earlierHistory(): { available: boolean; loading: boolean } {
    return { available: hasOlderMessages || visibleStartIndex > 0, loading: loadingOlderMessages };
  }

  /** Page in earlier history: loaded rows above the window first, then older pages. */
  export function loadEarlier(): Promise<void> {
    return loadOlder();
  }

  export function closeSearch(): void {
    searchOpen = false;
    searchRequest = null;
    searchQuery = '';
    searchMatchedIds = emptySearchMatchedIds;
    searchSelectedId = null;
    searchRemoteMatch = null;
    const opener = searchOpener;
    searchOpener = null;
    void tick().then(() => { if (opener?.isConnected) opener.focus({ preventScroll: true }); });
  }

  // A search the address asks for opens find in chat and selects its match.
  $effect(() => {
    const seed = searchSeed?.query.trim() ?? '';
    const key = `${shownKey ?? ''}|${seed}|${searchSeed?.session ?? ''}|${searchSeed?.ref ?? ''}`;
    untrack(() => {
      if (!seed) {
        lastSeededSearchKey = '';
        return;
      }
      if (key === lastSeededSearchKey) return;
      lastSeededSearchKey = key;
      searchOpen = true;
      searchRequest = { id: ++searchRequests, query: seed, session: searchSeed?.session ?? null, ref: searchSeed?.ref ?? null };
    });
  });
</script>

<div class="relative flex min-h-0 min-w-0 flex-1 flex-col">
  {#if searchOpen}
    <div class="relative z-20 h-0 min-w-0 shrink-0">
      <DeferredView load={loadSearch} label="">
        {#snippet children(loaded)}
          <loaded.default
            bind:this={searchView}
            bind:query={searchQuery}
            bind:matchedIds={searchMatchedIds}
            bind:selectedId={searchSelectedId}
            bind:remoteMatch={searchRemoteMatch}
            {items}
            scopeKey={shownKey}
            {ready}
            request={searchRequest}
            {serverSearch}
            placeholder={searchPlaceholder}
            onSelect={showSearchMatch}
            onClose={closeSearch}
          />
        {/snippet}
      </DeferredView>
    </div>
  {/if}
  {#if loadingOlderMessages}
    <!-- Keep announcements outside space-y content: even an absolutely
         positioned sr-only sibling changes its spacing selectors. -->
    <p class="sr-only" role="status" aria-live="polite">Loading earlier conversation history.</p>
  {/if}
  <TimelineViewport
    items={[]}
    hasStreamingItems={displayedTimelineHasStreaming}
    {agent}
    {compact}
    {loading}
    {error}
    {live}
    {liveLabel}
    bind:viewportElement
    bind:contentElement={timelineContentEl}
    bind:userScrolledUp
    class={className}
    contentClass="space-y-3 [overflow-anchor:auto]"
    onScroll={handleTimelineScroll}
    onPointerDown={handleTimelinePointerDown}
    onWheel={handleTimelineWheel}
    onTouchStart={handleTimelineTouchStart}
    onTouchMove={handleTimelineTouchMove}
    onTouchEnd={handleTimelineTouchEnd}
    onKeydown={handleTimelineKeydown}
    {onViewSession}
    onJumpToBottom={jumpToBottom}
    onJumpToActiveStart={jumpToActiveTimelineStart}
    autoScrollOnResize={false}
    interactionEnabled={positionSettled}
    {followPausedLabel}
    {testId}
  >
    {#if searchOpen && searchRemoteMatch}
      <section aria-label="Search match" data-chat-search-context class="border-l-2 border-accent bg-accent/10 px-4 py-3">
        <p class="text-xs font-medium capitalize text-secondary">{searchRemoteMatch.kind} · Search match</p>
        <p class="mt-1 whitespace-pre-wrap break-words text-sm text-foreground">{cleanSearchSnippet(searchRemoteMatch.snippet)}</p>
      </section>
    {/if}
    {#if holdRows || items.length === 0}
      {@render empty?.()}
    {:else}
      <ChatV2TimelineList
        {onHandoffConversation}
        items={displayedTimeline}
        loadedItems={items}
        scope={scope ?? undefined}
        cycleStates={store.cycleStates}
        runtime={store.snapshot.runtime}
        {onProviderSwitchResponse}
        {agent}
        {compact}
        {searchQuery}
        searchMatchedIds={searchOpen ? searchMatchedIds : emptySearchMatchedIds}
        {searchSelectedId}
        {preferences}
        {deliverableFreshness}
        {onViewSession}
        {onOpenWork}
      />
    {/if}
    {@render footer?.()}
  </TimelineViewport>
</div>
