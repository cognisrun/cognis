<script lang="ts">
  import { goto } from '$app/navigation';
  import { api } from '$lib/api/client';
  import { preferredNewChatAgentId } from '$lib/chat/new-chat-agent';
  import { newStartAttempt, startSeededConversation } from '$lib/chat/start-conversation';
  import NewChatModal from '$lib/components/NewChatModal.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import { agentSeedMessage } from '$lib/packages';
  import { untrack } from 'svelte';
  import type { Agent, Project } from '$lib/types/api';

  /** Opens a conversation with an agent that finishes the configuration and prepares a plan. */
  let { packageId, configurationId = null, projectId: setupProject = null, brief, values }: {
    packageId: string; configurationId?: string | null;
    /** The project of the setup: the chat starts in it, cannot leave it, and offers only the agents that work in it. */
    projectId?: string | null; brief: string | null; values: unknown;
  } = $props();

  let open = $state(false);
  let agents = $state<Agent[]>([]);
  let projects = $state<Project[]>([]);
  let locked = $state<Pick<Project, 'project_id' | 'name'> | null>(null);
  let agentId = $state('');
  let profileId = $state('');
  let profileMode = $state<'auto' | 'default' | null>(null);
  let projectId = $state(untrack(() => setupProject ?? ''));
  let message = $state('');
  let busy = $state(false);
  let error = $state('');
  // Kept across retries: a retry must not create a second chat or message.
  let attempt = newStartAttempt();
  // Each opening, and each cancel, supersedes the lookups before it: a late answer never fills another opening.
  let opening = 0;

  async function show(): Promise<void> {
    const mine = ++opening;
    projectId = setupProject ?? '';
    message = agentSeedMessage({ packageId, configurationId, projectId: setupProject, brief, values });
    error = '';
    agents = []; locked = null;
    open = true;
    try {
      if (setupProject) {
        // In a project, the chat can use only the person's agents that work in it: no other agent is offered.
        const [loaded, project] = await Promise.all([api.agents.listAll(), api.projects.detail(setupProject).catch(() => null)]);
        if (mine !== opening) return;
        if (!project) { error = 'This project is no longer available to you.'; return; }
        const allowed = new Set((project.agents ?? []).filter((agent) => agent.is_owned_by_caller).map((agent) => agent.agent_id));
        agents = loaded.filter((agent) => allowed.has(agent.agent_id));
        locked = { project_id: project.project_id, name: project.name };
        agentId = agents.some((agent) => agent.agent_id === agentId) ? agentId : preferredNewChatAgentId(agents, []);
        return;
      }
      const [loaded, loadedProjects] = await Promise.all([api.agents.listAll(), api.projects.list().catch(() => [] as Project[])]);
      if (mine !== opening) return;
      agents = loaded; projects = loadedProjects;
      agentId ||= preferredNewChatAgentId(loaded, []);
    } catch (caught) {
      if (mine === opening) error = caught instanceof Error ? caught.message : 'Agents could not be loaded.';
    }
  }

  function cancel(): void {
    if (busy) return;
    opening += 1;
    open = false;
  }

  async function start(): Promise<void> {
    // In a project, the chat starts only in the project the setup is for.
    if (busy || (setupProject && locked?.project_id !== setupProject)) return;
    busy = true; error = '';
    try {
      const conversationId = await startSeededConversation(
        { agentId, agentProfileId: profileId, agentProfileMode: profileMode, projectId },
        { message, attachments: [] }, attempt,
      );
      await goto(`/chat/${conversationId}`);
    } catch (caught) {
      error = caught instanceof Error ? caught.message : 'Could not start the conversation.';
      busy = false;
    }
  }
</script>

<Button variant="secondary" onclick={() => void show()}>Continue with agent</Button>
{#if open}
  <NewChatModal
    {agents} {projects} lockedProject={locked}
    bind:selectedAgentId={agentId}
    bind:selectedAgentProfileId={profileId}
    bind:selectedAgentProfileMode={profileMode}
    bind:selectedProjectId={projectId}
    bind:message
    withMessage
    title="Continue with an agent"
    description="Your agent gets what you have filled in so far, finishes the setup and prepares it for you to review."
    confirmLabel="Start and send"
    {busy} {error}
    oncancel={cancel}
    onconfirm={() => void start()}
  />
{/if}
