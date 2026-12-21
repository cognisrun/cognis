<script lang="ts">
  import { renderInlineMarkdown, renderInlineMarkdownNoLinks } from '$lib/markdown';
  import { blockDescription, blockText, blockTitle, type RichBlock } from '$lib/rich-deliverable';
  import { blockSpan, blockSurface, blockTone, deltaText, valueText } from '../block-helpers';
  import RichIcon from '../RichIcon.svelte';
  import RichProgressBar from '../RichProgressBar.svelte';
  import { changedCell } from '../data-motion';
  import { getRichViewerContext } from '../viewer-context';
  import { formatValueParts, metricDelta, resolveNumberFormat, unitSpec } from '$lib/rich-value-format';
  import { metricSparkline } from '$lib/rich-data';
  import { tweened } from 'svelte/motion';
  import { cubicOut } from 'svelte/easing';
  import RichToneMarker from '../RichToneMarker.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Tooltip from '$lib/components/ui/Tooltip.svelte';

  export let block: RichBlock;
  const viewer = getRichViewerContext();
  const animated = tweened(0, { duration: 350, easing: cubicOut });
  let initialized = false;
  $: numeric = typeof block.value === 'number' ? block.value : null;
  $: if (numeric !== null) {
    const reduce = typeof matchMedia !== 'undefined' && matchMedia('(prefers-reduced-motion: reduce)').matches;
    void animated.set(numeric, { duration: !initialized || reduce ? 0 : 350 });
    initialized = true;
  }

  $: tone = blockTone(block);
  // A unit ID or custom notation formats the number; any other unit text stays a suffix label.
  $: metricUnit = unitSpec(block.unit);
  $: formatted = numeric !== null && (metricUnit !== null || typeof block.decimals === 'number');
  $: numberFormat = resolveNumberFormat(viewer?.numberFormat(), block.number_format);
  // While tweening toward an integer, format whole intermediate values so digits do not
  // flicker; the final value uses the same automatic precision as the static exports.
  // A trailing unit keeps its own space and is drawn smaller than the number.
  $: parts = numeric !== null && formatted
    ? formatValueParts(Number.isInteger(numeric) ? Math.round($animated) : $animated, { unit: metricUnit, decimals: typeof block.decimals === 'number' ? block.decimals : null, numberFormat })
    : null;
  $: displayed = numeric === null
    ? valueText(block.value ?? blockText(block))
    : parts
      ? parts.number
      : valueText(Number($animated.toFixed(Number.isInteger(numeric) ? 0 : 2)));
  // The formatted unit when the value carries one, else a free-text `unit` label after a space.
  $: freeUnit = metricUnit === null ? blockText(block, 'unit') : '';
  $: unitText = parts?.suffix || (freeUnit ? ` ${freeUnit}` : '');
  $: delta = deltaText(block.delta);
  $: hasDelta = block.delta !== undefined && block.delta !== null && block.delta !== '';
  // A numeric delta with delta_unit reads like Grafana Stat: arrow, sign and the colour its direction earns.
  $: typed = metricDelta(block, numberFormat);
  $: detail = typeof block.delta_detail === 'string' || typeof block.delta_detail === 'number'
    ? String(block.delta_detail).trim()
    : '';
  let cardWidth = 0;
  $: sparkline = metricSparkline(block, { timeZone: viewer?.timezone() ?? 'UTC', width: cardWidth });
  const SPARK_HEIGHT = 32;
  const sparkPoint = ([x, y]: [number, number]) => `${(x * 100).toFixed(2)},${(2 + (1 - y) * (SPARK_HEIGHT - 4)).toFixed(2)}`;
  $: surface = blockSurface(block);
  $: span = blockSpan(block);
  $: progress = block.progress && typeof block.progress === 'object' && !Array.isArray(block.progress)
    ? block.progress as Record<string, unknown>
    : null;
</script>

<article
  bind:clientWidth={cardWidth}
  class="rich-metric tone-{tone}"
  data-rich-block-type="metric"
  data-rich-surface={surface}
  style:grid-column={span ? `span ${span}` : undefined}
