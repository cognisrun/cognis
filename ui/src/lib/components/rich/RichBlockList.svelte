<script lang="ts">
  import { blockTitle, RICH_FILTER_BLOCK_TYPES, type RichBlock, type RichMediaUrlFor } from '$lib/rich-deliverable';
  import { resolveNumberFormat } from '$lib/rich-value-tone';
  import { addDays, browserTimeRangeLocale, formatDateRange } from '$lib/time-range';
  import { blockSpan, isBareAction } from './block-helpers';
  import RichBlockView from './RichBlockView.svelte';
  import ProgressiveBlock from './ProgressiveBlock.svelte';
  import RichAnnotations from '../feedback/annotations/RichAnnotations.svelte';
  import FilterGroup from './FilterGroup.svelte';
  import ItemFilterBar from './ItemFilterBar.svelte';
  import { datePresetLabel } from './date-presets';
  import { getLiveContext } from './live-data';
  import { getRichViewerContext } from './viewer-context';
  import { pageFilterScope } from '$lib/items/page-filter';

  export let blocks: RichBlock[] = [];
  export let sources: Record<string, unknown>[] = [];
  export let mediaUrlFor: RichMediaUrlFor = () => '';
  const viewer = getRichViewerContext();
  // The page's lists and its filter bar meet here, wherever on the page they are.
  pageFilterScope(viewer?.filterScopes, viewer?.currentPage() ?? '');
  const liveState = getLiveContext()?.state;

  function snapshotValue(block: RichBlock, value: unknown, locale: string): string {
    if (block.type === 'date_range') {
      if (typeof value === 'string' && value.trim()) return datePresetLabel(value, locale.toLowerCase().startsWith('cs') ? 'cs' : 'en');
      if (!Array.isArray(value) || !value[0] || !value[1]) return '';
      return formatDateRange(String(value[0]).slice(0, 10), addDays(String(value[1]).slice(0, 10), -1), locale);
    }
    if (typeof value === 'boolean') return value ? 'On' : 'Off';
    return Array.isArray(value) ? value.map(String).join(', ') : String(value ?? '').trim();
  }
  // A choice that reads as the page's title keeps its bar open on a phone, with a Copy button in it.
  const isTitle = (block: RichBlock) => block.type === 'select' && block.variant === 'title';
  $: titled = blocks.some(isTitle);
  const copiesOnly = (block: RichBlock) => block.type === 'actions' && 'copy_text' in block && !block.items && !blockTitle(block);
  type Entry = { block: RichBlock; index: number };
  type Group = { filters: boolean; options: boolean; items: Entry[]; bar?: Entry; launch?: Entry };
  // The page's own buttons right before the item filter end its bar (Add work); a phone shows their icons only.
  const launches = (block: RichBlock) => block.type === 'actions' && Array.isArray(block.items) && block.items.every((entry) => !!(entry as { icon?: unknown })?.icon) && !('copy_text' in block) && !blockTitle(block);
  // Consecutive filter blocks form one filter bar, together with the item filter that follows them;
  // consecutive bare action buttons one set of options.
  $: groups = blocks.reduce<Group[]>((groups, block, index) => {
    const filters = RICH_FILTER_BLOCK_TYPES.has(String(block.type)) || (titled && copiesOnly(block));
    const options = isBareAction(block);
    const previous = groups.at(-1);
    const beside = groups.at(-2);
    if (block.type === 'item_filter' && !viewer?.exportMode && previous && !previous.bar && previous.items.length === 1 && launches(previous.items[0].block)) {
      const launch = groups.pop()!.items[0];
      if (beside?.filters && !beside.bar && !beside.items.some((item) => isTitle(item.block))) { beside.bar = { block, index }; beside.launch = launch; }
      else groups.push({ filters: true, options: false, items: [], bar: { block, index }, launch });
    } else if (block.type === 'item_filter' && previous?.filters && !previous.bar && !previous.items.some((item) => isTitle(item.block)) && !viewer?.exportMode) previous.bar = { block, index };
    else if (previous && !previous.bar && ((filters && previous.filters) || (options && previous.options))) previous.items.push({ block, index });
    else groups.push({ filters, options, items: [{ block, index }] });
    return groups;
  }, []);

  function spanStyle(block: RichBlock): string | undefined {
    const span = blockSpan(block);
    return span ? `span ${span}` : undefined;
  }
</script>

