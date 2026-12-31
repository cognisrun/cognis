<script lang="ts">
  import Globe from 'lucide-svelte/icons/globe';

  import AgentAvatar from '$lib/components/AgentAvatar.svelte';
  import { apiUrl } from '$lib/config';
  import type { RemotePerson } from '$lib/types/api';

  /**
   * A person on another instance. Their name is their own words, so it is plain text and the
   * instance is always shown with it, on a line that the name cannot write into.
   */
  let { person, id }: { person: RemotePerson; id?: string } = $props();

  // Initials of letters and digits only: half of an emoji is not one.
  const initials = $derived(person.display_name.replace(/[^\p{L}\p{N}\s]/gu, '').trim() || person.handle.slice(1));
</script>

<span {id} class="flex min-w-0 items-start gap-2.5">
  <span aria-hidden="true" class="shrink-0 pt-0.5">
    <AgentAvatar name={initials} avatarUrl={person.avatar_url && apiUrl(person.avatar_url)} draggable={false} class="h-8 w-8 rounded-full text-xs" />
  </span>
  <span class="min-w-0 flex-1">
    <span class="line-clamp-2 break-words text-sm font-medium text-foreground [overflow-wrap:anywhere]"><bdi>{person.display_name}</bdi></span>
    <span class="flex min-w-0 flex-wrap items-center gap-x-1.5 text-xs text-muted">
      <span class="inline-flex min-w-0 items-start gap-1 font-medium text-secondary">
        <Globe size={12} class="mt-0.5 shrink-0" aria-hidden="true" />
        <span class="sr-only">on the instance </span>
        <span class="min-w-0 [overflow-wrap:anywhere]">{person.instance}</span>
      </span>
      {#if person.short_handle}<span class="min-w-0 [overflow-wrap:anywhere]">{person.short_handle}</span>{/if}
      <span class="min-w-0 [overflow-wrap:anywhere]">{person.handle}</span>
    </span>
  </span>
</span>
