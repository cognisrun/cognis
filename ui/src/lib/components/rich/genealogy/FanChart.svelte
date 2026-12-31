<script lang="ts">
  import '../rich-chart-hues.css';
  import { lifeSpan, type Graph } from './genealogy';
  import type { FanKind, FanLabel, FanLayout, FanWedge } from './fan';

  let { layout, graph, kind, selected, label, empty, onactivate, onreveal }: {
    layout: FanLayout;
    graph: Graph;
    kind: FanKind;
    selected: string;
    label: string;
    /** Shown under the centre when nobody surrounds the focus. */
    empty: string;
    onactivate: (id: string, keyboard: boolean) => void;
    /** A wedge got keyboard focus and may lie outside the visible part of the chart. */
    onreveal: (point: { x: number; y: number }) => void;
  } = $props();

  // One hue per great-grandparent line (or child's line), going round the circle.
  const HUES = ['amber', 'orange', 'pink', 'violet', 'sky', 'teal', 'green', 'lime'];
  /** The ring where branch colours start; they fade towards the edge. */
  const firstColoured = $derived(kind === 'ancestors' ? 3 : 1);

  function fill(wedge: FanWedge): string | undefined {
    if (wedge.generation === 0 || wedge.id === null || wedge.branch < 0) return undefined;
    const alpha = Math.max(0.16, 0.52 - (wedge.generation - firstColoured) * 0.08);
    return `rgb(var(--chart-hue-${HUES[wedge.branch % HUES.length]}) / ${alpha})`;
  }
  function title(wedge: FanWedge): string {
    const person = wedge.id ? graph.people.get(wedge.id) : undefined;
    return person ? [person.name, lifeSpan(person)].filter(Boolean).join(', ') : '';
  }
  /** Names are sized from an average glyph width; shrink a line that still renders wider. */
  function fitWidth(element: SVGTextElement, label: FanLabel) {
    const measure = () => {
      const width = element.getBBox?.().width ?? 0;
      if (width > label.width) element.setAttribute('font-size', String(label.size * label.width / width));
    };
    measure();
    return { update(next: FanLabel) { label = next; element.setAttribute('font-size', String(label.size)); measure(); } };
  }
  function keydown(event: KeyboardEvent, id: string) {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    onactivate(id, true);
  }
</script>

<svg class="fan-chart" role="group" aria-label={label}>
  {#each layout.wedges as wedge (wedge.key)}
    {#if wedge.id}
      {@const name = title(wedge)}
      <g class="wedge" class:centre={wedge.generation === 0} class:selected={selected === wedge.id}
        data-person={wedge.id} data-side={wedge.side >= 0 ? wedge.side : undefined}
        role="button" tabindex="0" aria-label={name}
        onclick={() => onactivate(wedge.id!, false)} onkeydown={(event) => keydown(event, wedge.id!)}
        onfocus={() => onreveal(wedge.anchor)}>
        <title>{name}</title>
        <path d={wedge.path} style:fill={fill(wedge)} />
        {#if wedge.label}
          {@render text(wedge)}
        {/if}
      </g>
    {:else}
      {#if wedge.label}
        <g class="wedge empty" role="img" aria-label={wedge.label.lines.join(' ')}>
          <path d={wedge.path} />
          {@render text(wedge)}
        </g>
      {:else}
        <g class="wedge empty" aria-hidden="true"><path d={wedge.path} /></g>
      {/if}
    {/if}
  {/each}
  {#if layout.wedges.length === 1}
    <text class="empty-note" y={layout.radius + 28} font-size="15">{empty}</text>
  {/if}
</svg>

{#snippet text(wedge: FanWedge)}
  {@const label = wedge.label!}
  {@const lines = label.lines}
  <text transform={`translate(${label.x} ${label.y}) rotate(${label.rotate})`} font-size={label.size} use:fitWidth={label}>
    {#each lines as line, index (index)}
      <tspan x="0" y={`${(index - (lines.length - 1) / 2) * 1.2}em`}
        class:years={wedge.id !== null && index === lines.length - 1 && lines.length > 1 && /\d/.test(line)}>{line}</tspan>
    {/each}
  </text>
{/snippet}

<style>
  .fan-chart { position: absolute; left: 0; top: 0; width: 1px; height: 1px; overflow: visible; }
  .wedge { cursor: pointer; outline: none; }
  .wedge path {
    fill: color-mix(in srgb, var(--rich-muted) 12%, var(--rich-surface-raised));
    stroke: var(--rich-surface-wash); stroke-width: 1.5; stroke-linejoin: round;
    transition: fill 160ms;
  }
  /* The two inner rings: the father's half warm, the mother's half cool, without branch colours. */
  .wedge[data-side='0'] path { fill: rgb(var(--chart-hue-amber) / .14); }
  .wedge[data-side='1'] path { fill: rgb(var(--chart-hue-sky) / .16); }
  .wedge.centre path { fill: var(--rich-text); }
  .wedge.centre text { fill: var(--rich-surface-raised); }
  .wedge.empty { cursor: default; }
  .wedge.empty path { fill: color-mix(in srgb, var(--rich-muted) 7%, var(--rich-surface-wash)); }
  .wedge.empty text { fill: var(--rich-text-secondary); font-style: italic; font-weight: 400; }
  .wedge:hover path, .wedge:focus-visible path { stroke: var(--rich-accent); stroke-width: 2; }
  .wedge.empty:hover path { stroke: var(--rich-surface-wash); stroke-width: 1.5; }
  .wedge.selected path { stroke: var(--rich-accent); stroke-width: 3; }
  text {
    fill: var(--rich-text); font-weight: var(--rich-fw-semibold, 600); text-anchor: middle; dominant-baseline: central;
    pointer-events: none;
  }
  text.empty-note { fill: var(--rich-text-secondary); font-weight: 400; }
  tspan.years { font-weight: 400; opacity: .72; font-variant-numeric: tabular-nums; }
  @media (prefers-reduced-motion: reduce) { .wedge path { transition: none; } }
</style>
