<script lang="ts">
  import { onMount } from 'svelte';
  import WorkspaceWindow from '../../src/lib/components/dashboard/WorkspaceWindow.svelte';
  import SurfaceConversation from '../../src/lib/components/chat-surface/SurfaceConversation.svelte';
  import ChatSurface from '../../src/lib/components/chat-surface/ChatSurface.svelte';
  import ChatPanel from '../../src/lib/components/chat-surface/ChatPanel.svelte';
  import AgentQuickChatModal from '../../src/lib/components/dashboard/AgentQuickChatModal.svelte';
  import type { Agent, BackgroundWorkItem } from '../../src/lib/types/api';
  import SessionLogsDrawer from '../../src/lib/components/tasks/SessionLogsDrawer.svelte';
  import SurfaceSession from '../../src/lib/components/chat-surface/SurfaceSession.svelte';
  import SessionDetailsButton from '../../src/lib/components/session/SessionDetailsButton.svelte';
  import TimelineOngoingWorkDrawer from '../../src/lib/components/timeline/TimelineOngoingWorkDrawer.svelte';
  import SharedInspectorTabs from '../../src/lib/components/inspector/SharedInspectorTabs.svelte';
  import ConversationInfoDrawer from '../../src/lib/components/ConversationInfoDrawer.svelte';
  import type { WorkstreamRef } from '../../src/lib/chat-v2/types';
  import type { StepRun } from '../../src/lib/types/api';
  import { WorkspaceManager, serializeWorkspaceWindows } from '../../src/lib/dashboard/workspace';
  import { ConversationWorkspace } from '../../src/lib/dashboard/conversation-workspace';
  import { conversationTimelineScope, sessionTimelineScope } from '../../src/lib/chat-v2/types';
  import { offlineCache } from '../../src/lib/offline/cache';

  const count = Number(new URLSearchParams(location.search).get('windows') ?? 1);
  const surface = new URLSearchParams(location.search).get('surface');
  // A signed-in account shares one controller and timeline per conversation, as in the app.
  const owner = new URLSearchParams(location.search).get('owner');
  let ownerReady = $state(!owner);
  if (owner) void offlineCache.setOwner(owner).then(() => { ownerReady = true; });
  let logsOpen = $state(false);
  let childInspectorOpen = $state(false);
  const childNode: WorkstreamRef = {
    key: 'acceptance-delegate', root_key: 'acceptance-root', parent_key: 'acceptance-root',
    kind: 'delegate', edge_kind: 'delegate', ordinal: 1, session_id: 'acceptance-delegate',
    event_store_session_id: 'acceptance-delegate', title: 'Read-only bounded public-source research',
    agent_id: 'acceptance-agent', status: 'running', execution_state: 'running',
    current: true, superseded: false, activity_state: 'active',
  };
  const attemptCount = new URLSearchParams(location.search).get('attempts') === '5' ? 5 : 3;
  const latestStatus = new URLSearchParams(location.search).get('status') ?? 'running';
  const footerFixture = new URLSearchParams(location.search).has('footer');
  let childOpen = $state(true);
  // The mini chat: anchored to a control on the page, optionally showing a side thread.
  const miniThread = new URLSearchParams(location.search).get('thread');
  const miniSecondHost = new URLSearchParams(location.search).has('second');
  // ?work=<id>: the conversation is controlled by that work item, which takes the owner's messages.
  const miniWorkItem = new URLSearchParams(location.search).get('work');
  let miniOpen = $state(true);
  let miniAnchor = $state<HTMLElement | null>(null);
  let miniOpenedAsWindow = $state(0);
  let drawerOpenedSession = $state('');
  let inspectorFixtureOpen = $state(true);
  const inspectorFixturePresentation = new URLSearchParams(location.search).get('presentation') as 'overlay' | 'focus' | 'pinned' | null;
  const drawerLongTitle = 'Inspect every stage of this deliberately long verification workflow without wrapping or hiding its complete description and final acceptance criteria';
  const drawerTodos = Array.from({ length: 8 }, (_, index) => ({
    content: `Todo ${index + 1}: ${drawerLongTitle}`, status: 'in_progress' as const, priority: 'normal' as const,
  }));
  const drawerWork: BackgroundWorkItem[] = [
    { work_id: 'drawer-managed', kind: 'managed_conversation', title: `Managed subsession: ${drawerLongTitle}`, status: 'running', controller_conversation_id: 'drawer-controller', target_conversation_id: 'drawer-managed', session_id: 'drawer-managed-session', agent_id: 'agent-1', todos: [] },
    { work_id: 'drawer-delegate', kind: 'delegated_session', title: `Delegate subsession: ${drawerLongTitle}`, status: 'running', controller_conversation_id: 'drawer-controller', session_id: 'drawer-delegate-session', agent_id: 'agent-1', todos: [] },
    { work_id: 'drawer-command', kind: 'background_command', title: `Command: ${drawerLongTitle}`, status: 'running', controller_conversation_id: 'drawer-controller', agent_id: 'agent-1', todos: [] },
    { work_id: 'drawer-task', kind: 'task', title: `Task: ${drawerLongTitle}`, status: 'running', controller_conversation_id: 'drawer-controller', task_id: 'drawer-task', agent_id: 'agent-1', todos: [] },
    { work_id: 'drawer-unlinked', kind: 'delegated_session', title: `Unavailable subsession: ${drawerLongTitle}`, status: 'running', controller_conversation_id: 'drawer-controller', agent_id: 'agent-1', todos: [] },
  ].map(item => ({ ...item, actions: [] }) as BackgroundWorkItem);
  const attempts = Array.from({ length: attemptCount }, (_, index) => index + 1).map(attempt => ({
    step_run_id: `acceptance-step-${attempt}`, task_id: 'acceptance-task', step_name: 'execute',
    conversation_id: `acceptance-conversation-${attempt}`, session_id: `acceptance-session-${attempt}`,
    agent_id: 'acceptance-agent', status: attempt === attemptCount ? latestStatus : 'failed', attempt: 1,
    attempt_number: attempt, todos: [],
  } as unknown as StepRun));
  const originalScopePath = new URLSearchParams(location.search).get('scope') === 'original';
  const scopes = new Map(Array.from({ length: count }, (_, index) => {
    const scope = conversationTimelineScope(`drag-chat-${index}`);
    return [scope.key, scope] as const;
  }));
  const manager = new WorkspaceManager('desktop', { x: 12, y: 12, width: 1500, height: 940 });
  // A chat window fills the viewport: its title bar is the only header above the chat.
  const hostedChat = surface === 'window' || surface === 'main';
  const chatWindowManager = new WorkspaceManager('desktop', { x: 0, y: 0, width: innerWidth, height: innerHeight });
  if (hostedChat) {
    const opened = chatWindowManager.open(surface === 'main'
      ? { kind: 'agent', entityId: 'engineer', title: 'Unified chat acceptance · synthetic data', canonicalHref: '/agents/engineer' }
      : { kind: 'conversation', entityId: 'acceptance-conversation-3', title: 'Unified chat acceptance · synthetic data',
        canonicalHref: '/chat/acceptance-conversation-3' });
    if ('key' in opened) chatWindowManager.applyPreset(opened.key, 'maximize');
  }
  const retained = new ConversationWorkspace();
  const counters = { publications: 0, retainedPublications: 0, writes: 0, json: 0 };
  onMount(() => {
    retained.setOwner('drag-acceptance@cognis.test', localStorage);
    for (let index = 0; index < count; index += 1) {
      manager.open({
        kind: 'conversation', entityId: `drag-chat-${index}`, title: `Synthetic chat ${index}`,
        canonicalHref: `/chat/drag-chat-${index}`,
      });
    }
    localStorage.setItem('drag-acceptance-legacy', serializeWorkspaceWindows(manager.snapshot()));
    void retained.reduce({ type: 'migrate', key: 'drag-acceptance-legacy', projectId: null });
    // Exercise the real retained-layout and dashboard persistence consumers.
    const stopBind = retained.bind(manager, null, 'drag-acceptance-legacy');
    const stopRetained = retained.subscribe(() => counters.retainedPublications++);
    const stopManager = manager.subscribe(() => {
      counters.publications++;
      localStorage.setItem('drag-acceptance-legacy', serializeWorkspaceWindows(manager.persistentSnapshot()));
    });
    const originalSetItem = Storage.prototype.setItem;
    const originalStringify = JSON.stringify;
    Storage.prototype.setItem = function(key, value) {
      counters.writes++;
      return originalSetItem.call(this, key, value);
    };
    JSON.stringify = function(...args: Parameters<typeof JSON.stringify>) {
      counters.json++;
      return originalStringify(...args);
    } as typeof JSON.stringify;
    Object.assign(window, {
      dragAcceptance: {
        reset: () => { for (const key of Object.keys(counters) as Array<keyof typeof counters>) counters[key] = 0; },
        counts: () => ({ ...counters }),
        snapshot: () => manager.snapshot(),
      },
    });
    return () => {
      Storage.prototype.setItem = originalSetItem;
      JSON.stringify = originalStringify;
      stopManager(); stopRetained(); stopBind();
    };
  });
