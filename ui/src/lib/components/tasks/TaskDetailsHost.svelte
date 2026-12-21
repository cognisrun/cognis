<script lang="ts">
  import { closeTaskDetails, taskDetailsTarget } from '$lib/stores/taskDetails';

  // The log viewer (a chat surface) stays off the critical bundle path until a person asks for details.
  type PanelComponent = typeof import('./TaskDetailsPanel.svelte').default;
  let Panel = $state<PanelComponent>();
  $effect(() => {
    if ($taskDetailsTarget && !Panel) void import('./TaskDetailsPanel.svelte').then((module) => { Panel = module.default; });
  });
</script>

{#if $taskDetailsTarget && Panel}
  {#key $taskDetailsTarget.taskId}
    <Panel target={$taskDetailsTarget} onclose={closeTaskDetails} />
  {/key}
{/if}
