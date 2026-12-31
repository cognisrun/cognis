<script lang="ts">
  import SharedDocumentPage from '$lib/components/shared-documents/SharedDocumentPage.svelte';
  import type { WorkspaceManager } from '$lib/dashboard/workspace';

  /** A dashboard window with a document that a person on another instance shared. */
  let { itemId, manager, windowKey, sidebarOpen, onSidebarChange }: {
    itemId: string; manager: WorkspaceManager; windowKey: string;
    /** The window owns the state of the side panel, and has its toggle. */
    sidebarOpen?: boolean; onSidebarChange?: (open: boolean) => void;
  } = $props();
  let root = $state<HTMLElement>();
  let revision = $state<string | null>(null);

  /** Escape closes the document's search bar or menu before it closes the window. */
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

  /** An unsent comment or message, or the older revision that is shown, lives only here, so the body stays mounted. */
  export function canPark(): boolean {
    if (revision) return false;
    // A draft can also belong to a discussion that is not on the screen.
    return !root?.querySelector('[data-unsent]') && ![...root?.querySelectorAll('textarea') ?? []].some(field => field.value.trim());
  }
</script>

<div bind:this={root} class="flex h-full min-h-0 flex-col" data-testid="dashboard-shared-document">
  <SharedDocumentPage {itemId} {revision} onRevision={value => { revision = value; }} windowed {sidebarOpen} {onSidebarChange}
    onTitle={title => manager.updateMetadata(windowKey, { title })} />
</div>