</script>

{#if surface && !ownerReady}
  <p>Signing in…</p>
{:else if hostedChat}
  {#each $chatWindowManager as windowState (windowState.key)}
    <WorkspaceWindow window={windowState} manager={chatWindowManager}>
      {#if surface === 'main'}
        <!-- An agent's main chat as a dashboard window: resolved from the agent, not opened by id. -->
        <AgentQuickChatModal agent={{ agent_id: 'engineer', name: 'Engineer' } as Agent} onClose={() => {}} embedded />
      {:else}
        <!-- Fills the window body like the dashboard's conversation window does. -->
        <div class="flex h-full min-h-0 flex-col">
          <ChatSurface variant="window" conversationId="acceptance-conversation-3" sessionId="acceptance-session-3" />
        </div>
      {/if}
    </WorkspaceWindow>
  {/each}
{:else if surface}
  <main class="flex h-dvh flex-col bg-canvas text-foreground">
    <header class="flex h-14 shrink-0 items-center justify-between border-b border-separator px-4">
      <h1 class="text-sm font-semibold">Unified chat acceptance · synthetic data</h1>
      {#if surface === 'task'}<button class="rounded border border-control-border px-3 py-2 text-sm" onclick={() => { logsOpen = true; }}>Open step logs</button>{/if}
    </header>
  {#if surface === 'ongoing'}
    <section class="flex min-h-0 flex-1 flex-col" data-testid="ongoing-drawer-fixture">
      <div class="min-h-0 flex-1 overflow-y-auto p-3">Synthetic transcript above the ongoing work footer.</div>
      <footer class="shrink-0 space-y-3 p-3">
        <div data-testid="drawer-under-test">
          <TimelineOngoingWorkDrawer open={true} todos={drawerTodos} work={drawerWork} onViewSession={id => { drawerOpenedSession = id; }} />
        </div>
        <div class="rounded-2xl border border-separator p-3" data-testid="drawer-composer">Message agent</div>
        <output data-testid="drawer-opened-session" class="sr-only">{drawerOpenedSession}</output>
      </footer>
    </section>
  {:else if surface === 'inspector'}
    <div class="grid min-h-0 flex-1 grid-cols-[1fr_auto]">
      {#if inspectorFixtureOpen}
        <ConversationInfoDrawer open={true} presentation={inspectorFixturePresentation ?? 'overlay'} width={360}
          onWidthChange={() => {}} onWidthCommit={() => {}} onFocusChange={() => {}}
          onClose={() => { inspectorFixtureOpen = false; }}>
          {#snippet header()}
            <div class="min-w-0 flex-1">
              <SharedInspectorTabs scope={{ key: 'conversation:drawer-controller', kind: 'conversation', conversation_id: 'drawer-controller' }} sessionId="drawer-session" headerOnly idPrefix="drawer-inspector" />
            </div>
          {/snippet}
          <p>Synthetic inspector contents.</p>
        </ConversationInfoDrawer>
      {/if}
    </div>
  {:else if surface === 'child' && childOpen}
      <SurfaceSession
        session={footerFixture
          ? { sessionId: 'acceptance-delegate', conversationId: 'acceptance-managed-child', title: 'Subsession with ongoing verification',
            node: { ...childNode, kind: 'managed', conversation_id: 'acceptance-managed-child', execution_state: 'running' } }
          : { sessionId: 'acceptance-delegate', conversationId: 'acceptance-conversation-3', title: childNode.title, node: childNode }}
        scope={footerFixture ? conversationTimelineScope('acceptance-managed-child') : sessionTimelineScope('acceptance-delegate', 'acceptance-conversation-3')}
        parentConversationId="acceptance-conversation-3"
        agent={{ agent_id: 'acceptance-agent', name: 'Research delegate' } as Agent}
        managedControls={footerFixture}
        search
        onBack={() => { location.search = '?surface=task&attempts=5&status=failed'; }}
        onNavigateParent={() => { childOpen = false; return true; }}
        onOpenConversation={() => {}}
        onViewSession={() => {}}
      >
        {#snippet actions()}
          <SessionDetailsButton compact open={childInspectorOpen} ariaControls="child-inspector" testId="child-header-info" onclick={() => { childInspectorOpen = !childInspectorOpen; }} />
        {/snippet}
      </SurfaceSession>
    {:else if surface === 'mini'}
      <section class="min-h-0 flex-1 p-4 text-sm">
        <p>Synthetic document text with a <button bind:this={miniAnchor} class="underline" onclick={() => { miniOpen = true; }}>quoted selection</button> in it.</p>
        <output data-testid="mini-opened-as-window">{miniOpenedAsWindow}</output>
        {#if miniSecondHost}
          <div class="mt-4 h-[360px]" data-testid="mini-second-host">
            <SurfaceConversation conversationId="acceptance-conversation-3" embedded />
          </div>
        {/if}
      </section>
      {#if miniOpen && miniAnchor}
        {@const anchorEl = miniAnchor}
        <ChatPanel conversationId="acceptance-conversation-3" title={miniThread ? 'Explain' : 'Synthetic maintenance chat'}
          context={miniThread ? 'quoted selection' : ''} sideThreadId={miniThread} workItemId={miniWorkItem}
          anchor={{ rects: () => [anchorEl.getBoundingClientRect()], focus: () => anchorEl }}
          onOpenAsWindow={() => { miniOpenedAsWindow += 1; miniOpen = false; }}
          onClose={() => { miniOpen = false; }} />
      {/if}
    {:else if surface !== 'task'}
      {#if surface === 'panel'}
        <!-- An app page with the conversation in its side panel (a full sheet on a phone). -->
        <div class="flex min-h-0 flex-1" data-testid="panel-host">
          <section class="min-w-0 flex-1 p-4 text-sm text-muted">Synthetic app content beside the conversation.</section>
          <ChatPanel conversationId="acceptance-conversation-3" title="Synthetic maintenance chat" onClose={() => {}} />
        </div>
      {/if}
    {:else if logsOpen}
      {@const latest = attempts[attempts.length - 1]}
      <SessionLogsDrawer conversationId={latest.conversation_id!} sessionId={latest.session_id!}
        taskId="acceptance-task" stepRunId={latest.step_run_id} stepName="execute"
        stepRun={latest} {attempts} onclose={() => { logsOpen = false; }} />
    {/if}
  </main>
{:else}
{#each $manager as windowState (windowState.key)}
  {@const scope = scopes.get(windowState.key)!}
  <WorkspaceWindow window={windowState} {manager}>
    {#if originalScopePath}
      <!-- Preserve the original failing prop path for the sync owner's regression. -->
      <SurfaceConversation conversationId={windowState.entityId} embedded />
    {:else}
      <SurfaceConversation conversationId={scope.conversation_id!} timelineScope={scope} embedded />
    {/if}
  </WorkspaceWindow>
{/each}
{/if}
