<script lang="ts">
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import ExternalLink from 'lucide-svelte/icons/external-link';
  import { onDestroy, untrack } from 'svelte';

  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import ProjectAvatar from '$lib/components/projects/ProjectAvatar.svelte';
  import AccessibleTabs from '$lib/components/ui/AccessibleTabs.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import { createWebConversation } from '$lib/chat/start-conversation';
  import { apiUrl } from '$lib/config';
  import { CursorFeed } from '$lib/projects/cursor-feed.svelte';
  import { rememberProject } from '$lib/projects/navigation';
  import { SharedProjectClient, sharedProjectProblem, type SharedProjectProblem } from '$lib/projects/shared';
  import { openProjectWindow } from '$lib/projects/window';
  import { auth } from '$lib/stores/auth';
  import { confirmAction } from '$lib/stores/confirm';
  import { addToast } from '$lib/stores/toasts';
  import { formatRelativeTime } from '$lib/time';
  import type {
    CursorPage, SharedProjectAgent, SharedProjectChat, SharedProjectDetail, SharedProjectDocument, SharedProjectPage,
    SharedProjectPart, SharedProjectTask,
  } from '$lib/types/api';
  import InstanceLabel from './InstanceLabel.svelte';
  import SharedProjectChatView from './SharedProjectChatView.svelte';
  import SharedProjectProblemCard from './SharedProjectProblemCard.svelte';
  import SharedProjectTaskView from './SharedProjectTaskView.svelte';

  /**
   * A project of another instance, for somebody who takes part in it. It looks like a project here, without
   * what stays with its instance: schedules, sources, workflows, knowledge, apps, settings and usage.
   */
  let { projectId }: { projectId: string } = $props();

  type Tab = 'overview' | 'conversations' | 'tasks' | 'resources' | 'agents' | 'sharing';
  const ROLES = { owner: 'Owner', manager: 'Manager', member: 'Member', viewer: 'Viewer' };

  // The route shows another component for another project.
  const client = new SharedProjectClient(untrack(() => projectId));
  let project = $state<SharedProjectDetail | null>(null);
  let problem = $state<SharedProjectProblem | null>(null);
  let starting = $state(false);
  // Goes up when the chat or task on the screen changed.
  let chatNews = $state(0);
  let taskNews = $state(0);

  const documents = new CursorFeed<SharedProjectDocument>((item) => item.item_id);
  const chats = new CursorFeed<SharedProjectChat>((item) => item.chat_id);
  const tasks = new CursorFeed<SharedProjectTask>((item) => item.task_id);

  const chatId = $derived(page.url.searchParams.get('chat'));
  const taskId = $derived(page.url.searchParams.get('task'));
  const windowed = $derived(page.url.searchParams.get('window') === '1');
  const tabs = $derived<{ id: Tab; label: string }[]>([
    { id: 'overview', label: 'Overview' },
    // A part with nothing for this person has no tab.
    ...(chats.items.length ? [{ id: 'conversations' as const, label: 'Conversations' }] : []),
    ...(tasks.items.length ? [{ id: 'tasks' as const, label: 'Tasks' }] : []),
    ...(documents.items.length ? [{ id: 'resources' as const, label: 'Documents' }] : []),
    ...(project?.agents.length ? [{ id: 'agents' as const, label: 'Agents' }] : []),
    { id: 'sharing', label: 'Members' },
  ]);
  const wantedTab = $derived(page.url.searchParams.get('tab') as Tab | null);
  const tab = $derived<Tab>(tabs.some((item) => item.id === wantedTab) ? wantedTab! : 'overview');
  const isEmpty = $derived(!chats.items.length && !tasks.items.length && !documents.items.length);

  function feed<T>(load: (cursor: string | null, signal: AbortSignal) => Promise<SharedProjectPage<T>>) {
    return async (cursor: string | null, signal: AbortSignal): Promise<CursorPage<T>> => {
      const found = await load(cursor, signal);
      return { items: found.items, cursor: found.next_cursor, has_more: found.next_cursor !== null };
    };
  }

  let reading = 0;
  async function readProject(): Promise<void> {
    const attempt = ++reading;
    try {
      const found = await client.detail();
      if (attempt !== reading) return;
      project = found;
      problem = null;
    } catch (error) {
      if (attempt !== reading) return;
      const why = sharedProjectProblem(error);
      // What is on the screen stays while the other instance does not answer, and goes when the access does.
      if (why.kind !== 'unavailable') project = null;
      problem = why;
    }
  }

  let lastRead = Date.now();
  function read(parts: readonly SharedProjectPart[]): void {
    lastRead = Date.now();
    if (parts.includes('project')) void readProject();
    if (parts.includes('documents')) void documents.refresh();
    if (parts.includes('chats')) void chats.refresh();
    if (parts.includes('tasks')) void tasks.refresh();
  }

  function readAll(): void {
    read(['project', 'documents', 'chats', 'tasks']);
    chatNews += 1;
    taskNews += 1;
  }

  /** News can be missing while the other instance is not reachable, so whoever returns to the page reads again. */
  function returned(): void {
    if (document.visibilityState === 'visible' && Date.now() - lastRead > 15_000) readAll();
  }

  $effect(() => {
    untrack(() => {
      void readProject();
      documents.configure(feed((cursor, signal) => client.documents(cursor, signal)));
      chats.configure(feed((cursor, signal) => client.chats(cursor, signal)));
      tasks.configure(feed((cursor, signal) => client.tasks(cursor, signal)));
    });
    let first = true;
    return client.watch((change) => {
      if (change.unavailable) { void readProject(); return; }
      // The first news only says that somebody listens now. What was read before may be older.
      read(change.parts);
      if (first || !change.chat_id || change.chat_id === chatId) chatNews += change.parts.includes('chats') ? 1 : 0;
      if (first || !change.task_id || change.task_id === taskId) taskNews += change.parts.includes('tasks') ? 1 : 0;
      first = false;
    });
  });
  // The news of the other instance do not cover everything far down in the lists, so what is open is read again
  // from time to time. It then goes from the screen when its author hid it.
  $effect(() => {
    if (!chatId && !taskId) return;
    const timer = setInterval(() => {
      if (document.visibilityState !== 'visible') return;
      if (chatId) chatNews += 1; else taskNews += 1;
    }, 60_000);
    return () => clearInterval(timer);
  });
  onDestroy(() => { documents.dispose(); chats.dispose(); tasks.dispose(); });
  $effect(() => { if (project) rememberProject($auth.user?.email, projectId, tab); });

  function address(change: Record<string, string | null>): string {
    const url = new URL(page.url);
    for (const [name, value] of Object.entries({ chat: null, task: null, ...change })) {
      if (value === null) url.searchParams.delete(name);
      else url.searchParams.set(name, value);
    }
    return `${url.pathname}${url.search}`;
  }

  function chatHref(chat: SharedProjectChat): string {
    // The person's own chats are on this instance, where they continue them.
    return chat.conversation_id ? `/chat/${encodeURIComponent(chat.conversation_id)}` : address({ chat: chat.chat_id });
  }

  async function startChat(agent: SharedProjectAgent): Promise<void> {
    if (starting) return;
    starting = true;
    try {
      const created = await createWebConversation({ agentId: agent.agent_id, projectId });
      await goto(`/chat/${encodeURIComponent(created.conversation_id)}`);
    } catch (error) {
      addToast(error instanceof Error ? error.message : 'The chat could not be started', 'error');
    } finally {
      starting = false;
    }
  }

  async function leave(): Promise<void> {
    if (!project) return;
    const makePrivate = await confirmAction({
      title: `Leave ${project.name}?`,
      message: 'Make your conversations in this project private before leaving? Choose Cancel to keep them visible to the project.',
      confirmLabel: 'Make private and leave',
    });
    if (!makePrivate && !(await confirmAction({ title: 'Leave and keep your chats shared?', message: 'Conversations that you shared stay readable by the remaining members.', confirmLabel: 'Leave' }))) return;
    try {
      await client.leave(makePrivate);
      addToast('You left the project', 'success');
      await goto('/projects?view=all');
    } catch (error) {
      addToast(error instanceof Error ? error.message : 'You could not leave the project', 'error');
    }
  }
