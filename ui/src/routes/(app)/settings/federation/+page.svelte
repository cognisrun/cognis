<script lang="ts">
  import { goto } from '$app/navigation';
  import { onMount } from 'svelte';

  // Clean-URL deep link; see ../system/+page.svelte for the redirect layers.
  onMount(() => {
    void goto('/settings?tab=federation', { replaceState: true });
  });
</script>

<svelte:head>
  <title>Settings · federation · Cognis</title>
  <meta http-equiv="refresh" content="0; url=/settings?tab=federation" />
</svelte:head>

<div class="flex min-h-[40vh] items-center justify-center p-8 text-sm text-muted">
  Opening settings…
</div>
