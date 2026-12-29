<script lang="ts" module>
  import type { ComponentProps } from 'svelte';
  import type WorkspaceDockItemComponent from './WorkspaceDockItem.svelte';

  /** What stands for a window, the same as its dock tile. */
  export interface SwitcherTile {
    title: string;
    /** Kind, agent and state in one line. */
    meta: string;
    face: ComponentProps<typeof WorkspaceDockItemComponent>;
  }
</script>

<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import WorkspaceDockItem from './WorkspaceDockItem.svelte';
  import { portal } from '$lib/actions/portal';
  import { blockingOverlayActive } from '$lib/stores/overlays';
  import { motionAllowed } from '$lib/dashboard/window-motion';
  import { windowPreview, type WindowPreview } from '$lib/dashboard/window-preview';
  import { firstSelection, ringStep, switcherStep, WINDOW_SWITCH_EVENT, type WindowSwitchDetail } from '$lib/dashboard/window-switcher';
  import type { WorkspaceManager, WorkspaceWindowState } from '$lib/dashboard/workspace';

  /**
   * The window switcher: Ctrl+Tab (Ctrl+` where a browser keeps Ctrl+Tab for its tabs) steps through the open windows
   * by recency while Ctrl is held, and releasing Ctrl opens the selected one. A quick press switches to the window used
   * before without showing anything, so two windows toggle. The order is fixed while it is open.
   */
  let { manager, tileOf, onFocusDock } = $props<{
    manager: WorkspaceManager;
    tileOf: (window: WorkspaceWindowState) => SwitcherTile | null;
    /** The way to the dock's own keyboard: Arrow Down, or the shortcut while no window is open. */
    onFocusDock: () => void;
  }>();

  /** A press shorter than this switches without showing the switcher. */
  const SHOW_AFTER_MS = 90;
  const TILE = 64;
  const STAGE = { width: 520, height: 300 };
  const EASE = 'cubic-bezier(0.2, 0.8, 0.2, 1)';

  let session = $state.raw<{ keys: string[]; returnTo: Element | null; fromView: boolean } | null>(null);
  let index = $state(0);
  let shown = $state(false);
  let showTimer: ReturnType<typeof setTimeout> | null = null;
  let catcher = $state<HTMLElement>();
  let list = $state<HTMLElement>();
  /** Escape has cancelled the switcher and is not released yet. */
  let escaped = false;
  let previews = new Map<string, WindowPreview | null>();

  // A window closed elsewhere while the switcher is open leaves the list.
  const entries = $derived.by(() => {
    const byKey = new Map<string, WorkspaceWindowState>($manager.map((item: WorkspaceWindowState) => [item.key, item]));
    return (session?.keys ?? []).flatMap((key) => {
      const window = byKey.get(key);
      const tile = window && tileOf(window);
      return window && tile ? [{ window, tile }] : [];
    });
  });
  const position = $derived(Math.min(index, entries.length - 1));
  const selected = $derived(entries[position] ?? null);

  function blocked(): boolean {
    return $blockingOverlayActive || document.querySelector('[data-blocking-overlay]') !== null;
  }

  function start(step: number, fromView = false): boolean {
    if (blocked()) return false;
    const windows: WorkspaceWindowState[] = manager.recentWindows();
    if (windows.length === 0) return false;
    session = { keys: windows.map((window) => window.key), returnTo: document.activeElement, fromView };
    index = firstSelection(windows.length, step, !windows[0].minimized);
    // An embedded page keeps the keys to itself: take the focus now, so releasing Ctrl is seen here.
    if (document.activeElement instanceof HTMLIFrameElement) catcher?.focus({ preventScroll: true });
    showTimer = setTimeout(() => {
      showTimer = null;
      shown = true;
      void tick().then(() => list?.focus({ preventScroll: true }));
    }, SHOW_AFTER_MS);
    return true;
  }

  function select(next: number): void {
    index = next;
    // A further step means the person is choosing, so there is no reason to wait.
    if (showTimer) {
      clearTimeout(showTimer);
      showTimer = null;
      shown = true;
      void tick().then(() => list?.focus({ preventScroll: true }));
    }
  }

  function end(): Element | null {
    const returnTo = session?.returnTo ?? null;
    if (showTimer) clearTimeout(showTimer);
    showTimer = null;
    session = null;
    shown = false;
    previews = new Map();
    return returnTo;
  }

  function cancel(): void {
    const returnTo = end();
    if (returnTo instanceof HTMLElement && returnTo.isConnected) returnTo.focus({ preventScroll: true });
  }

  function commit(key: string | undefined = selected?.window.key): void {
    if (!session) return;
    if (!key || key === manager.focusedTopVisibleKey()) {
      cancel();
      return;
    }
    end();
    manager.restore(key);
  }

  function keydown(event: KeyboardEvent): void {
    // Escape still held after it cancelled must not go on to close the window in front.
    if (event.key === 'Escape' && escaped && event.repeat) {
      take(event);
      return;
    }
    escaped = false;
    const step = switcherStep(event);
    if (!session) {
      if (!step || event.defaultPrevented) return;
      if (start(step)) take(event);
      else if (event.key !== 'Tab' && $manager.length === 0 && !blocked()) {
        take(event);
        onFocusDock();
      }
      return;
    }
    take(event);
    if (step) select(ringStep(position, step, entries.length));
    else if (event.key === 'ArrowRight') select(ringStep(position, 1, entries.length));
    else if (event.key === 'ArrowLeft') select(ringStep(position, -1, entries.length));
    else if (event.key === 'Home') select(0);
    else if (event.key === 'End') select(entries.length - 1);
    else if (event.key === 'Enter' || event.key === ' ') commit();
    else if (event.key === 'Escape') {
      escaped = true;
      cancel();
    }
    else if (event.key === 'ArrowDown') {
      end();
      onFocusDock();
    }
  }

  function take(event: Event): void {
    event.preventDefault();
    event.stopImmediatePropagation();
  }

  function keyup(event: KeyboardEvent): void {
    if (session && event.key === 'Control') commit();
  }

  /** The same keys, pressed while a sandboxed view has the focus. */
  function forwarded(event: Event): void {
    const { back, held } = (event as CustomEvent<WindowSwitchDetail>).detail;
    // A view ends only what a view began.
    if (!held) {
      if (session?.fromView) commit();
    } else if (session) select(ringStep(position, back ? -1 : 1, entries.length));
    else start(back ? -1 : 1, true);
  }

  /** Ctrl released where no key event reached the page: the next pointer move tells. */
  function hover(event: PointerEvent, at: number): void {
    if (!event.ctrlKey) commit();
    else if (at !== position) select(at);
  }

  // The preview is built once per window and switch, a frame after its selection, so stepping quickly never waits for it.
  function stage(node: HTMLElement, key: string): { destroy(): void } {
    const show = () => {
      if (!previews.has(key)) {
        const panel = document.querySelector<HTMLElement>(`.workspace-window[data-window-key="${CSS.escape(key)}"]`);
        previews.set(key, panel && windowPreview(panel, STAGE.width, STAGE.height));
      }
      const preview = previews.get(key);
      if (!preview) return;
      preview.element.className = 'switcher-shot';
      node.replaceChildren(preview.element);
      node.dataset.live = 'true';
      preview.settle();
    };
    let frame = 0;
    if (previews.has(key)) show();
    else frame = requestAnimationFrame(() => { frame = requestAnimationFrame(show); });
    if (motionAllowed(node)) {
      node.animate([{ opacity: 0, transform: 'scale(0.97)' }, { opacity: 1, transform: 'scale(1)' }], { duration: 180, easing: EASE });
    }
    return { destroy: () => cancelAnimationFrame(frame) };
  }

  /** The switcher grows in; a window that opens from it has its own motion, so it only fades out. */
  function grow(node: Element): { duration: number; css?: (t: number, u: number) => string } {
    return motionAllowed(node) ? { duration: 160, css: (t, u) => `opacity:${t};transform:scale(${1 - 0.04 * u * u})` } : { duration: 0 };
  }
  function vanish(node: Element): { duration: number; css?: (t: number) => string } {
    return motionAllowed(node) ? { duration: 120, css: (t) => `opacity:${t}` } : { duration: 0 };
  }

  $effect(() => {
    if (shown && list) list.querySelector(`[data-switcher-index="${position}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  });
  // Nothing left to choose from: every window was closed while the switcher was open.
  $effect(() => { if (session && entries.length === 0) cancel(); });
  $effect(() => {
    window.addEventListener(WINDOW_SWITCH_EVENT, forwarded);
    return () => window.removeEventListener(WINDOW_SWITCH_EVENT, forwarded);
  });
  onDestroy(() => { end(); });
</script>

<svelte:window onkeydowncapture={keydown} onkeyupcapture={keyup} onblur={() => { if (session) cancel(); }} />

<span bind:this={catcher} class="sr-only" tabindex="-1" data-blocking-overlay={session ? '' : undefined}></span>

{#if shown && selected}
  <div
    use:portal
    class="switcher"
    role="presentation"
    data-testid="window-switcher"
    onpointerdown={(event) => { event.preventDefault(); if (event.target === event.currentTarget) cancel(); }}
    oncontextmenu={(event) => event.preventDefault()}
  >
    <div class="switcher-panel" in:grow out:vanish>
      <div class="switcher-stage" aria-hidden="true">
        {#key selected.window.key}
          <div class="switcher-preview" data-testid="window-switcher-preview" use:stage={selected.window.key}>
            <span class="switcher-stand-in"><WorkspaceDockItem {...selected.tile.face} /></span>
          </div>
        {/key}
      </div>
      <div
        bind:this={list}
        class="switcher-strip"
        role="listbox"
        aria-label="Switch window"
        aria-orientation="horizontal"
        aria-activedescendant={`window-switcher-${position}`}
        tabindex="-1"
      >
        <div class="switcher-row" style={`width:${entries.length * TILE}px`}>
          <span class="switcher-selection" aria-hidden="true" style={`transform:translate3d(${position * TILE}px,0,0)`}></span>
          {#each entries as { window, tile }, at (window.key)}
            <Button
              variant={null}
              size={null}
              id={`window-switcher-${at}`}
              class="switcher-tile"
              role="option"
              tabindex={-1}
              aria-selected={at === position}
              aria-label={`${tile.title}, ${tile.meta}`}
              data-switcher-index={at}
              data-switcher-key={window.key}
              data-minimized={window.minimized}
              onpointermove={(event) => hover(event, at)}
              onpointerdown={(event) => { event.preventDefault(); commit(window.key); }}
              onclick={() => commit(window.key)}
            ><WorkspaceDockItem {...tile.face} /></Button>
          {/each}
        </div>
      </div>
      <div class="switcher-caption" aria-hidden="true">
        <p class="switcher-title" data-testid="window-switcher-title">{selected.tile.title}</p>
        <p class="switcher-meta">{selected.tile.meta}</p>
      </div>
    </div>
  </div>
{/if}

<style>
  .switcher { position: fixed; inset: 0; z-index: 90; display: grid; place-items: center; padding: 24px; }
  .switcher-panel {
    display: flex; flex-direction: column; align-items: center; width: fit-content; min-width: min(576px, 100%);
    max-width: min(920px, 100%); min-height: 0; border-radius: 22px; background: rgb(var(--color-chrome));
    border: 1px solid rgb(var(--color-control-border) / 0.6); box-shadow: var(--shadow-overlay);
  }
  .switcher-stage { display: grid; width: 100%; height: 340px; padding: 20px 28px; }
  .switcher-preview { display: grid; min-width: 0; min-height: 0; place-items: center; }
  .switcher-preview :global(.switcher-shot) { border-radius: 10px; box-shadow: 0 0 0 1px rgb(var(--color-separator)); }
  /* A still picture: nothing in the copy moves. */
  .switcher-preview :global(.switcher-shot *) { animation: none !important; transition: none !important; }
  .switcher-stand-in { transform: scale(2); }
  .switcher-strip {
    max-width: 100%; overflow-x: auto; overscroll-behavior: contain; scrollbar-width: none; padding: 0 28px; outline: none;
  }
  /* The row holds the keyboard focus, but the ring belongs to the selected window. */
  .switcher-strip:focus-visible { box-shadow: none; }
  .switcher-strip::-webkit-scrollbar { display: none; }
  .switcher-row { position: relative; display: flex; }
  .switcher-row :global(.switcher-tile) {
    position: relative; display: grid; flex: none; width: 64px; height: 64px; padding: 0; place-items: center; border-radius: 16px; background: transparent;
  }
  .switcher-row :global(.switcher-tile[data-minimized='true'] > *) { opacity: 0.6; }
  .switcher-selection {
    position: absolute; left: 0; top: 0; width: 64px; height: 64px; border-radius: 16px;
    background: rgb(var(--color-accent) / 0.16); box-shadow: inset 0 0 0 2px rgb(var(--color-accent));
    transition: transform 160ms cubic-bezier(0.2, 0.8, 0.2, 1);
  }
  .switcher-caption { width: 0; min-width: 100%; padding: 12px 28px 18px; text-align: center; }
  .switcher-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 15px; line-height: 20px; font-weight: 600; color: rgb(var(--color-strong)); }
  .switcher-meta { min-height: 16px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; line-height: 16px; color: rgb(var(--color-secondary)); }
  @media (max-height: 560px) { .switcher-stage { display: none; } .switcher-strip { padding-top: 20px; } }
  @media (prefers-reduced-motion: reduce) { .switcher-selection { transition: none; } }
</style>
