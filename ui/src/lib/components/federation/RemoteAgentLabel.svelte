<script lang="ts">
  import Globe from 'lucide-svelte/icons/globe';

  import type { RemoteAgentIdentity } from '$lib/types/api';

  /**
   * The one mark of an agent of another instance, or of an external one, in chats. Its name and its owner's
   * are their own words; the instance is not, so it is always shown.
   */
  let { remote, named = true }: { remote: RemoteAgentIdentity; named?: boolean } = $props();
</script>

<span class="flex min-w-0 items-center gap-1 text-xs font-medium text-secondary" data-testid="remote-agent-identity"
  title={remote.is_external ? `${remote.name}, an external agent on ${remote.instance}` : `${remote.name}, shared by ${remote.owner_name} (${remote.owner_handle})`}>
  <Globe size={12} class="shrink-0" aria-hidden="true" />
  <span class="min-w-0 truncate"><span class="sr-only">{remote.is_external ? 'External agent: ' : 'Agent on another instance: '}</span>{#if named}<bdi>{remote.name}</bdi>{' · '}{/if}{remote.is_external ? remote.instance : remote.owner_handle}</span>
</span>
