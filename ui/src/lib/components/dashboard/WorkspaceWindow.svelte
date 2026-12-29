<script lang="ts">
  import { onDestroy, onMount, untrack, type Snippet } from 'svelte';
  import { writable } from 'svelte/store';
  import { goto } from '$app/navigation';
  import FileText from 'lucide-svelte/icons/file-text';
  import Minus from 'lucide-svelte/icons/minus';
  import PanelRightClose from 'lucide-svelte/icons/panel-right-close';
  import PanelRightOpen from 'lucide-svelte/icons/panel-right-open';
  import X from 'lucide-svelte/icons/x';
  import { workspaceWindowStatusLabel } from '$lib/dashboard/workspace-activity';
  import { motionAllowed, playGenie } from '$lib/dashboard/window-motion';
  import DeliverableIcon from '$lib/components/DeliverableIcon.svelte';
  import TopicIcon from '$lib/components/TopicIcon.svelte';
  import { provideHostedWindow } from '$lib/components/document/hosted-window';
  import { provideChatHeaderHost, provideChatHeaderSlot } from '$lib/components/chat/chat-header-slot';
  import ChatHeaderMenu from '$lib/components/chat/ChatHeaderMenu.svelte';
  import type { ChatHeaderMenuItem } from '$lib/components/chat/header-menu-definition';
  import Button from '$lib/components/ui/Button.svelte';

  import {
    type WorkspaceInteraction,
    type WorkspaceManager,
    type WorkspacePreset,
    type WorkspaceSnapTarget,
    type WorkspaceWindowState,
  } from '$lib/dashboard/workspace';

  let {
    window,
    manager,
    onSnapPreview,
    inspectorExpanded,
    inspectorControlsId,
    inspectorName = 'document sidebar',
    onToggleInspector,
    parkWhenMinimized = false,
    keepOpened = false,
    canPark = () => true,
    holdsUnsentWork = () => Promise.resolve(false),
    topicIcon = undefined,
    children,
  } = $props<{
    window: WorkspaceWindowState;
    manager: WorkspaceManager;
    onSnapPreview?: (target: WorkspaceSnapTarget | null) => void;
    inspectorExpanded?: boolean;
    inspectorControlsId?: string;
    /** What the panel toggle opens and closes, for its label. */
    inspectorName?: string;
    onToggleInspector?: () => void;
    /** Unmount the body while minimized; the content must restore its own state. */
    parkWhenMinimized?: boolean;
    /** Park only a body that has not been shown yet: once mounted, it stays mounted while minimized. */
    keepOpened?: boolean;
    /** Asked when the park delay ends; false keeps the body for another delay. */
    canPark?: () => boolean;
    /** Whether a window restored minimized holds a draft or a queued send, and so mounts to keep and send it. */
    holdsUnsentWork?: () => Promise<boolean>;
    /** A topic chat's generated or chosen icon; undefined for windows that are not topic chats. */
    topicIcon?: string | null;
    children: Snippet;
  }>();

  // A document window lends its title bar to the document's own controls.
  // A window's key, and with it its kind, never changes.
  const hostsDocument = untrack(() => window.kind === 'artifact' || window.kind === 'deliverable');
  const hosted = hostsDocument ? provideHostedWindow(untrack(() => window.contentsOpen === true)) : null;
  const controlsSlot = hosted?.slot;
  // A chat window lends its title bar to the chat's header actions, the inspector toggle among them.
  const chatSlot = untrack(() => window.kind === 'conversation' || window.kind === 'agent') ? provideChatHeaderSlot() : null;
  // The window's own items (full page, layout) go into the one "…" menu: the chat's when it has one, else the window's.
  // A chat that has not mounted its header actions (still loading, or failed) leaves the window its own menu.
  let chatMenuClaims = $state(0);
  const hostItems = writable<ChatHeaderMenuItem[]>([]);
  if (chatSlot) {
    provideChatHeaderHost({
      subscribe: hostItems.subscribe,
      claimMenu: () => {
        chatMenuClaims += 1;
        return () => { chatMenuClaims -= 1; };
      },
    });
  }
  const liveBadge = hosted?.badge;
  const openLive = hosted?.openLive;
  // The reader's Contents choice is kept with the window, so a reload reopens them.
  const contentsOpen = hosted?.contentsOpen;
  $effect(() => {
    if (!contentsOpen) return;
    const open = $contentsOpen;
    if (untrack(() => window.contentsOpen ?? false) !== open) manager.updateMetadata(window.key, { contentsOpen: open });
  });
  // The document's panels dock beside its text only when the window has room for them (see WorkspaceManager).
  $effect(() => {
    void window.rect;
    void window.sidebar;
    if (hosted) hosted.panelRoom.set(manager.sidePanelRoom(window.key));
  });
  // Stale or failed data makes the closed panel's toggle the way to Live status, as the Details toggle does
  // elsewhere; once the panel is open the same toggle closes it, the badge staying on it.
  const opensLive = $derived(!!$liveBadge && !!$openLive && !inspectorExpanded);
  const toggleLabel = $derived(
    opensLive ? ($liveBadge === 'error' ? 'Data could not be loaded. Open live status' : 'Data is out of date. Open live status')
      : inspectorExpanded ? `Close ${inspectorName}` : `Open ${inspectorName}`,
  );
  function toggleInspector(): void {
    if (opensLive) $openLive?.();
    else onToggleInspector?.();
  }

  let interaction = $state.raw<{
    token: WorkspaceInteraction;
    owner: WorkspaceManager;
    pointerId: number;
    captureTarget: HTMLElement;
  } | null>(null);
  let previewRect = $state<WorkspaceWindowState['rect'] | null>(null);
  let pendingPointer: { x: number; y: number } | null = null;
  let lastPointer: { x: number; y: number } | null = null;
  let interactionFrame: number | null = null;
  let lastSnapTarget: WorkspaceSnapTarget | null = null;
  /** Re-evaluates the snap once the pointer has rested at an edge long enough, though it no longer moves. */
  let snapDwellTimer: ReturnType<typeof setTimeout> | null = null;
  let panelElement = $state<HTMLDivElement | null>(null);
  let opening = $state(true);
  let restoring = $state(false);
  let previousMinimized = false;
  let minimizationInitialized = false;
  let openingTimer: ReturnType<typeof setTimeout> | null = null;
  let restoreTimer: ReturnType<typeof setTimeout> | null = null;
  let parkTimer: ReturnType<typeof setTimeout> | null = null;
  // Once the minimize animation has played, a minimized window moves off screen, where it costs no painting.
  // Hiding it never changes a property the whole body inherits or matches (visibility, inert, pointer-events, a
  // paused animation state): in WebKit each of those restyles every element of a long chat, on minimize and again
  // on restore, which is what made switching windows slow. Instead a shield takes the pointer while the window
  // folds away, and keyboard focus that reaches a minimized window moves on past it.
  const DORMANT_AFTER_MS = 240;
  const FOCUSABLE = 'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  let dormant = $state(false);
  let dormantTimer: ReturnType<typeof setTimeout> | null = null;

  function skipFocus(event: FocusEvent): void {
    if (!current.minimized || !panelElement) return;
    const panel = panelElement;
    const from = event.relatedTarget instanceof Node ? event.relatedTarget : null;
    const forward = !from || Boolean(from.compareDocumentPosition(panel) & Node.DOCUMENT_POSITION_FOLLOWING);
    const stops = [...document.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((element) =>
      element.tabIndex >= 0 && !element.closest('.workspace-window[data-minimized="true"], [inert]'));
    const next = forward
      ? stops.find((element) => panel.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING)
      : stops.findLast((element) => panel.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_PRECEDING);
    if (next) next.focus();
    else (event.target as HTMLElement).blur();
  }
  // Quick dock switching keeps the live body (scroll, selection, open menus);
  // a window left minimized longer releases it. A window restored minimized
  // mounts only when it holds unsent work (a draft or a queued send), so its
  // content can send it before it parks; the others load when restored.
  const PARK_AFTER_MS = 30_000;
  const NON_VALUE_INPUT_TYPES = new Set(['file', 'hidden', 'button', 'submit', 'reset', 'image']);
  let parked = $state(untrack(() => parkWhenMinimized && window.minimized));
  function mountForUnsentWork(): void {
    if (!parked || !untrack(() => current.minimized)) return;
    parked = false;
    if (!parkTimer && !keepOpened) schedulePark();
  }
  function checkUnsentWork(): void {
    if (!parked) return;
    // Unknown storage state mounts the body: it must never strand a message.
    void holdsUnsentWork().then((holds: boolean) => { if (holds) mountForUnsentWork(); }, mountForUnsentWork);
  }
  checkUnsentWork();
  // Another tab may queue a send for a parked window and close; the mounted body sends it once the
  // network is back or the app is shown again.
  $effect(() => {
    if (!parked) return;
    const onVisible = () => { if (document.visibilityState === 'visible') checkUnsentWork(); };
    globalThis.addEventListener('online', checkUnsentWork);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      globalThis.removeEventListener('online', checkUnsentWork);
      document.removeEventListener('visibilitychange', onVisible);
    };
  });
  // Form fields the user changed; only their own component state holds the value.
  let editedFields = new WeakSet<Element>();
  let editedFieldList: WeakRef<Element>[] = [];
  const presets: Array<[WorkspacePreset, string]> = [
    ['center', 'Center / default'],
    ['left', 'Left 50%'],
    ['right', 'Right 50%'],
    ['maximize', 'Maximize'],
    ['restore', 'Restore'],
  ];
  const current = $derived(
    $manager.find((item: WorkspaceWindowState) => item.key === window.key) ?? window,
  );
  const focused = $derived(
    !current.minimized
    && manager.focusedTopVisibleKey() === current.key,
  );
  const interacting = $derived(interaction !== null);
  const displayedRect = $derived(previewRect ?? current.rect);
  let seenFocusRevision = $state(0);

  $effect(() => {
    if (current.minimized || current.focusRevision === seenFocusRevision) return;
    const switched = seenFocusRevision !== 0;
    seenFocusRevision = current.focusRevision;
    queueMicrotask(() => panelElement?.focus({ preventScroll: true }));
    if (switched) flashFocus();
  });

  /** Closing fades and scales the window out; a hidden window, reduced motion or no animation support closes at once. */
  function windowClose(node: Element): { duration: number; css?: (t: number) => string } {
    if (current.minimized || !motionAllowed(node)) return { duration: 0 };
    return { duration: 160, css: (t) => `opacity:${t};transform:scale(${0.94 + 0.06 * t})` };
  }

  /** A short highlight on the window that just took focus: an overlay's opacity, so it never repaints. */
  function flashFocus(): void {
    const flash = panelElement?.querySelector<HTMLElement>('.window-focus-flash');
    if (flash && motionAllowed(flash)) flash.animate([{ opacity: 0.9 }, { opacity: 0 }], { duration: 360, easing: 'ease-out' });
  }

  function recordEdit(event: Event): void {
    const field = event.target;
    if (!(field instanceof HTMLInputElement || field instanceof HTMLTextAreaElement || field instanceof HTMLSelectElement)) return;
    if (field instanceof HTMLInputElement && NON_VALUE_INPUT_TYPES.has(field.type)) return;
    if (field.closest('[data-draft-persisted]') || editedFields.has(field)) return;
    editedFields.add(field);
    editedFieldList.push(new WeakRef(field));
  }

  /**
   * A field the user changed holds input that would be lost on unmount while
   * it is still shown and, for text, not empty. Submitted forms disappear or
   * clear themselves; fields whose owner saves a draft opt out with
   * `data-draft-persisted`.
   */
  function holdsUnsavedInput(): boolean {
    editedFieldList = editedFieldList.filter((ref) => ref.deref()?.isConnected);
    return editedFieldList.some((ref) => {
      const field = ref.deref();
      if (field instanceof HTMLInputElement && (field.type === 'checkbox' || field.type === 'radio')) return true;
      return field instanceof HTMLSelectElement || (field as HTMLInputElement | HTMLTextAreaElement).value !== '';
    });
  }

  function parkNow(): boolean {
    if (holdsUnsavedInput() || !canPark()) return false;
    parked = true;
    editedFields = new WeakSet();
    editedFieldList = [];
    return true;
  }

  function schedulePark(): void {
    parkTimer = setTimeout(() => {
      parkTimer = null;
      if (keepOpened) return;
      if (!parkNow()) schedulePark();
    }, PARK_AFTER_MS);
  }

  // A page in the background is what iOS discards first when it needs memory, largest first: minimized windows
  // release their body at once instead of after the park delay.
  $effect(() => {
    if (!parkWhenMinimized || keepOpened) return;
    const release = () => {
      if (parked || !untrack(() => current.minimized)) return;
      if (parkTimer) clearTimeout(parkTimer);
      parkTimer = null;
      if (!parkNow()) schedulePark();
    };
    const onVisibility = () => { if (document.visibilityState === 'hidden') release(); };
    document.addEventListener('visibilitychange', onVisibility);
    globalThis.addEventListener('pagehide', release);
    return () => {
      document.removeEventListener('visibilitychange', onVisibility);
      globalThis.removeEventListener('pagehide', release);
    };
  });

  $effect(() => {
    const minimized = current.minimized;
    if (minimized) {
      // The window shrinks toward its dock tile while the plain minimize transition fades it out beneath.
      if (minimizationInitialized && !previousMinimized && panelElement) playGenie(panelElement, current.rect, current.key, 'to');
      // Keyboard input must not go on into a window that is hidden, whichever way it was minimized.
      if (panelElement?.contains(document.activeElement)) (document.activeElement as HTMLElement).blur();
      opening = false;
      restoring = false;
      if (restoreTimer) clearTimeout(restoreTimer);
      restoreTimer = null;
      if (!untrack(() => dormant) && !dormantTimer && !(panelElement && motionAllowed(panelElement))) {
        dormant = true;
      } else if (!untrack(() => dormant) && !dormantTimer) {
        dormantTimer = setTimeout(() => {
          dormantTimer = null;
          dormant = true;
        }, DORMANT_AFTER_MS);
      }
      if (parkWhenMinimized && !keepOpened && !parked && !parkTimer) schedulePark();
    } else {
      if (dormantTimer) clearTimeout(dormantTimer);
      dormantTimer = null;
      dormant = false;
      if (parkTimer) clearTimeout(parkTimer);
      parkTimer = null;
      parked = false;
    }
    if (!minimized && minimizationInitialized && previousMinimized) {
      if (panelElement) playGenie(panelElement, current.rect, current.key, 'from');
      restoring = true;
      if (restoreTimer) clearTimeout(restoreTimer);
      restoreTimer = setTimeout(() => {
        restoring = false;
        restoreTimer = null;
      }, 240);
    }
    previousMinimized = minimized;
    minimizationInitialized = true;
  });

  onMount(() => {
    // A new window grows out of the tile that stands for it.
    if (panelElement && !current.minimized) playGenie(panelElement, current.rect, current.key, 'from');
    openingTimer = setTimeout(() => {
      opening = false;
      openingTimer = null;
    }, 240);
  });

  onDestroy(() => {
    finishInteraction(false, true);
    if (openingTimer) clearTimeout(openingTimer);
    if (restoreTimer) clearTimeout(restoreTimer);
    if (dormantTimer) clearTimeout(dormantTimer);
    if (parkTimer) clearTimeout(parkTimer);
  });

  $effect(() => {
    // Observe canonical publications without treating metadata object identity as
    // a geometry revision. The manager decides whether the session is obsolete.
    $manager;
    if (interaction && (interaction.owner !== manager
        || interaction.token.key !== window.key
        || !manager.isInteractionActive(interaction.token))) {
      finishInteraction(false, true);
    } else if (interaction && lastPointer) {
      // Safe-area updates are reconciled by the manager without abandoning an
      // otherwise valid gesture, even if no new pointer sample arrives.
      pendingPointer = lastPointer;
      if (interactionFrame === null) interactionFrame = requestAnimationFrame(() => flushPreview());
    }
  });

  function minimize(): void {
    manager.minimize(current.key);
  }

  function startInteraction(event: PointerEvent, kind: 'move' | 'resize'): void {
    if (event.button !== 0 || interaction) return;
    if (
      kind === 'move'
      && event.target instanceof Element
      && event.target.closest('button, a, details, summary, input, [role="menu"], [data-find-bar]')
    ) return;
    event.preventDefault();
    event.stopPropagation();
    manager.raise(current.key);
    const token = manager.beginInteraction(current.key, kind, event.clientX, event.clientY);
    if (!token) return;
    const captureTarget = event.currentTarget as HTMLElement;
    try {
      captureTarget.setPointerCapture(event.pointerId);
    } catch {
      manager.abandonInteraction(token);
      return;
    }
    interaction = {
      token,
      owner: manager,
      pointerId: event.pointerId,
      captureTarget,
    };
  }

  function flushPreview(notify = true): void {
    interactionFrame = null;
    const point = pendingPointer;
    pendingPointer = null;
    if (!interaction || !point) return;
    const preview = interaction.owner.previewInteraction(interaction.token, point.x, point.y);
    if (!preview) return;
    previewRect = preview.rect;
    if (preview.snapTarget !== lastSnapTarget) {
      lastSnapTarget = preview.snapTarget;
      if (notify) onSnapPreview?.(lastSnapTarget);
    }
    clearSnapDwellTimer();
    if (notify && preview.snapPendingMs !== null) {
      snapDwellTimer = setTimeout(() => {
        snapDwellTimer = null;
        pendingPointer = point;
        flushPreview();
      }, preview.snapPendingMs);
    }
  }

  function clearSnapDwellTimer(): void {
    if (snapDwellTimer !== null) clearTimeout(snapDwellTimer);
    snapDwellTimer = null;
  }

  function moveInteraction(event: PointerEvent): void {
    if (!interaction || interaction.pointerId !== event.pointerId) return;
    event.preventDefault();
    // Preserve the exact threshold-crossing anchor even when several pointer
    // samples arrive before the next visual frame. This does no publication.
    interaction.owner.previewInteraction(interaction.token, event.clientX, event.clientY);
    pendingPointer = { x: event.clientX, y: event.clientY };
    lastPointer = pendingPointer;
    if (interactionFrame === null) interactionFrame = requestAnimationFrame(() => flushPreview());
  }

  function endInteraction(event: PointerEvent, cancelled = false): void {
    if (!interaction || interaction.pointerId !== event.pointerId) return;
    finishInteraction(cancelled);
  }

  function finishInteraction(cancelled: boolean, abandon = false): void {
    if (!interaction) return;
    if (interactionFrame !== null) cancelAnimationFrame(interactionFrame);
    interactionFrame = null;
    clearSnapDwellTimer();
    if (!abandon) flushPreview(false);
    const finished = interaction;
    // Clear ownership before release/callbacks: lostpointercapture can reenter.
    interaction = null;
    pendingPointer = null;
    lastPointer = null;
    previewRect = null;
    lastSnapTarget = null;
    if (abandon) finished.owner.abandonInteraction(finished.token);
    else finished.owner.finishInteraction(finished.token, cancelled);
    if (finished.captureTarget.hasPointerCapture?.(finished.pointerId)) {
      finished.captureTarget.releasePointerCapture(finished.pointerId);
    }
    onSnapPreview?.(null);
  }

  function applyPreset(preset: WorkspacePreset): void {
    manager.applyPreset(current.key, preset);
  }

  const windowMenuItems = $derived<ChatHeaderMenuItem[]>([
    { label: 'Open full page', icon: 'external', host: true, run: () => void goto(current.canonicalHref) },
    ...presets.map(([preset, label]): ChatHeaderMenuItem => ({ label, icon: 'layout', host: true, run: () => applyPreset(preset) })),
  ]);
  $effect(() => hostItems.set(windowMenuItems));
