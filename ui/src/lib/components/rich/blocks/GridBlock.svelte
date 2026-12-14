<script lang="ts">
  import { blockChildren, type RichBlock, type RichMediaUrlFor } from '$lib/rich-deliverable';
  import RichBlockList from '../RichBlockList.svelte';
  import RichEmptyState from '../RichEmptyState.svelte';

  export let block: RichBlock;
  export let sources: Record<string, unknown>[] = [];
  export let type = 'grid';
  export let mediaUrlFor: RichMediaUrlFor = () => '';

  const GRID_LAYOUTS = new Set(['auto', 'equal', 'split-2-1', 'split-1-2']);

  $: children = blockChildren(block);
  // A row of metrics that all have nothing to show reads as one empty state, not N notices.
  // A layout container with no content stays blank unless the author wrote `empty`.
  $: allEmpty = children.length > 0
    ? children.every(child => child.type === 'metric' && child.__data_status === 'empty')
    : block.empty !== undefined;
  // Legacy object-shaped `layout: { columns }` authoring, kept alongside
  // the newer `layout` string enum (`auto`/`equal`/`split-2-1`/
  // `split-1-2`) below for the `grid` block type.
  $: legacyLayout = block.layout && typeof block.layout === 'object' && !Array.isArray(block.layout)
    ? block.layout as Record<string, unknown> : {};
  $: gridLayout = type === 'grid' && typeof block.layout === 'string' && GRID_LAYOUTS.has(block.layout)
    ? block.layout
    : 'auto';
  // Only pin an explicit column count when the author actually specified
  // one. Falling back to 0/undefined here is load-bearing: the CSS rule is
  // `grid-template-columns: repeat(var(--rich-columns, auto-fit), ...)`, so
  // an unset variable lets the grid auto-fit responsively. Previously this
  // computed to 1 whenever no columns were authored (the common case),
  // forcing every grid/columns block -- metric rows, card grids, etc. -- to
  // render as a single full-width vertical stack regardless of viewport.
  $: requestedColumns = Number(block.columns ?? legacyLayout.columns);
  $: columns = Number.isFinite(requestedColumns) && requestedColumns > 0
    ? Math.max(1, Math.min(4, Math.round(requestedColumns)))
    : gridLayout === 'equal'
      ? Math.max(1, Math.min(4, children.length || 1))
      : 0;
</script>

{#if allEmpty}
  <RichEmptyState empty={block.empty} />
{:else}
<div
  class:rich-columns={type === 'columns'}
  class:rich-grid={type !== 'columns'}
  style:--rich-columns={columns || undefined}
  data-rich-block-type={type}
  data-rich-grid-layout={type === 'grid' ? gridLayout : undefined}
  data-rich-metrics={children.length > 0 && children.every(child => child.type === 'metric') ? 'true' : undefined}
>
  <RichBlockList blocks={children} {sources} {mediaUrlFor} />
</div>
{/if}
