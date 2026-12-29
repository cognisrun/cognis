<script lang="ts">
  // Stands in for the mini chat composer in tests: records what the card configured it with.
  let { conversationId, workItemId }: { conversationId: string; workItemId?: string | null } = $props();
</script>

<div data-testid="composer-stub" data-conversation={conversationId} data-work-item={workItemId}></div>
