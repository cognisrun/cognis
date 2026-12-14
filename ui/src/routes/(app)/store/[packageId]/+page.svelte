<script lang="ts">
  import { page } from '$app/stores';
  import ProductView from '$lib/components/store/ProductView.svelte';
</script>

<!-- Another package, or another project, is another page: nothing of the previous one is reused. -->
{#key `${$page.params.packageId}|${$page.url.searchParams.get('project') ?? ''}`}
  <ProductView packageId={$page.params.packageId ?? ''} projectId={$page.url.searchParams.get('project')} />
{/key}
