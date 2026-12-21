<script lang="ts">
  import Motion from './Motion.svelte';
  export let parameters: Record<string, unknown>;
  export let cs: boolean;
  let radius = Number(parameters.radius ?? 2);
  let mass = Number(parameters.mass ?? 1);
  const simple = parameters.simple;
  const uid = crypto.randomUUID();
  $: period = Math.sqrt(radius ** 3 / mass);
</script>

<Motion {cs} rate={.5 / period} let:phase>
  <svg viewBox="0 0 320 256" role="img" aria-label={cs ? 'Planeta obíhá kolem hvězdy. Gravitace ji přitahuje ke středu.' : 'A planet circles a star. Gravity pulls it inward.'}>
    <defs>
      <radialGradient id={uid}>
        <stop stop-color="lightyellow"/><stop offset=".33" stop-color="gold"/>
        <stop offset=".37" stop-color="darkorange"/><stop offset=".39" stop-color="orange" stop-opacity=".5"/>
        <stop offset="1" stop-color="orange" stop-opacity="0"/>
      </radialGradient>
    </defs>
    <rect width="320" height="256" rx="20" fill="var(--wash)"/>
    {#each Array(64) as _, i}
      <circle cx={12+i*73%296} cy={12+i*i*17%231} r={i%4===0?1.4:.75} fill="currentColor" opacity=".3"/>
    {/each}
    <g transform="translate(160 128)">
      {#each [2,3,4] as r}
        <circle r={r*25} fill="none" stroke="var(--ink)" stroke-width={r===radius?1.7:1} stroke-dasharray={r===radius?'none':'3 6'} opacity={r===radius?.8:.26}/>
      {/each}
      <circle r={36+mass*3} fill={`url(#${uid})`}/>
      <circle r={13+mass} stroke="chocolate" fill="none"/>
      <path d="M-9 -4Q-7 -10 1 -10" fill="none" stroke="lightyellow" stroke-width="3" stroke-linecap="round"/>
      <g transform={`rotate(${phase*360-38}) translate(${radius*25} 0)`}>
        <path d="M-12 0H-30m6 -5l-6 5 6 5" stroke="currentColor" fill="none" stroke-width="3"/>
        <path d="M0 12V38m-5 -6 5 6 5 -6" stroke="var(--ink)" fill="none" stroke-width="3"/>
        <circle r="11" fill="dodgerblue" stroke="midnightblue" stroke-width="2"/>
        <path d="M-9 -4Q-6 -11 1 -10L4 -6 -2 -1 -3 4 -8 2ZM4 1L10 -2Q11 6 3 9L1 5Z" fill="lightgreen"/>
        <path d="M2 -10A10 10 0 0 1 2 10Q11 0 2 -10" fill="midnightblue" opacity=".56"/>
      </g>
    </g>
  </svg>
</Motion>
<div class="sliders">
  <label><span>{simple ? (cs?'Vzdálenost':'Distance') : (cs?'Poloměr':'Radius')} <span class="measure">· {radius}{simple?'':' AU'}</span></span>
    <input type="range" min="2" max="4" bind:value={radius}/></label>
  <label><span>{cs?'Hmotnost hvězdy':'Star mass'} <span class="measure">· {mass}{simple?'':' M☉'}</span></span>
    <input type="range" min="1" max="4" bind:value={mass}/></label>
</div>
{#if !simple}
  <strong aria-live="polite">{cs?'Doba oběhu (roky)':'Period (years)'}: {period.toLocaleString(cs?'cs':'en',{maximumFractionDigits:2})}</strong>
{/if}
<p>{cs?'Planeta letí vpřed, ale gravitace ji stále táhne ke hvězdě. Zkus ji posunout dál. Jak dlouho jí teď trvá jeden oběh?':'The planet moves forward while gravity pulls it inward. Move it farther out. How long does one orbit take now?'}</p>
