<script lang="ts">
  import type { StoreListing } from '$lib/types/api';

  /**
   * Who offers an app on another instance. The name is their own words, so it stays plain text of one line, and the
   * handle with the instance, which they cannot choose freely, always follows it.
   */
  let { listing }: { listing: Pick<StoreListing, 'publisher' | 'remote'> } = $props();
</script>

<span class="min-w-0 [overflow-wrap:anywhere]" data-testid="remote-publisher"><bdi>{listing.publisher.name}</bdi> <span class="text-muted">{listing.remote?.publisher_handle}</span></span>
