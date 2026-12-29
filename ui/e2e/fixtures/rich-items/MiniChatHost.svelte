<script lang="ts">
  // The app layout's mini chat host, without the rest of the shell.
  import ChatPanel from '../../../src/lib/components/chat-surface/ChatPanel.svelte';
  import { closeMiniChat, miniChatRequest } from '../../../src/lib/chat/mini-chat';
</script>

{#if $miniChatRequest}
  {@const mini = $miniChatRequest}
  {#key mini.id}
    <ChatPanel conversationId={mini.conversationId} sideThreadId={mini.sideThreadId ?? null} workItemId={mini.workItemId ?? null}
      title={mini.title} context={mini.context ?? ''} anchor={mini.anchor} onClose={closeMiniChat} />
  {/key}
{/if}
