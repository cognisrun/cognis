<script lang="ts">
  import RemoteAgentLabel from '$lib/components/federation/RemoteAgentLabel.svelte';
  import { managedChannelIdentity } from '$lib/managed-channel';
  import type { Conversation } from '$lib/types/api';

  let { conversation }: { conversation: Pick<Conversation, 'context' | 'managed_agent' | 'remote_agent'> } = $props();
  const remote = $derived(conversation.remote_agent);
  const identity = $derived(managedChannelIdentity(conversation));
</script>

{#if remote}
  <RemoteAgentLabel {remote} />
{:else if identity}
  <span class="block truncate text-xs font-medium text-accent" title={`${identity.description} · ${identity.participant}`} data-testid="managed-channel-identity">
    {identity.description} · {identity.participant}
  </span>
{/if}
