<script lang="ts" module>
  /** Reading position of documents whose minimized window released its body, by window. */
  const savedScroll = new Map<string, { ref: string; top: number }>();
</script>

<script lang="ts">
  import { api } from '$lib/api/client';
  import ResourceReader from '$lib/components/library/ResourceReader.svelte';
  import { libraryHref, type LibraryItem } from '$lib/library';
  import { normalizeRichDeliverable, richCanvas, richPresentation } from '$lib/rich-deliverable';
  import { preloadRichViewer } from '$lib/components/rich/preload';
  import type { WorkspaceManager } from '$lib/dashboard/workspace';

  let { kind, id, manager, windowKey, sidebarOpen, onSidebarChange }: {
    kind: 'artifact' | 'deliverable';
    id: string;
    manager: WorkspaceManager;
    windowKey: string;
    /** The window's sidebar toggle state; undefined until the document reports its default. */
    sidebarOpen?: boolean;
    onSidebarChange?: (open: boolean) => void;
  } = $props();

  let root = $state<HTMLElement>();
  /**
   * Escape dismisses what the document has open before it closes the window: the search bar, then a
   * menu in the document or in the title bar's controls.
   */
  export function handleEscape(): boolean {
    const panel = root?.closest('[data-window-key]');
    const close = panel?.querySelector<HTMLElement>('[data-find-bar] button[aria-label="Close search"]');
    if (close) { close.click(); return true; }
    const menu = panel?.querySelector<HTMLDetailsElement>('details[open]');
    if (!menu) return false;
    menu.open = false;
    menu.querySelector('summary')?.focus();
    return true;
  }

  let item = $state<LibraryItem | null>(null);
  let error = $state('');
  let retry = $state(0);
  let dirty = $state(false);
  let busy = $state(false);

  /**
   * A minimized window may unmount the document only when nothing unsaved or in flight would be lost. A PDF keeps
   * its own page and scroll state, which a remount would reset to the first page.
   */
  export function canPark(): boolean {
    return !dirty && !busy && !root?.querySelector('.pdf-viewport');
  }
  const resourceKind = $derived(kind);
  const resourceId = $derived(id);

  $effect(() => manager.registerCloseGuard(windowKey, () => (
    !busy && (!dirty || confirm('Discard unsaved artifact changes?'))
  )));

  $effect(() => {
    const type = resourceKind;
    const ref = resourceId;
    void retry;
    let cancelled = false;
    item = null;
    error = '';
    // The viewer loads while the metadata is read, not after it.
    if (type === 'deliverable') preloadRichViewer();
    void api.library.item(type, ref).then((value) => {
      if (!cancelled) {
        item = value;
        manager.updateMetadata(windowKey, { title: value.title || 'Untitled document', icon: value.icon ?? null, appConfigurationId: value.app_configuration_id ?? null });
      }
    }).catch((caught) => {
      if (!cancelled) error = caught instanceof Error ? caught.message : 'Resource unavailable.';
    });
    return () => { cancelled = true; };
  });

  const scroller = () => root?.querySelector<HTMLElement>('main[aria-label="Document preview"]') ?? null;

  // The window releases the document's body while minimized; it comes back at the same reading position. The
  // content renders in stages, so the position is applied once the document is tall enough (or given up after 3 s).
  $effect(() => {
    const key = windowKey;
    const ref = `${resourceKind}:${resourceId}`;
    const element = root;
    if (!item || !element) return;
    const saved = savedScroll.get(key);
    savedScroll.delete(key);
    let frame = 0;
    // Recorded as it changes: the body is already detached when this effect is torn down.
    let top = saved?.ref === ref ? saved.top : 0;
    const onScroll = (event: Event) => {
      if (event.target === scroller()) top = (event.target as HTMLElement).scrollTop;
    };
    element.addEventListener('scroll', onScroll, { capture: true, passive: true });
    if (saved && saved.ref === ref && saved.top > 0) {
      const until = performance.now() + 3_000;
      const apply = () => {
        const element = scroller();
        if (element && element.scrollHeight - element.clientHeight >= saved.top) element.scrollTop = saved.top;
        else if (performance.now() < until) frame = requestAnimationFrame(apply);
        else if (element) element.scrollTop = saved.top;
      };
      frame = requestAnimationFrame(apply);
    }
    return () => {
      cancelAnimationFrame(frame);
      element.removeEventListener('scroll', onScroll, { capture: true });
      if (top > 0) savedScroll.set(key, { ref, top });
    };
  });

  // A wide canvas or a dashboard takes the window's full width; any other document opens at its text column.
  function reportLayout(payload: unknown): void {
    if (!payload) {
      manager.setWideContent(windowKey, false);
      return;
    }
    const { metadata } = normalizeRichDeliverable(payload);
    manager.setWideContent(windowKey, richCanvas(metadata) === 'wide' || richPresentation(metadata) === 'dashboard');
  }
</script>

<div bind:this={root} class="flex h-full min-h-0 flex-col" data-testid="dashboard-document">
  {#if item}
    <ResourceReader {item} {sidebarOpen} {onSidebarChange}
      onRichPayload={reportLayout}
      onRevision={(updated) => manager.navigateDocument(windowKey, {
        kind: updated.kind,
        entityId: updated.id,
        title: updated.title || 'Untitled document',
        canonicalHref: libraryHref(updated),
        icon: updated.icon ?? null,
      })}
      onDirtyChange={(value) => { dirty = value; }}
      onBusyChange={(value) => { busy = value; }}
    />
  {:else if error}
    <div role="alert" class="p-6 text-sm">
      <p class="text-danger">{error}</p>
      <button class="min-h-11 text-accent" onclick={() => retry++}>Retry</button>
    </div>
  {:else}
    <p role="status" class="p-6 text-sm text-muted">Loading resource…</p>
  {/if}
</div>
