<script lang="ts">
  import WorkspaceWindow from './WorkspaceWindow.svelte';
  import type { WorkspaceManager, WorkspaceWindowState } from '$lib/dashboard/workspace';

  let {
    window,
    manager,
    inspectorExpanded,
    inspectorControlsId,
    onToggleInspector,
    parkWhenMinimized = false,
    canPark = () => true,
    holdsUnsentWork,
  } = $props<{
    window: WorkspaceWindowState;
    manager: WorkspaceManager;
    inspectorExpanded?: boolean;
    inspectorControlsId?: string;
    onToggleInspector?: () => void;
    parkWhenMinimized?: boolean;
    canPark?: () => boolean;
    holdsUnsentWork?: () => Promise<boolean>;
  }>();
</script>

<WorkspaceWindow {window} {manager} {inspectorExpanded} {inspectorControlsId} {onToggleInspector} {parkWhenMinimized} {canPark} {holdsUnsentWork}>
  {#snippet children()}
    <input data-testid="workspace-child-state" value="preserved" />
  {/snippet}
</WorkspaceWindow>
