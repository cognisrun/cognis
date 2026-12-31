<script lang="ts">
  import { untrack, type Snippet } from 'svelte';

  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import { renderMarkdown } from '$lib/markdown';
  import { sharedProjectProblem, type SharedProjectClient, type SharedProjectProblem } from '$lib/projects/shared';
  import { formatRelativeTime } from '$lib/time';
  import type { SharedProjectDocument, SharedProjectTaskView } from '$lib/types/api';
  import InstanceLabel from './InstanceLabel.svelte';
  import SharedProjectProblemCard from './SharedProjectProblemCard.svelte';

  /** A task of a project of another instance: what it is about and what came of it. */
  let { client, taskId, instance, news, backHref, documents }: {
    client: SharedProjectClient;
    taskId: string;
    instance: string;
    /** Goes up when the task may have changed. */
    news: number;
    backHref: string;
    documents: Snippet<[SharedProjectDocument[]]>;
  } = $props();

  let view = $state<SharedProjectTaskView | null>(null);
  let problem = $state<SharedProjectProblem | null>(null);
  let reading = 0;

  async function read(): Promise<void> {
    const attempt = ++reading;
    try {
      const found = await client.task(taskId);
      if (attempt !== reading) return;
      view = found;
      problem = null;
    } catch (error) {
      if (attempt !== reading) return;
      const why = sharedProjectProblem(error);
      if (why.kind !== 'unavailable') view = null;
      problem = why;
    }
  }
  $effect(() => { void news; untrack(() => void read()); return () => { reading += 1; }; });
</script>

<div class="mx-auto w-full max-w-4xl" data-testid="shared-project-task" data-foreign-instance={instance}>
  <a class="inline-flex min-h-11 items-center text-sm text-accent hover:text-accent-hover" href={backHref}>← Tasks</a>
  {#if view}
    <header class="border-b border-separator pb-3">
      <div class="flex flex-wrap items-start justify-between gap-2">
        <h2 class="min-w-0 text-xl font-semibold text-strong [overflow-wrap:anywhere]"><bdi>{view.task.title}</bdi></h2>
        <StatusBadge status={view.task.status} />
      </div>
      <p class="mt-1 text-sm text-muted [overflow-wrap:anywhere]">
        <bdi>{view.task.author.name}</bdi>{#if view.task.author.handle}{' '}<span class="text-quiet">{view.task.author.handle}</span>{/if}
        {#if view.task.agent_name} · <bdi>{view.task.agent_name}</bdi>{/if} · {formatRelativeTime(view.task.updated_at)}
      </p>
      <InstanceLabel {instance} class="mt-1" />
    </header>
    {#if view.task.summary}
      <section class="mt-4"><h3 class="text-sm font-semibold text-secondary">Result</h3><div class="prose prose-sm mt-2 max-w-none text-foreground [overflow-wrap:anywhere]">{@html renderMarkdown(view.task.summary)}</div></section>
    {/if}
    {#if view.documents.length}
      <section class="mt-4"><h3 class="text-sm font-semibold text-secondary">Documents</h3>{@render documents(view.documents)}</section>
    {/if}
    {#if view.description}
      <section class="mt-4"><h3 class="text-sm font-semibold text-secondary">Description</h3><div class="prose prose-sm mt-2 max-w-none text-foreground [overflow-wrap:anywhere]">{@html renderMarkdown(view.description)}</div></section>
    {/if}
    <p class="mt-6 border-t border-separator py-3 text-center text-sm text-muted">Read-only{#if problem} · No answer from {instance}, so this may be out of date{/if}</p>
  {:else if problem}
    <SharedProjectProblemCard {problem} what="task" {instance} onretry={() => void read()} />
  {:else}
    <p class="text-sm text-muted" role="status">Loading task…</p>
  {/if}
</div>
