<script lang="ts">
  import { renderInlineMarkdown, renderMarkdown } from '$lib/markdown';
  import { blockBody, blockTitle, type RichBlock } from '$lib/rich-deliverable';
  import { blockTone } from '../block-helpers';
  import { resolveNumberFormat, statusTone, toneLabel } from '$lib/rich-value-tone';
  import { getRichViewerContext } from '../viewer-context';
  import { editionLanguage } from '../edition';
  const cs = editionLanguage();
  import { getActionsContext } from '../actions';
  import RichIcon from '../RichIcon.svelte';
  import RichIconTile from '../RichIconTile.svelte';
  import CircleCheck from 'lucide-svelte/icons/circle-check';
  import TriangleAlert from 'lucide-svelte/icons/triangle-alert';
  import OctagonAlert from 'lucide-svelte/icons/octagon-alert';
  import Info from 'lucide-svelte/icons/info';
  import Clock from 'lucide-svelte/icons/clock';

  export let block: RichBlock;

  const actionState = getActionsContext()?.state;
  const viewer = getRichViewerContext();
  const toneIcons = { positive: CircleCheck, warning: TriangleAlert, critical: OctagonAlert, info: Info };
  $: focus = block.variant === 'focus';
  // A focus callout is a call to action: its tone is the `tone` field (info when absent), never the variant.
  $: tone = focus ? statusTone(block.tone) ?? 'info' : blockTone(block);
  $: run = focus && typeof block.run === 'string' ? block.run : '';
  $: ToneIcon = block.deadline ? Clock : toneIcons[tone as keyof typeof toneIcons] ?? Info;
  $: spoken = focus ? toneLabel(tone, resolveNumberFormat(viewer?.numberFormat(), block.number_format).locale) : null;
</script>

{#if focus}
  <aside class="rich-callout rich-callout-focus tone-{tone}" data-rich-block-type="callout" data-rich-callout-variant="focus">
    <RichIconTile {tone}>
      {#if block.icon}<RichIcon icon={block.icon} />{:else}<svelte:component this={ToneIcon} size={22} strokeWidth={2} />{/if}
    </RichIconTile>
    <div class="focus-text">
      {#if block.deadline}<div class="deadline">{cs() ? 'Rozhodnout do' : 'Decision by'} <time>{block.deadline}</time></div>{/if}
      {#if spoken}<span class="sr-only" lang={spoken.lang}>{spoken.label}</span>{/if}
      <strong>{@html renderInlineMarkdown(blockTitle(block) || 'Note')}</strong>
      <div class="rich-markdown">{@html renderMarkdown(blockBody(block))}</div>
    </div>
    {#if run && $actionState?.interactive}
      {#await import('../ActionControl.svelte') then module}
        <svelte:component this={module.default} name={run} launcher />
      {/await}
    {/if}
  </aside>
{:else}
  <aside class="rich-callout tone-{tone}" data-rich-block-type="callout">
    <div class="rich-callout-icon" aria-hidden="true"></div>
    <div>
      <strong>{@html renderInlineMarkdown(blockTitle(block) || 'Note')}</strong>
      <div class="rich-markdown">{@html renderMarkdown(blockBody(block))}</div>
    </div>
  </aside>
{/if}

<style>
  /* The single "what needs me" moment: a tone-washed strip with an icon tile, one line and one button. */
  .rich-callout-focus {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--rich-space-3) var(--rich-space-4);
    padding: var(--rich-space-4) var(--rich-space-5);
    border: 0;
    border-radius: calc(var(--rich-radius-lg) + .375rem);
    background: linear-gradient(var(--rich-tone-bg), var(--rich-tone-bg)), var(--rich-surface-raised);
    box-shadow: 0 0 0 1px var(--rich-tone-border);
  }
  .focus-text { flex: 1 1 14rem; min-width: 0; }
  .rich-callout-focus:has(.deadline) { background:color-mix(in srgb,var(--rich-accent) 12%,var(--rich-surface)); }
  .deadline { font-size:1.2rem; font-weight:600; color:var(--rich-text); margin-bottom:.5rem; }
  .deadline time { color:color-mix(in srgb,var(--rich-accent) 65%,var(--rich-text)); font-size:1.6rem; font-variant-numeric:tabular-nums; }
  .sr-only { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; }
  /* The tile must read against the strip, which is washed with the same tone. */
  .rich-callout-focus :global(.rich-icon-tile) { background: color-mix(in srgb, var(--rich-tone-fg) 16%, transparent); }
  .rich-callout-focus strong { display: block; font-size: var(--rich-fs-md); }
  .rich-callout-focus .focus-text :global(.rich-markdown > :first-child) { margin-top: .125rem; }
  .rich-callout-focus .focus-text :global(.rich-markdown > :last-child) { margin-bottom: 0; }
  .rich-callout-focus .focus-text :global(.rich-markdown) { color: var(--rich-text-secondary); }
  /* The icon helper tints with the accent; inside the tile it follows the tone. */
  .rich-callout-focus :global(.rich-icon) { background: transparent; color: inherit; }
  @media (max-width: 639px) {
    .rich-callout-focus > :global(.action-launcher), .rich-callout-focus > :global(.action-launcher button) { width: 100%; justify-content: center; }
  }
</style>
