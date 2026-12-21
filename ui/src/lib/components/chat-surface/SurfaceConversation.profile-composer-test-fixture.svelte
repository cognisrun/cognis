<script lang="ts">
  import type { Snippet } from 'svelte';
  let { settings, value = $bindable(''), attachments = $bindable([]) } = $props<{
    settings?: Snippet;
    value?: string;
    attachments?: unknown[];
  }>();
</script>

<div data-testid="profile-composer-fixture">{@render settings?.()}</div>
