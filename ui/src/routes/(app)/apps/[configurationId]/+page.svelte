<script lang="ts">
  import { page } from '$app/stores';
  import AppView from '$lib/components/packages/AppView.svelte';
</script>

{#key $page.params.configurationId}
  <AppView configurationId={$page.params.configurationId ?? ''} />
{/key}