<div class="rich-block-list">
  {#each groups as group}
    {#if group.filters && viewer?.exportMode}
      {@const locale = (resolveNumberFormat(viewer.numberFormat()).locale ?? viewer.language() ?? browserTimeRangeLocale()).replaceAll('_', '-')}
      {@const summary = group.items.flatMap(({ block }) => {
        const name = String(block.param ?? '');
        const value = snapshotValue(block, Object.hasOwn(block, 'value') ? block.value : $liveState?.params[name], locale);
        return value ? [`${blockTitle(block) || name}: ${value}`] : [];
      })}
      {#if summary.length}<p class="snapshot-filters">Snapshot · {summary.join(' · ')}</p>{/if}
    {:else if group.filters && group.bar}
      {@const bar = group.bar}
      {@const launch = group.launch}
      {#snippet launcher()}{#if launch}{@render annotated(launch.block, launch.index)}{/if}{/snippet}
      <ItemFilterBar params={group.items.map(({ block }) => ({ name: String(block.param ?? ''), label: blockTitle(block) || String(block.param ?? '') }))} launcher={launch ? launcher : undefined}>
        {#snippet filters()}
          <FilterGroup inline saveDefaults={group.items.some(({ block }) => block.__filter_defaults === true)}>
            {#each group.items as { block, index }}{@render annotated(block, index)}{/each}
          </FilterGroup>
        {/snippet}
        {@render annotated(bar.block, bar.index)}
      </ItemFilterBar>
    {:else if group.filters}
      <FilterGroup titled={group.items.some(({ block }) => isTitle(block))} saveDefaults={group.items.some(({ block }) => block.__filter_defaults === true)}>
        {#each group.items as { block, index }}{@render annotated(block, index)}{/each}
      </FilterGroup>
    {:else if group.options}
      <div class="rich-action-set">
        {#each group.items as { block, index }}{@render annotated(block, index)}{/each}
      </div>
    {:else}
      {#each group.items as { block, index }}{@render annotated(block, index)}{/each}
    {/if}
  {/each}
</div>

{#snippet annotated(block: RichBlock, index: number)}
    <RichAnnotations {block} {index} semantic={typeof block.id === 'string' && blocks.filter(b => b.id === block.id).length === 1}
      anchorId={block.type === 'markdown' ? undefined : typeof block.__publication_anchor === 'string' ? block.__publication_anchor : undefined}
      gridColumn={spanStyle(block)}>
      {#if typeof block.__legacy_anchor === 'string'}
        <span class="rich-legacy-anchor" id={block.__legacy_anchor} aria-hidden="true"></span>
      {/if}
      <ProgressiveBlock {block}><RichBlockView {block} {sources} {mediaUrlFor} /></ProgressiveBlock>
    </RichAnnotations>
{/snippet}

<style>
  .snapshot-filters { grid-column: 1 / -1; margin: 0; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm); overflow-wrap: anywhere; }

  /* An anchor target at the top of its own block's wrapper. As a sibling in the list it would be a
     flex/grid item of its own and add a second gap between every pair of blocks. */
  .rich-legacy-anchor {
    position: absolute;
    top: 0;
    left: 0;
    display: block;
    width: 0;
    height: 0;
    scroll-margin-top: 1rem;
  }

  /* Subtle, staggered entrance for each top-level block as the list first
     paints (initial render or a fresh client-side insert, e.g. a new
     deliverable streaming into a chat message). Nested block lists (grid
     cells, disclosure panels) restart their own stagger from 0, which reads
     naturally since each nested reveal is scoped to its own container. */
  @media (prefers-reduced-motion: no-preference) {
    .rich-block-list > :global(.rich-block-anchor) {
      animation: rich-block-reveal 420ms cubic-bezier(0.16, 1, 0.3, 1) both;
    }

    /* Stagger only the first handful of blocks; long documents shouldn't
       feel slow to finish revealing, so anything past the 6th block settles
       at the same capped delay. */
    .rich-block-list > :global(.rich-block-anchor:nth-child(1)) { animation-delay: 0ms; }
    .rich-block-list > :global(.rich-block-anchor:nth-child(2)) { animation-delay: 45ms; }
    .rich-block-list > :global(.rich-block-anchor:nth-child(3)) { animation-delay: 90ms; }
    .rich-block-list > :global(.rich-block-anchor:nth-child(4)) { animation-delay: 130ms; }
    .rich-block-list > :global(.rich-block-anchor:nth-child(5)) { animation-delay: 165ms; }
    .rich-block-list > :global(.rich-block-anchor:nth-child(n + 6)) { animation-delay: 195ms; }
  }

  @keyframes rich-block-reveal {
    from {
      opacity: 0;
      transform: translateY(5px);
    }
    to {
      opacity: 1;
      transform: translateY(0);
    }
  }

  /* A decision's options read as one set, not as separate blocks. */
  .rich-action-set { display: flex; flex-direction: column; align-items: flex-start; gap: .625rem; min-width: 0; }
  .rich-action-set > :global(.rich-block-anchor) { align-self: stretch; }
</style>
