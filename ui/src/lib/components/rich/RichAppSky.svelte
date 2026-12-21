<script lang="ts">
  // The theme's sun or moon on its arc in the app band: horizon to horizon, left to right.
  let { celestial, arc }: { celestial: 'sun' | 'moon'; arc: number } = $props();
  const x = $derived((1 - arc) ** 2 * 16 + 2 * (1 - arc) * arc * 120 + arc ** 2 * 224);
  const y = $derived((1 - arc) ** 2 * 92 + 2 * (1 - arc) * arc * -12 + arc ** 2 * 92);
</script>

<svg class="app-sky" viewBox="0 0 240 100" preserveAspectRatio="xMaxYMax meet" aria-hidden="true" data-celestial={celestial}>
  <path class="arc" d="M16 92Q120 -12 224 92" />
  <g style:transform={`translate(${x.toFixed(1)}px,${y.toFixed(1)}px)`}>
    {#if celestial === 'sun'}
      <circle class="glow" r="17" />
      <path class="rays" d="M0 -16v-4M11.3 -11.3l2.8 -2.8M-11.3 -11.3l-2.8 -2.8M16 0h4M-16 0h-4" />
      <circle class="body" r="9" />
    {:else}
      <circle class="glow" r="14" />
      <circle class="body" r="8" />
      <circle class="moon-shade" cx="4.5" cy="-3" r="7" />
    {/if}
  </g>
</svg>
