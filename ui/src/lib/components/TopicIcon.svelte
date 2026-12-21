<script lang="ts">
  import { Icon } from 'lucide-svelte';
  import {
    conversationIconName,
    loadConversationIconNodes,
    topicInitials,
    type ConversationIconNodes,
  } from '$lib/conversation-icons';

  /**
   * A conversation's topic icon in a small rounded tile. Shows the title's
   * initials until the lazy icon chunk arrives, and whenever the conversation
   * has no (known) icon.
   */
  type Props = {
    icon?: string | null;
    title?: string | null;
    class?: string;
    iconClass?: string;
  };
  let { icon = null, title = null, class: className = 'h-5 w-5 text-xs tracking-tighter', iconClass = 'h-3.5 w-3.5' }: Props = $props();

  let nodes = $state<ConversationIconNodes | null>(null);
  const name = $derived(conversationIconName(icon));
  const node = $derived(name && nodes ? nodes[name] ?? null : null);
  const initials = $derived(topicInitials(title));

  // Runs again when an icon arrives live (for example a generated one) on a mounted row.
  $effect(() => {
    if (!name || nodes) return;
    let live = true;
    loadConversationIconNodes().then(
      (loaded) => { if (live) nodes = loaded; },
      () => undefined, // Initials stay; the next mount retries the chunk.
    );
    return () => { live = false; };
  });
</script>

{#if name || initials}
  <span
    class={`inline-flex shrink-0 items-center justify-center rounded-md bg-surface-subtle font-semibold leading-none text-muted ${className}`}
    aria-hidden="true"
    data-testid="topic-icon"
    data-icon={node ? name : undefined}
  >
    {#if node}
      <Icon name={name ?? undefined} iconNode={node} class={iconClass} strokeWidth={1.8} />
    {:else}
      {initials}
    {/if}
  </span>
{/if}
