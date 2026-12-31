<script lang="ts">
  import FolderKanban from 'lucide-svelte/icons/folder-kanban';
  import Lock from 'lucide-svelte/icons/lock';
  import Users from 'lucide-svelte/icons/users';

  import InstanceLabel from '$lib/components/shared-projects/InstanceLabel.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import type { Conversation, ResourceVisibility } from '$lib/types/api';

  /**
   * Who sees a chat with an agent of another instance: only the person, or everybody in the project that has
   * the agent. The same choice as for a chat in a project here (`ConversationProjectControl`). The agent works
   * on its owner's account, so its owner can always read the chat, and the control says so.
   */
  let { conversation, busy = false, onchange }: {
    conversation: Conversation;
    busy?: boolean;
    onchange: (visibility: ResourceVisibility) => void;
  } = $props();

  const agent = $derived(conversation.remote_agent);
</script>

{#if agent?.project_id}
  <div class="flex min-w-0 flex-wrap items-center gap-1.5">
    <a class="min-w-0 rounded-full hover:underline" href={`/projects/${encodeURIComponent(agent.project_id)}`} data-sveltekit-preload-data="off">
      <Badge class="max-w-full gap-1.5">
        <FolderKanban size={12} class="shrink-0" aria-hidden="true" />
        <bdi class="min-w-0 [overflow-wrap:anywhere]">{agent.project_name}</bdi>
        <InstanceLabel instance={agent.instance} />
      </Badge>
    </a>
    {#if conversation.visibility === 'private'}
      <Button size="sm" variant="secondary" disabled={busy} onclick={() => onchange('project')}
        title={`Only you and ${agent.owner_name}, whose agent it is, can see this chat. Click to share it with the project.`} data-testid="conversation-visibility-private">
        <Lock size={12} aria-hidden="true" /> Private
      </Button>
    {:else}
      <Button size="sm" variant="secondary" disabled={busy} onclick={() => onchange('private')}
        title="Everybody in the project can read this chat. Click to make it private." data-testid="conversation-visibility-project">
        <Users size={12} aria-hidden="true" /> Shared with project
      </Button>
    {/if}
  </div>
{:else}Only you{/if}
