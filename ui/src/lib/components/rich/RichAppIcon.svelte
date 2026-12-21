<script lang="ts">
  import { api } from '$lib/api/client';
  import AppIcon from '../packages/AppIcon.svelte';

  // Named package glyphs aren't included in legacy viewer_identity metadata.
  let { entry }: { entry: string } = $props();
  const configuration = $derived(api.packages.configurations().then(items =>
    items.find(item => item.entry?.id === entry && item.status !== 'removed')));
</script>

{#await configuration then item}
  {#if item?.app}
    <span class="app-entry-icon" data-testid="rich-header-icon">
      <AppIcon app={item.app} src={item.app.icon?.name ? null : item.icon_url} class="w-full h-full" />
    </span>
  {/if}
{:catch}
  <!-- A shared reader without access to the owner's apps retains the document title. -->
{/await}
