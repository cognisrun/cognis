<script lang="ts">
  import { onMount, tick, untrack } from 'svelte';

  import ForeignFiles from '$lib/components/federation/ForeignFiles.svelte';
  import TimelineItemRenderer from '$lib/components/timeline/TimelineItemRenderer.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { renderMarkdown } from '$lib/markdown';
  import { sharedProjectProblem, type SharedProjectClient, type SharedProjectProblem } from '$lib/projects/shared';
  import type { SharedProjectChat, SharedProjectMessage } from '$lib/types/api';
  import InstanceLabel from './InstanceLabel.svelte';
  import SharedProjectProblemCard from './SharedProjectProblemCard.svelte';

  /** A chat that somebody else shares with a project of another instance. It can only be read. */
  let { client, chatId, instance, news, backHref, onread }: {
    client: SharedProjectClient;
    chatId: string;
    instance: string;
    /** Goes up when the chat may have changed. */
    news: number;
    backHref: string;
    /** The person saw everything that there is. */
    onread: () => void;
  } = $props();

  let chat = $state<SharedProjectChat | null>(null);
  let messages = $state<SharedProjectMessage[]>([]);
  let older = $state<string | null>(null);
  let problem = $state<SharedProjectProblem | null>(null);
  let loadingOlder = $state(false);
  let end = $state<HTMLElement | null>(null);
  let reading = 0;

  function byPlace(first: SharedProjectMessage, second: SharedProjectMessage): number {
    const [a, b] = [first, second].map((message) => message.id.split('.').map(Number));
    return a[0] - b[0] || a[1] - b[1];
  }

  async function read(): Promise<void> {
    const attempt = ++reading;
    const atEnd = !end || end.getBoundingClientRect().top <= window.innerHeight + 80;
    try {
      const found = await client.chat(chatId);
      if (attempt !== reading) return;
      const newest = new Map(found.messages.map((message) => [message.id, message]));
      const joins = messages.some((message) => newest.has(message.id));
      if (joins) {
        // Keep the older pages that were loaded. They end where the new page begins.
        messages = [...messages.filter((message) => !newest.has(message.id)), ...found.messages].sort(byPlace);
      } else {
        messages = found.messages;
        older = found.older_cursor;
      }
      const isFirst = !chat;
      chat = found.chat;
      problem = null;
      if (isFirst || atEnd) { await tick(); end?.scrollIntoView({ block: 'end' }); }
      if (found.chat.has_unread && found.chat.last_message_at && document.visibilityState === 'visible') {
        await client.markRead(chatId, found.chat.last_message_at).then(onread, () => undefined);
      }
    } catch (error) {
      if (attempt !== reading) return;
      const why = sharedProjectProblem(error);
      // Whoever lost the access keeps nothing on the screen.
      if (why.kind !== 'unavailable') { chat = null; messages = []; older = null; }
      problem = why;
    }
  }

  async function readOlder(): Promise<void> {
    if (!older || loadingOlder) return;
    loadingOlder = true;
    try {
      const found = await client.chat(chatId, older);
      const known = new Set(messages.map((message) => message.id));
      messages = [...found.messages.filter((message) => !known.has(message.id)), ...messages];
      older = found.older_cursor;
    } catch (error) {
      problem = sharedProjectProblem(error);
    } finally {
      loadingOlder = false;
    }
  }

  $effect(() => { void news; untrack(() => void read()); });
  onMount(() => {
    const visible = () => { if (document.visibilityState === 'visible' && chat?.has_unread) void read(); };
    document.addEventListener('visibilitychange', visible);
    return () => { reading += 1; document.removeEventListener('visibilitychange', visible); };
  });
</script>

<div class="mx-auto w-full max-w-4xl" data-testid="shared-project-chat" data-foreign-instance={instance}>
  <a class="inline-flex min-h-11 items-center text-sm text-accent hover:text-accent-hover" href={backHref}>← Conversations</a>
  {#if chat}
    <header class="border-b border-separator pb-3">
      <h2 class="text-xl font-semibold text-strong [overflow-wrap:anywhere]"><bdi>{chat.title}</bdi></h2>
      <p class="mt-1 text-sm text-muted [overflow-wrap:anywhere]"><bdi>{chat.author.name}</bdi>{#if chat.author.handle}{' '}<span class="text-quiet">{chat.author.handle}</span>{/if} with <bdi>{chat.agent_name}</bdi></p>
      <InstanceLabel {instance} class="mt-1" />
    </header>
    {#if older}<div class="mt-3 text-center"><Button variant="secondary" size="sm" disabled={loadingOlder} onclick={() => void readOlder()}>{loadingOlder ? 'Loading…' : 'Show older messages'}</Button></div>{/if}
    <ol class="mt-4 space-y-5" aria-label="Conversation messages" aria-live="polite">
      {#each messages as message (message.id)}
        <li>
          {#if message.content.trim()}
            <TimelineItemRenderer agent={null} avatarUrl={null} item={{
              id: message.id, kind: 'message', role: message.role, content: message.content, html: renderMarkdown(message.content),
              seq: null, timestamp: message.created_at, runtime: { agent_name: chat.agent_name }, attachments: [],
            }} />
          {/if}
          {#if message.files.length}
            <ForeignFiles files={message.files.map((file) => ({ item_id: file.item_id, title: file.title, href: null, picture: false, size_bytes: null }))} />
          {/if}
        </li>
      {:else}
        <li class="text-sm text-muted">No messages yet.</li>
      {/each}
    </ol>
    <p bind:this={end} class="mt-6 border-t border-separator py-3 text-center text-sm text-muted [overflow-wrap:anywhere]" data-testid="shared-conversation-banner">Read-only · <bdi>{chat.author.name}</bdi></p>
    {#if problem}<p class="pb-3 text-center text-sm text-warning" role="status">No answer from {instance}. Newer messages may be missing.</p>{/if}
  {:else if problem}
    <SharedProjectProblemCard {problem} what="conversation" {instance} onretry={() => void read()} />
  {:else}
    <p class="text-sm text-muted" role="status">Loading conversation…</p>
  {/if}
</div>
