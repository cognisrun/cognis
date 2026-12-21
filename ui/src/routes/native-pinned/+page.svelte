<script lang="ts">
  import { page } from '$app/stores';
  import { isNativeHost } from '$lib/native/host';
  import { auth } from '$lib/stores/auth';
  import ConfirmDialog from '$lib/components/ui/ConfirmDialog.svelte';
  import ToastViewport from '$lib/components/ToastViewport.svelte';
  import { deviceDataReady } from '$lib/offline/session';
  import NativeDirectConversation from '$lib/components/chat/NativeDirectConversation.svelte';

  // The Mac app's agent panel: an agent's direct chat in a small window.
  const agentId = $derived($page.url.searchParams.get('agent'));
</script>

{#if isNativeHost() && $auth.status === 'authenticated' && $deviceDataReady}
  <ConfirmDialog />
  <ToastViewport />
  <main class="h-dvh min-h-0 overflow-hidden" data-testid="native-pinned-surface">
    {#key $auth.user?.email}
    {#if agentId}
      {#key agentId}
      <NativeDirectConversation {agentId} />
      {/key}
    {/if}
    {/key}
  </main>
{:else}<p class="p-4 text-muted">Sign in through the main Cognis window.</p>{/if}
