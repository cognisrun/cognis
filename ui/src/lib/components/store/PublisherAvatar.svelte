<script lang="ts">
  import type { StorePublisher } from '$lib/types/api';

  /** A store publisher's GitHub avatar, or their initial when there is none or it does not load. */
  let { publisher, class: className = 'h-5 w-5 text-xs' }: { publisher: StorePublisher; class?: string } = $props();
  let failed = $state(false);
</script>

<span class={`inline-flex shrink-0 select-none items-center justify-center overflow-hidden rounded-full bg-inset font-semibold text-secondary ${className}`} aria-hidden="true" data-testid="publisher-avatar">
  {#if publisher.avatar_url && !failed}
    <img src={publisher.avatar_url} alt="" class="h-full w-full object-cover" loading="lazy" decoding="async" onerror={() => { failed = true; }} />
  {:else}
    {publisher.name.slice(0, 1).toUpperCase()}
  {/if}
</span>
