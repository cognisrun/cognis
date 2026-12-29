<script lang="ts">
  import { onMount } from 'svelte';
  import { auth } from '$lib/stores/auth';
  import { api, asApiError } from '$lib/api/client';
  import { hostAllowsObservation, postNative, nativeVisibility, nativeComposerFocus } from '$lib/native/host';
  import { wsClient } from '$lib/ws/client';
  import ChatSurface from '$lib/components/chat-surface/ChatSurface.svelte';
  import { provideChatHeaderSlot } from '$lib/components/chat/chat-header-slot';
  import type { Agent, Conversation } from '$lib/types/api';

  let { agentId }: { agentId: string } = $props();
  let conversation = $state<Conversation | null>(null), agent = $state<Agent | null>(null), error = $state('');
  let owner = $derived($auth.status === 'authenticated' ? $auth.user?.email : null);
  let selectedAgent = $derived(agentId);
  const headerSlot = provideChatHeaderSlot();
  $effect(() => {
    const account = owner;
    const id = selectedAgent;
    let active = true;
    conversation = null; agent = null; error = '';
    if (account) void (async () => {
      try {
        const available = await api.agents.detail(id);
        if (!active) return;
        if (available.is_system || available.disabled) { error = 'This agent is unavailable.'; return; }
        const direct = await api.conversations.resolve({ agent_id: id, scope: 'agent_direct' });
        if (!active) return;
        agent = available; conversation = direct;
        postNative('panel-state', { agentId: id, conversationId: direct.conversation_id });
      } catch (failure) { if (active) error = asApiError(failure).message; }
    })();
    return () => { active = false; };
  });
  $effect(() => {
    if (conversation && $nativeVisibility.visible && $nativeVisibility.focused) {
      void api.conversations.markRead(conversation.conversation_id);
    }
  });
  // A reply that arrives while the panel is in front is read as it is shown.
  onMount(() => wsClient.subscribe((event) => {
    if (event.type !== 'conversation_updated' || !event.has_unread || !conversation
        || event.conversation_id !== conversation.conversation_id || !hostAllowsObservation()) return;
    void api.conversations.markRead(conversation.conversation_id);
  }));
</script>

<section class="flex h-full min-h-0 flex-col overflow-hidden rounded-2xl border border-control-border bg-surface text-foreground" aria-label="Agent conversation">
  <header class="flex items-center gap-2 border-b border-separator bg-chrome p-3 text-foreground">
    <span class="min-w-0 flex-1 truncate">{agent?.display_name ?? agent?.name ?? 'Conversation'}</span>
    <div bind:this={$headerSlot} class="contents"></div>
    {#if conversation}<button type="button" class="text-sm text-accent hover:text-accent-hover" onclick={() => postNative('open-window', { conversationId: conversation!.conversation_id })}>Open conversation</button>{/if}
    <button type="button" aria-label="Close chat" onclick={() => postNative('dismiss', {})}>Close</button>
  </header>
  {#if error}<p role="alert" class="p-4 text-danger">{error}</p>
  {:else if conversation && agent}
    {#key conversation.conversation_id}<ChatSurface variant="panel"
      conversationId={conversation.conversation_id} agents={[agent]}
      composerFocusRequest={$nativeVisibility.visible && $nativeVisibility.focused && $nativeComposerFocus?.agentId === agentId
        ? $nativeComposerFocus?.request : null} />{/key}
  {:else}<p class="p-4 text-muted">Opening conversation…</p>{/if}
</section>
