<script lang="ts">
  import { api } from '$lib/api/client';
  import { openQuickChat } from '$lib/chat/quick-chat';
  import { setupChat } from '$lib/chat/quick-chat-entries';
  import Button from '$lib/components/ui/Button.svelte';
  import { agentSeedMessage } from '$lib/packages';
  import { addToast } from '$lib/stores/toasts';

  /** Opens a conversation with an agent that finishes the configuration and prepares a plan. */
  let { packageId, configurationId = null, projectId: setupProject = null, brief, values }: {
    packageId: string; configurationId?: string | null;
    /** The project of the setup: the chat starts in it, cannot leave it, and offers only the agents that work in it. */
    projectId?: string | null; brief: string | null; values: unknown;
  } = $props();

  let opening = $state(false);

  async function show(): Promise<void> {
    if (opening) return;
    opening = true;
    try {
      const text = agentSeedMessage({ packageId, configurationId, projectId: setupProject, brief, values });
      if (!setupProject) {
        openQuickChat(setupChat(text, null));
        return;
      }
      const project = await api.projects.detail(setupProject).catch(() => null);
      if (!project) {
        addToast('This project is no longer available to you.', 'error');
        return;
      }
      openQuickChat(setupChat(text, project));
    } finally {
      opening = false;
    }
  }
</script>

<Button variant="secondary" disabled={opening} onclick={() => void show()}>Continue with agent</Button>
