<script lang="ts">
  import LoaderCircle from 'lucide-svelte/icons/loader-circle';
  import CollapsibleNoticeCard from '$lib/components/chat-v2/CollapsibleNoticeCard.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { stripMarkdown } from '$lib/markdown';
  import type { SideThreadStore } from '$lib/side-threads/store.svelte';
  import type { SideThread } from '$lib/side-threads/types';

  /** `/btw` card in the timeline: one line; the answer and follow-ups open in a mini chat by the card. */
  let { thread, store }: { thread: SideThread; store: SideThreadStore } = $props();
  const preview = $derived(stripMarkdown(thread.answer_preview ?? '').replace(/\s+/g, ' ').trim());
  const summaryText = $derived(thread.status === 'failed' ? 'The answer failed.'
    : preview || (thread.status === 'running' ? 'Thinking…' : 'No answer was available.'));
</script>

<div data-side-thread-card={thread.thread_id}>
  <CollapsibleNoticeCard label="Side question">
    {#snippet heading()}
      <strong title={thread.question}>{thread.question}</strong>
      <span class="card-meta text-muted">Side question</span>
    {/snippet}
    {#snippet status()}
      {#if thread.status === 'running'}
        <LoaderCircle class="h-3.5 w-3.5 animate-spin motion-reduce:animate-none" aria-hidden="true" />Answering
      {:else if thread.status === 'failed'}
        <span class="text-danger">Failed</span>
      {/if}
    {/snippet}
    {#snippet summary()}{summaryText}{/snippet}
    {#snippet actions()}
      <Button variant="link" size="inline" class="legacy-hook-link min-h-11 hover:text-accent-hover hover:no-underline sm:min-h-0"
        onclick={(event: MouseEvent) => store.open(thread.thread_id, undefined, event.currentTarget as HTMLElement)}>Open</Button>
    {/snippet}
  </CollapsibleNoticeCard>
</div>