>
  <div class="rich-metric-heading">
    {#if block.icon}<RichIcon icon={block.icon} label={blockText(block, 'icon_label')} />{/if}
    <span class="rich-metric-label">{@html renderInlineMarkdown(blockTitle(block) || 'Metric')}</span>
    {#if blockText(block, 'timestamp') || blockText(block, 'time')}<time>{blockText(block, 'timestamp') || blockText(block, 'time')}</time>{/if}
  </div>
  <div class="metric-reading" aria-busy={block.__data_status === 'loading'}>
    {#if block.__data_status === 'loading'}
      <strong class="rich-metric-value rich-value-placeholder" aria-label="Loading value">&nbsp;</strong>
    {:else}
    <RichToneMarker {tone} size={18} />
    <strong class="rich-metric-value" class:numeric={numeric !== null} use:changedCell={block.value}>{#if formatted}{displayed}{:else}{@html renderInlineMarkdown(displayed)}{/if}{#if unitText}<small class="rich-metric-unit">{unitText}</small>{/if}</strong>
    {#if hasDelta && !typed && !detail}
      <em class="metric-delta">{@html renderInlineMarkdown(delta)}</em>
    {:else if hasDelta}
      <span class="metric-delta-wrap">
        {#if detail && !viewer?.exportMode}
          <!-- Hover or keyboard focus shows the detail; a tap toggles it on touch screens. -->
          <Tooltip text={detail} placement="bottom">
            <Button
              variant="link"
              size="inline"
              class="metric-delta has-detail {typed ? 'typed' : ''}"
              data-delta-tone={typed?.tone}
            >{#if typed}<span class="metric-delta-arrow" aria-hidden="true">{typed.arrow}</span>{typed.text}{:else}{@html renderInlineMarkdownNoLinks(delta)}{/if}<span class="sr-only">: {detail}</span></Button>
          </Tooltip>
        {:else}
          <em class="metric-delta" class:typed={typed !== null} data-delta-tone={typed?.tone}>{#if typed}<span class="metric-delta-arrow" aria-hidden="true">{typed.arrow}</span>{typed.text}{:else}{@html renderInlineMarkdown(delta)}{/if}</em>
          {#if detail}<span class="metric-delta-detail inline">{detail}</span>{/if}
        {/if}
      </span>
    {/if}
    {/if}
  </div>
  {#if sparkline.length && block.__data_status !== 'loading'}
    <svg class="metric-sparkline" viewBox="0 0 100 {SPARK_HEIGHT}" preserveAspectRatio="none" aria-hidden="true">
      {#each sparkline as segment}
        {#if segment.length === 1}
          <circle cx={segment[0][0] * 100} cy={2 + (1 - segment[0][1]) * (SPARK_HEIGHT - 4)} r="1.5" />
        {:else}
          <polygon points="{(segment[0][0] * 100).toFixed(2)},{SPARK_HEIGHT} {segment.map(sparkPoint).join(' ')} {(segment[segment.length - 1][0] * 100).toFixed(2)},{SPARK_HEIGHT}" />
          <polyline points={segment.map(sparkPoint).join(' ')} vector-effect="non-scaling-stroke" />
        {/if}
      {/each}
    </svg>
  {/if}
  {#if blockDescription(block)}<p>{@html renderInlineMarkdown(blockDescription(block))}</p>{/if}
  {#if progress}
    <RichProgressBar
      value={progress.value}
      max={progress.max}
      label={typeof progress.label === 'string' ? progress.label : ''}
      {tone}
    />
  {/if}
</article>

<style>
  /* The value follows the card: a wide card reads big, a narrow one shrinks it instead of wrapping. */
  .rich-metric { --rich-fs-metric-value: clamp(1.5rem, 13cqi, 3rem); }
  /* The light themes keep the card on a surface the page nearly matches: a hairline separates it. */
  :global([data-resolved-theme='light']) .rich-metric:not([data-rich-surface]) { box-shadow: 0 0 0 1px var(--rich-line), var(--rich-shadow-surface); }
  .rich-metric .metric-reading { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: flex-start; gap: .5rem; }
  .rich-metric .metric-delta { margin: 0; font-style: normal; color: var(--rich-muted); }
  .rich-metric .metric-delta-wrap { position: relative; display: inline-flex; flex-wrap: wrap; align-items: baseline; gap: .375rem; }
  .rich-metric :global(.metric-delta.has-detail) { font: inherit; cursor: help; text-decoration: underline dotted; text-underline-offset: .2em; }
  .rich-metric :global(.metric-delta.has-detail.typed) { font-weight: 600; font-variant-numeric: tabular-nums; }
  .rich-metric :global(.metric-delta.has-detail:not([data-delta-tone])),
  .rich-metric :global(.metric-delta.has-detail[data-delta-tone='neutral']) { color: var(--rich-muted); }
  .rich-metric :global(.metric-delta.has-detail[data-delta-tone='positive']) { color: var(--rich-tone-success-fg); }
  .rich-metric :global(.metric-delta.has-detail[data-delta-tone='critical']) { color: var(--rich-tone-danger-fg); }
  .rich-metric .metric-delta.typed { font-weight: 600; font-variant-numeric: tabular-nums; }
  .rich-metric .metric-delta-arrow { margin-inline-end: .25em; font-size: .8em; }
  .rich-metric .metric-delta[data-delta-tone='positive'] { color: var(--rich-tone-success-fg); }
  .rich-metric .metric-delta[data-delta-tone='critical'] { color: var(--rich-tone-danger-fg); }
  .rich-metric .metric-delta[data-delta-tone='neutral'] { color: var(--rich-muted); }
  .rich-metric .metric-delta-detail.inline { color: var(--rich-muted); font-size: .875em; }
  .rich-metric .metric-sparkline { display: block; width: 100%; height: 2rem; margin-block-start: .5rem; color: var(--rich-metric-accent, var(--rich-accent)); overflow: visible; }
  .rich-metric .metric-sparkline polygon { fill: currentColor; fill-opacity: .14; stroke: none; }
  .rich-metric .metric-sparkline polyline { fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linejoin: round; }
  .rich-metric .metric-sparkline circle { fill: currentColor; }
  .tone-positive .rich-metric-value, .tone-success .rich-metric-value,
  .tone-critical .rich-metric-value, .tone-danger .rich-metric-value,
  .tone-warning .rich-metric-value, .tone-info .rich-metric-value { color: var(--rich-tone-fg); }
  .tone-success .metric-delta, .tone-positive .metric-delta { color: var(--rich-tone-success-fg); }
  .tone-danger .metric-delta, .tone-critical .metric-delta { color: var(--rich-tone-danger-fg); }
  .tone-warning .metric-delta { color: var(--rich-tone-warning-fg); }
</style>