</script>

<svelte:window onfocus={returned} />
<svelte:head><title>{project?.name ?? 'Project'} · Cognis</title></svelte:head>

{#snippet more(list: CursorFeed<unknown>)}
  {#if list.error && !problem}
    <p class="mt-3 text-sm text-danger" role="alert">{list.error} <Button size="sm" variant="secondary" onclick={() => void list.refresh()}>Try again</Button></p>
  {:else if list.hasMore}
    <Button class="mt-3" variant="secondary" disabled={list.loading} onclick={() => void list.more()}>{list.loading ? 'Loading…' : 'Load more'}</Button>
  {/if}
{/snippet}

{#snippet chatRows(items: SharedProjectChat[])}
  <ul class="mt-3 space-y-1.5" data-testid="shared-project-chats">
    {#each items as chat (chat.chat_id)}
      <li>
        <a href={chatHref(chat)} data-sveltekit-preload-data="off" class="flex min-h-11 min-w-0 items-center gap-3 rounded-xl border border-separator bg-canvas/40 px-3 py-2 hover:border-accent/40">
          <span class="min-w-0 flex-1">
            <span class="flex min-w-0 items-center gap-2">
              {#if chat.has_unread}<span class="h-2 w-2 shrink-0 rounded-full bg-accent" data-testid="shared-chat-unread"><span class="sr-only">Unread</span></span>{/if}
              <bdi class={`min-w-0 truncate text-sm text-foreground ${chat.has_unread ? 'font-semibold' : 'font-medium'}`}>{chat.title}</bdi>
            </span>
            <span class="block truncate text-xs text-muted">
              {#if chat.is_mine}You{:else}<bdi>{chat.author.name}</bdi>{/if} with <bdi>{chat.agent_name}</bdi>
              {#if chat.last_message_at} · {formatRelativeTime(chat.last_message_at)}{/if}
            </span>
          </span>
          {#if chat.is_mine}<Badge>{chat.visibility === 'project' ? 'Shared' : 'Private'}</Badge>{:else}<Badge>Read-only</Badge>{/if}
        </a>
      </li>
    {/each}
  </ul>
{/snippet}

{#snippet taskRows(items: SharedProjectTask[])}
  <ul class="mt-3 space-y-1.5" data-testid="shared-project-tasks">
    {#each items as task (task.task_id)}
      <li>
        <a href={address({ task: task.task_id })} data-sveltekit-preload-data="off" class="flex min-h-11 min-w-0 items-center gap-3 rounded-xl border border-separator bg-canvas/40 px-3 py-2 hover:border-accent/40">
          <span class="min-w-0 flex-1">
            <bdi class="block truncate text-sm font-medium text-foreground">{task.title}</bdi>
            <span class="block truncate text-xs text-muted"><bdi>{task.author.name}</bdi> · {formatRelativeTime(task.updated_at)}</span>
          </span>
          <StatusBadge status={task.status} />
        </a>
      </li>
    {/each}
  </ul>
{/snippet}

{#snippet documentRows(items: SharedProjectDocument[])}
  <ul class="mt-3 space-y-1.5" data-testid="shared-project-documents">
    {#each items as document (document.item_id)}
      <li>
        <!-- Not preloaded: opening a document asks its instance. -->
        <a href={`/library/shared/${encodeURIComponent(document.item_id)}`} data-sveltekit-preload-data="off" class="flex min-h-11 min-w-0 items-center gap-3 rounded-xl border border-separator bg-canvas/40 px-3 py-2 hover:border-accent/40">
          <span class="min-w-0 flex-1">
            <bdi class="block truncate text-sm font-medium text-foreground">{document.title}</bdi>
            <span class="block truncate text-xs text-muted">{document.kind === 'file' ? 'File' : 'Document'} · {formatRelativeTime(document.updated_at)}</span>
          </span>
        </a>
      </li>
    {/each}
  </ul>
{/snippet}

<section class="mx-auto flex w-full max-w-7xl flex-col gap-5 p-4 pb-[calc(1rem+var(--workspace-dock-clearance,0px))] sm:p-6 sm:pb-[calc(1.5rem+var(--workspace-dock-clearance,0px))]" data-testid="shared-project" data-foreign-instance={project?.instance}>
  {#if !project}
    {#if problem}
      <SharedProjectProblemCard {problem} what="project" onretry={readAll} />
    {:else}
      <p class="text-sm text-muted" role="status">Loading project…</p>
    {/if}
  {:else}
    <div class="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
      <div class="flex min-w-0 items-start gap-4">
        <ProjectAvatar name={project.name} avatarUrl={project.avatar_url ? apiUrl(project.avatar_url) : null} class="h-16 w-16" />
        <div class="min-w-0">
          {#if !windowed}<a class="text-sm text-accent hover:text-accent-hover" href="/projects?view=all">← All projects</a>{/if}
          <h1 class={`${windowed ? '' : 'mt-2'} text-3xl font-semibold text-strong [overflow-wrap:anywhere]`}><bdi>{project.name}</bdi></h1>
          <InstanceLabel instance={project.instance} class="mt-1 text-sm" />
          {#if project.description?.trim()}<p class="mt-2 max-w-3xl text-sm text-muted [overflow-wrap:anywhere]"><bdi>{project.description}</bdi></p>{/if}
          <div class="mt-3 flex flex-wrap gap-2">
            <span data-testid="project-role"><Badge>{ROLES[project.role]}</Badge></span>
            <Badge>Owned by <bdi class="ml-1">{project.owner.display_name}</bdi></Badge>
          </div>
        </div>
      </div>
      <div class="flex shrink-0 flex-wrap gap-2">
        {#if !windowed}
          <Button variant="secondary" size="icon" title="Open project in separate window" aria-label="Open project in separate window" onclick={() => openProjectWindow(projectId, page.url)}><ExternalLink size={16} /></Button>
        {/if}
        {#if project.agents.length === 1}
          <Button disabled={starting} onclick={() => void startChat(project!.agents[0])}>New chat in project</Button>
        {:else if project.agents.length > 1}
          <Button onclick={() => void goto(address({ tab: 'agents' }))}>New chat in project</Button>
        {/if}
        <Button variant="secondary" onclick={leave}>Leave project</Button>
      </div>
    </div>

    {#if problem}
      <p class="rounded-xl border border-warning-border bg-warning-subtle p-3 text-sm text-warning" role="status">
        No answer from {project.instance}. What you see may be out of date.
        <Button class="ml-2" size="sm" variant="secondary" onclick={readAll}>Try again</Button>
      </p>
    {/if}

    {#if chatId}
      {#key chatId}<SharedProjectChatView {client} {chatId} instance={project.instance} news={chatNews} backHref={address({ tab: 'conversations' })} onread={() => void chats.refresh()} />{/key}
    {:else if taskId}
      {#key taskId}<SharedProjectTaskView {client} {taskId} instance={project.instance} news={taskNews} backHref={address({ tab: 'tasks' })} documents={documentRows} />{/key}
    {:else}
      <AccessibleTabs {tabs} activeId={tab} idPrefix="project" ariaLabel="Project sections" testIdPrefix="project-tab" onChange={(id: string) => void goto(address({ tab: id }), { replaceState: true, noScroll: true, keepFocus: true })} />
      <div id={`project-panel-${tab}`} role="tabpanel" aria-labelledby={`project-tab-${tab}`}>
        {#if tab === 'overview'}
          {#if isEmpty}
            {#if chats.loading || tasks.loading || documents.loading}
              <p class="text-sm text-muted" role="status">Loading…</p>
            {:else if chats.error || tasks.error || documents.error}
              <p class="text-sm text-danger" role="alert">{chats.error ?? tasks.error ?? documents.error} <Button size="sm" variant="secondary" onclick={readAll}>Try again</Button></p>
            {:else}
              <p class="text-sm text-muted">Nothing is shared in this project yet.</p>
            {/if}
          {/if}
          <div class="grid grid-cols-1 gap-4 lg:grid-cols-2">
            {#if chats.items.length}<Card class="min-w-0 p-4"><h2 class="text-lg font-semibold text-strong">Conversations</h2>{@render chatRows(chats.items.slice(0, 5))}</Card>{/if}
            {#if tasks.items.length}<Card class="min-w-0 p-4"><h2 class="text-lg font-semibold text-strong">Tasks</h2>{@render taskRows(tasks.items.slice(0, 5))}</Card>{/if}
            {#if documents.items.length}<Card class="min-w-0 p-4"><h2 class="text-lg font-semibold text-strong">Documents</h2>{@render documentRows(documents.items.slice(0, 5))}</Card>{/if}
          </div>
        {:else if tab === 'conversations'}
          {@render chatRows(chats.items)}{@render more(chats as CursorFeed<unknown>)}
        {:else if tab === 'tasks'}
          {@render taskRows(tasks.items)}{@render more(tasks as CursorFeed<unknown>)}
        {:else if tab === 'resources'}
          {@render documentRows(documents.items)}{@render more(documents as CursorFeed<unknown>)}
        {:else if tab === 'agents'}
          <ul class="space-y-2" data-testid="shared-project-agents">
            {#each project.agents as agent (agent.agent_id)}
              <li><Card class="flex min-w-0 items-center gap-3 rounded-2xl p-4">
                <AgentAvatar name={agent.name} avatarUrl={agent.avatar_url ? apiUrl(agent.avatar_url) : null} draggable={false} />
                <div class="min-w-0 flex-1">
                  <p class="font-medium text-strong [overflow-wrap:anywhere]"><bdi>{agent.name}</bdi></p>
                  {#if agent.description}<p class="line-clamp-2 text-sm text-muted [overflow-wrap:anywhere]"><bdi>{agent.description}</bdi></p>{/if}
                  <p class="text-xs text-quiet [overflow-wrap:anywhere]"><bdi>{agent.owner.name}</bdi> · {agent.owner.handle}</p>
                </div>
                <Button variant="secondary" disabled={starting} onclick={() => void startChat(agent)}>Chat</Button>
              </Card></li>
            {/each}
          </ul>
        {:else}
          <Card class="p-4">
            <h2 class="text-lg font-semibold text-strong">Members</h2>
            <ul class="mt-3 divide-y divide-separator" data-testid="shared-project-people">
              {#each project.people as person, index (`${person.handle}:${index}`)}
                <li class="flex min-h-11 items-center justify-between gap-3 py-2">
                  <span class="min-w-0 [overflow-wrap:anywhere]"><bdi class="text-sm text-foreground">{person.name}</bdi> <span class="text-xs text-quiet">{person.handle}</span></span>
                  {#if person.role}<span class="shrink-0 text-xs text-muted">{ROLES[person.role]}</span>{/if}
                </li>
              {/each}
            </ul>
          </Card>
        {/if}
      </div>
    {/if}
  {/if}
</section>
