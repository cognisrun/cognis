<script lang="ts">
  import { untrack } from 'svelte';

  import { api } from '$lib/api/client';
  import type { ConversationController } from '$lib/chat-v2/conversation-controller.svelte';
  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import ConversationDetails from '$lib/components/ConversationDetails.svelte';
  import DeferredView from '$lib/components/DeferredView.svelte';
  import ConversationProjectControl from '$lib/components/projects/ConversationProjectControl.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import {
    contextUsageProfileLabel,
    conversationChannelLabel,
    conversationTaskId,
    moveConversationToProject,
    setConversationStepProfile,
    setConversationVisibility,
  } from '$lib/conversation-settings';
  import { runtimeModelPresentation } from '$lib/sessionDiagnostics';
  import { addToast } from '$lib/stores/toasts';
  import type { ContextUsage, Conversation, Project, ResourceVisibility } from '$lib/types/api';

  /**
   * The Conversation section above the inspector tabs of a chat window: the same facts and project, visibility and
   * tool profile controls as the conversation page shows.
   */
  let { controller, contextUsage = null } = $props<{
    controller: ConversationController;
    /** The measured usage of the conversation's active session, when the window has it. */
    contextUsage?: ContextUsage | null;
  }>();

  let conversation = $state<Conversation | null>(null);
  let projects = $state<Project[]>([]);
  let projectBusy = $state(false);
  let stepProfileBusy = $state(false);
  let sessionIdCopied = $state(false);
  let showAgentProfile = $state(false);

  const summary = $derived(controller.summary);
  const agent = $derived(controller.agent);
  const runtime = $derived(runtimeModelPresentation(contextUsage, controller.runtime));
  const profileLabel = $derived(summary?.agent_profile_id ?? contextUsageProfileLabel(contextUsage));

  $effect(() => controller.watchRuntime());

  let detailRequest = 0;
  function readConversation(): void {
    const owner = controller;
    const request = ++detailRequest;
    void api.conversations.detail(owner.conversationId, { includeState: false }).then((detail) => {
      if (request === detailRequest && owner === controller && owner.current) conversation = detail;
    }, () => undefined);
  }

  $effect(() => {
    void controller.conversationId;
    untrack(() => {
      conversation = null;
      readConversation();
    });
  });

  // Another view (or the agent) can move the chat to another project; the live summary says so first.
  $effect(() => {
    const projectId = summary?.project_id;
    if (projectId === undefined) return;
    untrack(() => {
      if (conversation && (conversation.project_id ?? null) !== (projectId ?? null)) readConversation();
    });
  });

  $effect(() => {
    let active = true;
    void api.projects.list().then((list) => { if (active) projects = list; }, () => undefined);
    return () => { active = false; };
  });

  function apply(updated: Conversation | null): void {
    if (updated && updated.conversation_id === conversation?.conversation_id) conversation = { ...conversation, ...updated };
  }

  async function changeProject(projectId: string | null): Promise<void> {
    const current = conversation;
    if (!current) return;
    projectBusy = true;
    try {
      apply(await moveConversationToProject(current, projects, projectId,
        () => conversation?.conversation_id === current.conversation_id));
    } finally {
      projectBusy = false;
    }
  }

  async function changeVisibility(visibility: ResourceVisibility): Promise<void> {
    const current = conversation;
    if (!current) return;
    projectBusy = true;
    try {
      apply(await setConversationVisibility(current, visibility));
    } finally {
      projectBusy = false;
    }
  }

  async function changeStepProfile(stepProfileId: string | null): Promise<void> {
    const current = conversation;
    if (!current) return;
    stepProfileBusy = true;
    try {
      apply(await setConversationStepProfile(current.conversation_id, stepProfileId));
    } finally {
      stepProfileBusy = false;
    }
  }

  async function copySessionId(): Promise<void> {
    const sessionId = summary?.active_session_id;
    if (!sessionId) return;
    try {
      await navigator.clipboard.writeText(sessionId);
      sessionIdCopied = true;
      setTimeout(() => { sessionIdCopied = false; }, 2000);
    } catch {
      addToast('Failed to copy session ID', 'error');
    }
  }
</script>

{#if conversation}
  {@const shown = conversation}
  <section class="mb-4 min-w-0 border-b border-separator pb-4" aria-label="Conversation details" data-testid="conversation-sidebar-metadata">
    <h3 class="mb-2 text-xs font-semibold uppercase tracking-widest text-quiet">Conversation</h3>
    <ConversationDetails
      sessionId={summary?.active_session_id ?? shown.active_session_id} {sessionIdCopied}
      {profileLabel} {runtime} channelLabel={conversationChannelLabel(shown)}
      taskId={conversationTaskId(shown)} oncopySessionId={() => void copySessionId()}
    >
      {#snippet identity()}
        {#if agent}
          <div class="relative min-w-0 max-w-full">
            <Button variant="ghost" size="inline" class="max-w-full gap-1.5 rounded-lg px-1 py-0.5 text-muted hover:bg-surface-hover"
              onclick={() => { showAgentProfile = !showAgentProfile; }}>
              <AgentAvatar name={agent.display_name ?? agent.name} avatarUrl={agent.avatar_url ?? null} class="h-5 w-5" />
              <span class="truncate">{agent.display_name ?? agent.name}</span>
            </Button>
            {#if showAgentProfile}
              <DeferredView load={() => import('$lib/components/AgentProfilePopover.svelte')}
                label="Loading agent profile…" onCancel={() => { showAgentProfile = false; }}>
                {#snippet children(loaded)}
                  <loaded.default {agent} onClose={() => { showAgentProfile = false; }} />
                {/snippet}
              </DeferredView>
            {/if}
          </div>
        {/if}
      {/snippet}
      {#snippet project()}
        {#if shown.remote_agent}
          {#await import('$lib/components/shared-projects/ProjectChatVisibility.svelte') then { default: ProjectChatVisibility }}
            <ProjectChatVisibility conversation={shown} busy={projectBusy} onchange={(visibility) => void changeVisibility(visibility)} />
          {/await}
        {:else}
          <ConversationProjectControl
            conversation={shown} {projects} busy={projectBusy}
            onchangeProject={(projectId) => void changeProject(projectId)}
            onchangeVisibility={(visibility) => void changeVisibility(visibility)}
          />
        {/if}
      {/snippet}
      {#snippet tools()}
        {#if shown.remote_agent}On {shown.remote_agent.instance}{:else}
          {#await import('$lib/components/ConversationStepProfileControl.svelte') then { default: ConversationStepProfileControl }}
            <ConversationStepProfileControl conversation={shown} busy={stepProfileBusy}
              onchange={(stepProfileId) => void changeStepProfile(stepProfileId)} />
          {/await}
        {/if}
      {/snippet}
    </ConversationDetails>
  </section>
{/if}
