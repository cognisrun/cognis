<script lang="ts">
  import { goto } from '$app/navigation';
  import { page } from '$app/stores';
  import { onMount } from 'svelte';

  import { openQuickChat } from '$lib/chat/quick-chat';

  // Old links to the new-chat page open the quick composer over the chat list.
  onMount(() => {
    const params = $page.url.searchParams;
    void goto('/chat', { replaceState: true }).then(() => openQuickChat({
      projectId: params.get('project_id'),
      agentId: params.get('agent_id') ?? params.get('agent') ?? undefined,
    }));
  });
</script>

<svelte:head>
  <title>New Chat · Cognis</title>
</svelte:head>
