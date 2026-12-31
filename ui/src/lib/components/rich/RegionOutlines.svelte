<script lang="ts">
  import type { Crop } from './image-crop';

  /**
   * Highlight rectangles over a picture, in percent of the image. The overlay must fill the
   * box of an image shown whole and centred (`object-fit: contain`); `width` and `height`
   * are the image's natural size.
   */
  let { regions, width, height }: { regions: Crop[]; width: number; height: number } = $props();
</script>

<svg class="region-outlines" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="xMidYMid meet" aria-hidden="true">
  {#each regions as [x1, y1, x2, y2], index (index)}
    <rect x={x1 / 100 * width} y={y1 / 100 * height} width={(x2 - x1) / 100 * width} height={(y2 - y1) / 100 * height} />
  {/each}
</svg>

<style>
  .region-outlines { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
  rect {
    fill: var(--rich-accent, rgb(var(--color-accent))); fill-opacity: .16;
    stroke: var(--rich-accent, rgb(var(--color-accent))); stroke-width: 2; vector-effect: non-scaling-stroke;
  }
</style>
