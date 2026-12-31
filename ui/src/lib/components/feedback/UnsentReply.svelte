<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  /** The text of a reply that can no longer be sent. It stays until its author discards it. */
  let { reason = '', body, onDiscard }: { reason?: string; body: string; onDiscard: () => void } = $props();
</script>

<div class="mt-1">
  <p class="text-xs text-muted">{reason} Your reply was not sent:</p>
  <p class="whitespace-pre-wrap break-words text-sm">{body}</p>
  <Button variant="ghost" size="sm" class="-ml-3 text-muted" onclick={onDiscard}>Discard draft</Button>
</div>
