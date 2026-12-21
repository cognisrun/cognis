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