</script>

<svelte:window
  onpointermove={moveInteraction}
  onpointerup={endInteraction}
  onpointercancel={(event) => endInteraction(event, true)}
  onblur={() => finishInteraction(true)}
/>

<div
  bind:this={panelElement}
  aria-label={current.title}
  aria-modal="false"
  class="workspace-window pointer-events-auto fixed flex flex-col overflow-hidden rounded-2xl bg-elevated shadow-card"
  data-focused={focused}
  data-interacting={interacting}
  data-testid={`workspace-window-${current.key}`}
  data-window-key={current.key}
  data-minimized={current.minimized}
  data-dormant={dormant}
  aria-hidden={current.minimized ? 'true' : undefined}
  onfocusin={skipFocus}
  data-opening={opening}
  data-restoring={restoring}
  role="dialog"
  out:windowClose|global
  style={`left:${displayedRect.x}px;top:${displayedRect.y}px;width:${displayedRect.width}px;height:${displayedRect.height}px;z-index:${70 + current.zOrder};`}
  tabindex="-1"
  onpointerdown={() => {
    if (!current.minimized) manager.raise(current.key);
  }}
  onanimationend={(event) => {
    if (event.animationName === 'workspace-window-open') opening = false;
    if (event.animationName === 'workspace-window-restore') restoring = false;
  }}
