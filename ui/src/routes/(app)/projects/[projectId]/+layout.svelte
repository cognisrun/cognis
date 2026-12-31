<script lang="ts">
  import type { Snippet } from 'svelte';

  import { page } from '$app/state';
  import SharedProjectPage from '$lib/components/shared-projects/SharedProjectPage.svelte';
  import { isSharedProjectId } from '$lib/projects/shared';

  /** A project has one address, whichever instance it is on. */
  let { children }: { children: Snippet } = $props();
  const projectId = $derived(page.params.projectId ?? '');
</script>

{#if isSharedProjectId(projectId)}
  {#key projectId}<SharedProjectPage {projectId} />{/key}
{:else}
  {@render children()}
{/if}
