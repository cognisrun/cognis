<script lang="ts">
  export let parameters: Record<string, unknown>;
  export let cs: boolean;
  let parts = Number(parameters.parts ?? 4);
  let selected = Number(parameters.selected ?? 2);
  $: circle = parameters.shape === 'circle';
  $: if (selected > parts) selected = parts;
  $: comparison = selected*2 === parts ? (cs ? 'přesně' : 'equal to')
    : selected*2 < parts ? (cs ? 'méně než' : 'less than') : (cs ? 'více než' : 'more than');
</script>

<svg viewBox={circle ? '0 0 320 178' : '0 0 320 128'} aria-hidden="true">
  {#each [[selected, parts], [1, 2]] as [count, total], row}
    {#if circle}
      {@const angle = 2*Math.PI/total}
      <g transform={`translate(${80+160*row} 72)`}>
        <circle r="67" fill="var(--wash)" stroke="var(--ink)" stroke-width="2"/>
        {#each Array(total) as _, i}
          <g transform={`rotate(${i*360/total})`}>
            <path class:chosen={i<count} d={`M0 0V-63A63 63 0 0 1 ${63*Math.sin(angle)} ${-63*Math.cos(angle)}Z`}/>
          </g>
        {/each}
      </g>
    {:else}
      {#each Array(total) as _, i}
        <rect class:chosen={i<count} x={4+i*312/total} y={6+row*68} width={312/total} height="33" rx="5"/>
      {/each}
    {/if}
    <text x={circle ? 80+160*row : 4} y={circle ? 165 : 57+row*68}
      text-anchor={circle ? 'middle' : 'start'} fill="currentColor" font-weight="700">{count}/{total}</text>
  {/each}
  {#if !circle}<path d="M160 1V115" stroke="currentColor" stroke-dasharray="4 3"/>{/if}
</svg>
<div role="status" aria-atomic="true">{selected}/{parts} — {comparison} {cs ? 'polovina celku' : 'half of the whole'}.</div>
<div class="sliders">
  <label><span>{cs ? 'Počet dílků' : 'Equal pieces'} <span class="measure">· {parts}</span></span><input type="range" min="2" max="12" bind:value={parts}/></label>
  <label><span>{cs ? 'Vybráno' : 'Selected pieces'} <span class="measure">· {selected}</span></span><input type="range" min="0" max={parts} bind:value={selected}/></label>
</div>
<style>
  rect, g path { fill:var(--wash); stroke:var(--rich-surface); stroke-width:2; }
  .chosen { fill:var(--ink); }
  [role=status] { text-align:center; font-weight:600; }
  @keyframes pop { from { transform:scale(.75); opacity:.2; } 70% { transform:scale(1.03); } }
  @media screen and (prefers-reduced-motion:no-preference) {
    .chosen { transform-box:fill-box; transform-origin:center; animation:pop .28s ease-out; }
  }
</style>
