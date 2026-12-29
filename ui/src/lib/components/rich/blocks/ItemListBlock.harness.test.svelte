<script lang="ts">
  import ItemListBlock from './ItemListBlock.svelte';
  import { createActionsContext, type ActionDefinition } from '../actions';
  import type { RichBlock } from '$lib/rich-deliverable';

  let { block, rows, runs }: { block: RichBlock; rows: Record<string, unknown>[]; runs: Array<{ action: string; inputs: Record<string, unknown> }> } = $props();
  const definitions = {
    set_status: { label: 'Move', inputs: { id: { type: 'text' }, status: { type: 'text', default: '' } }, workflow: 'w' },
  } as unknown as Record<string, ActionDefinition>;
  const context = createActionsContext();
  context.state.update((value) => ({ ...value, definitions, canAct: true }));
  context.runtime = {
    begin: () => 'pending',
    discard: () => {},
    run: async (action: string, inputs: Record<string, unknown>) => { runs.push({ action, inputs }); return { run_id: 'r1' }; },
    documentId: () => 'dlv_x',
  } as unknown as NonNullable<typeof context.runtime>;
</script>

<ItemListBlock {block} {rows} columns={[]} label="Board" />
