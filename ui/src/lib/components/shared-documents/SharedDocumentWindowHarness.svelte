<script lang="ts">
  import DashboardSharedDocument from '$lib/components/dashboard/DashboardSharedDocument.svelte';
  import type { WorkspaceManager } from '$lib/dashboard/workspace';

  /** Like the window layer, which has a new object for a window after every change of it. */
  let windows = $state.raw([{ key: 'shared:fit_1', entityId: 'fit_1', title: '' }]);
  const manager = {
    updateMetadata: (key: string, metadata: { title?: string }) => {
      windows = windows.map((window) => (window.key === key ? { ...window, ...metadata } : window));
    },
  } as unknown as WorkspaceManager;
</script>

{#each windows as window (window.key)}
  <p data-testid="window-title">{window.title}</p>
  <DashboardSharedDocument itemId={window.entityId} {manager} windowKey={window.key} />
{/each}
