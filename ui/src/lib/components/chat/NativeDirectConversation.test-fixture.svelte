<script lang="ts">
  let { conversationId }: { conversationId: string } = $props();
  export function getInspectorState(): { open: boolean; controlsId: string } {
    return { open: false, controlsId: 'fixture-inspector' };
  }
  export async function toggleInspector(): Promise<void> {}
</script>
<output data-testid="compact-conversation">{conversationId}</output>