>
  <span class="window-focus-flash" aria-hidden="true"></span>
  <span class="window-shield" aria-hidden="true"></span>
  <header
    role="presentation"
    class="window-title-bar app-keyboard-stable-header relative z-20 flex min-h-[44px] shrink-0 select-none items-center gap-1 border-b border-separator bg-chrome pl-2.5 pr-0.5"
    data-header-width
    data-testid={`workspace-window-drag-${current.key}`}
    style="touch-action:none"
    onpointerdown={(event) => startInteraction(event, 'move')}
    onpointerup={endInteraction}
    onpointercancel={(event) => endInteraction(event, true)}
    onlostpointercapture={(event) => endInteraction(event, true)}
  >
    {#if hostsDocument}
      <span class="window-document-icon flex shrink-0">
        <DeliverableIcon icon={current.icon ? { ...current.icon, alt: '' } : null}>
          {#snippet fallback()}<FileText class="h-3.5 w-3.5 text-muted" aria-hidden="true" />{/snippet}
        </DeliverableIcon>
      </span>
    {:else if topicIcon !== undefined}
      <TopicIcon icon={topicIcon} title={current.title} />
    {/if}
    <div class="min-w-0 flex-1">
      <h2 class="truncate text-sm font-semibold text-strong">{current.title}</h2>
      {#if workspaceWindowStatusLabel(current)}<p class="truncate text-xs text-muted">{workspaceWindowStatusLabel(current)}</p>{/if}
    </div>
    {#if controlsSlot}<div bind:this={$controlsSlot} class="window-controls-slot flex min-w-0 items-center" data-testid={`workspace-window-controls-${current.key}`}></div>{/if}
    {#if chatSlot}<div bind:this={$chatSlot} class="flex shrink-0 items-center" data-testid={`workspace-window-chat-controls-${current.key}`}></div>{/if}
    {#if onToggleInspector}
      <Button
        variant="ghost"
        size="glyph"
        aria-label={toggleLabel}
        aria-expanded={inspectorExpanded}
        aria-controls={inspectorControlsId}
        class={inspectorExpanded ? 'text-accent' : ''}
        data-testid={`workspace-window-inspector-${current.key}`}
        title={toggleLabel}
        data-badge={$liveBadge ?? undefined}
        onclick={toggleInspector}
      >
        {#if inspectorExpanded}<PanelRightClose />{:else}<PanelRightOpen />{/if}
        {#if $liveBadge}<i class="window-live-badge" aria-hidden="true"></i>{/if}
      </Button>
    {/if}
    <!-- A mounted chat's "…" menu is in its header actions and takes these items; otherwise the window has its own. -->
    {#if chatMenuClaims === 0}<ChatHeaderMenu items={windowMenuItems} label="Window options" />{/if}
    <div class="ml-1 flex shrink-0 items-center">
      <Button
        variant="ghost"
        size="glyph"
        aria-label="Minimize"
        data-testid={`workspace-window-minimize-${current.key}`}
        title="Minimize"
        onclick={minimize}
      ><Minus /></Button>
      <Button
        variant="ghost"
        size="glyph"
        class="button-glyph-destructive"
        aria-label="Close"
        data-testid={`workspace-window-close-${current.key}`}
        title="Close"
        onclick={() => manager.close(current.key)}
      ><X /></Button>
    </div>
  </header>

  <div class="window-body min-h-0 flex-1 overflow-hidden overscroll-contain" data-overlay-bounds data-testid={`workspace-window-body-${current.key}`} oninput={recordEdit} onchange={recordEdit}>
    {#if !(parkWhenMinimized && parked)}{@render children()}{/if}
  </div>

  <button
    aria-label="Resize window"
    class="touch-corner-resize absolute bottom-0 right-0 z-30 h-6 w-6 cursor-nwse-resize text-quiet hover:text-foreground focus-visible:bg-accent-subtle"
    data-testid={`workspace-window-resize-${current.key}`}
    style="touch-action:none;min-width:24px;min-height:24px"
    type="button"
    onpointerdown={(event) => startInteraction(event, 'resize')}
    onpointerup={endInteraction}
    onpointercancel={(event) => endInteraction(event, true)}
    onlostpointercapture={(event) => endInteraction(event, true)}
  >
    <svg
      aria-hidden="true"
      class="absolute bottom-0 right-0 h-3 w-3"
      fill="none"
      viewBox="0 0 16 16"
    >
      <path d="M5 14 14 5M10 14l4-4" stroke="currentColor" stroke-linecap="round" />
    </svg>
  </button>
</div>

<style>
  /* The title bar is the size container the document controls and the icon adapt to. */
  .window-title-bar { container-type: inline-size; }
  /* A window this narrow cannot hold the document controls, the window's buttons and the icon: the title gives
     way first (it truncates to nothing), then the icon. */
  @container (max-width: 540px) {
    .window-document-icon { display: none; }
  }
  /* An open search takes the room the title leaves free; the title truncates first. */
  .window-controls-slot:has(:global([data-find-open])) { flex: 1 1 auto; }
  .window-live-badge {
    position: absolute; top: 9px; right: 9px; width: .5rem; height: .5rem; border-radius: 9999px;
    background: rgb(var(--color-warning)); box-shadow: 0 0 0 2px rgb(var(--color-surface));
  }
  :global([data-badge='error']) > .window-live-badge { background: rgb(var(--color-danger)); }

  .window-focus-flash {
    position: absolute; inset: 0; z-index: 30; border-radius: inherit; pointer-events: none; opacity: 0;
    box-shadow: inset 0 0 0 2px rgb(var(--color-accent));
  }

  /* The window is transformed, so fixed overlays inside it (sheets, dialogs) are laid out against its box, not the
     viewport. Make the body, below the title bar, that box and tell Sheet to size itself to it. */
  .window-body {
    contain: layout;
    --overlay-host-top: 0px;
    --overlay-host-inset: 0px;
    --overlay-host-height: 100%;
    --overlay-host-bottom: 0px;
  }
  /* Focus shows in an attribute, never in the class list: a changed class restyles the window's whole body, because
     the prose styles match descendants of any `[class~="not-prose"]` element. */
  .workspace-window {
    border: 1px solid rgb(var(--color-separator) / 0.6);
  }
  .workspace-window[data-focused='true'] {
    border-color: rgb(var(--color-control-border) / 0.6);
  }
  .workspace-window {
    opacity: 1;
    transform: translateY(0) scale(1);
    transition:
      left 220ms cubic-bezier(0.2, 0.8, 0.2, 1),
      top 220ms cubic-bezier(0.2, 0.8, 0.2, 1),
      width 220ms cubic-bezier(0.2, 0.8, 0.2, 1),
      height 220ms cubic-bezier(0.2, 0.8, 0.2, 1),
      opacity 200ms ease,
      transform 220ms cubic-bezier(0.2, 0.8, 0.2, 1),
      border-color 150ms ease,
      box-shadow 150ms ease;
  }

  .workspace-window[data-opening='true'] {
    animation: workspace-window-open 220ms cubic-bezier(0.2, 0.8, 0.2, 1);
  }

  .workspace-window[data-interacting='true'] {
    transition:
      opacity 200ms ease,
      transform 220ms cubic-bezier(0.2, 0.8, 0.2, 1),
      border-color 150ms ease,
      box-shadow 150ms ease;
  }

  .workspace-window[data-minimized='true'] {
    opacity: 0;
    transform: translateY(28px) scale(0.84);
  }

  .workspace-window[data-dormant='true'] {
    translate: -300vw 0;
  }
  .window-shield {
    display: none;
    position: absolute;
    inset: 0;
    z-index: 40;
  }
  .workspace-window[data-minimized='true'] > .window-shield {
    display: block;
  }

  .workspace-window[data-restoring='true'] {
    animation: workspace-window-restore 220ms cubic-bezier(0.2, 0.8, 0.2, 1);
    opacity: 1;
    transition:
      left 220ms cubic-bezier(0.2, 0.8, 0.2, 1),
      top 220ms cubic-bezier(0.2, 0.8, 0.2, 1),
      width 220ms cubic-bezier(0.2, 0.8, 0.2, 1),
      height 220ms cubic-bezier(0.2, 0.8, 0.2, 1),
      border-color 150ms ease,
      box-shadow 150ms ease;
  }

  @keyframes workspace-window-open {
    from {
      opacity: 0;
      transform: translateY(18px) scale(0.91);
    }
  }

  @keyframes workspace-window-restore {
    from {
      transform: translateY(18px) scale(0.91);
    }
  }

  @media (prefers-reduced-motion: reduce) {
    .workspace-window,
    .workspace-window[data-opening='true'],
    .workspace-window[data-restoring='true'],
    .workspace-window[data-interacting='true'],
    .workspace-window[data-minimized='true'] {
      animation: none;
      transition: none;
    }
  }
</style>
