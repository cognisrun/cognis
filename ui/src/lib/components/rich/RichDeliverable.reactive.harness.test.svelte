<script lang="ts">
  import RichDeliverable from './RichDeliverable.svelte';

  // The app pages hold the document in runes state, so every object below the viewer is a reactive proxy.
  let { payload, instanceId }: { payload: Record<string, unknown>; instanceId: string } = $props();
  const reactive = $state(payload);
</script>

<RichDeliverable payload={reactive} {instanceId} surface="standalone" standaloneUrl={`/api/v1/deliverables/${instanceId}/view`} />
