<script lang="ts">
  import Motion from './Motion.svelte';
  export let parameters: Record<string, unknown>;
  export let cs: boolean;
  const simple = parameters.simple;
  let frequency = Number(parameters.frequency ?? 2);
  let amplitude = Number(parameters.amplitude ?? 30);
  $: wavelength = 288 / frequency;
  $: length = (4/frequency).toLocaleString(cs?'cs':'en',{maximumFractionDigits:2});
  function height(x: number, phase: number, width: number, a: number) {
    return 102 - a * Math.sin(2 * Math.PI * (x / width - phase));
  }
  function rope(phase: number, width: number, a: number) {
    return Array.from({length:145}, (_,i) => `${16+2*i},${height(2*i,phase,width,a).toFixed(2)}`).join(' ');
  }
</script>

<Motion {cs} rate={frequency/4} let:phase>
  <svg viewBox="0 0 320 202" role="img" aria-label={cs?'Vlna běží doprava. Korálek kmitá nahoru a dolů.':'The wave travels right. The bead moves up and down.'}>
    <rect width="320" height="202" rx="18" fill="var(--wash)"/>
    <path d="M16 102H304M160 46V158" stroke="currentColor" opacity=".45" stroke-dasharray="4 4"/>
    <path d="M16 30v-9h{wavelength}v9" fill="none" stroke="currentColor" stroke-width="1.5"/>
    <text x={16+wavelength/2} y="39" text-anchor="middle" fill="currentColor" font-size="13">{simple?'↔':`${length} m`}</text>
    <polyline points={rope(phase,wavelength,amplitude)} fill="none" stroke="var(--ink)" stroke-width="6" stroke-linecap="round"/>
    <polyline points={rope(phase,wavelength,amplitude)} fill="none" stroke="white" opacity=".58" stroke-width="2" stroke-dasharray="2 6"/>
    <g transform={`translate(160 ${height(144,phase,wavelength,amplitude)})`}>
      <circle r="10" fill="orange" stroke="saddlebrown" stroke-width="2"/>
      <circle cx="-3" cy="-3" r="3" fill="lightyellow"/>
    </g>
    <g transform={`translate(${16+((phase+.25)%1)*wavelength} ${102-amplitude})`}>
      <circle r="5" fill="var(--rich-surface)" stroke="var(--ink)" stroke-width="2"/>
    </g>
    <path d="M200 178H296l-8 -6m8 6 -8 6" stroke="var(--ink)" stroke-width="3" fill="none"/>
    <text x="20" y="183" fill="currentColor" font-size="14">{simple?(cs?'Směr vlny':'Wave direction'):'4 m/s'}</text>
  </svg>
</Motion>
<div class="sliders">
  <label><span>{simple?(cs?'Výška':'Height'):(cs?'Amplituda':'Amplitude')} <span class="measure">· {amplitude} cm</span></span>
    <input type="range" min="10" max="50" bind:value={amplitude}/></label>
  <label><span>{simple?(cs?'Kmitů za sekundu':'Cycles per second'):(cs?'Frekvence':'Frequency')} <span class="measure">· {frequency}{simple?'':' Hz'}</span></span>
    <input type="range" min="1" max="4" bind:value={frequency}/></label>
</div>
{#if !simple}
  <strong aria-live="polite">{cs?'Vlnová délka':'Wavelength'}: {length} m</strong>
{/if}
<p>{cs?'Sleduj žlutý korálek. Pohybuje se nahoru a dolů, zatímco vlna běží doprava. Co se stane, když rozkmitáš provaz rychleji?':'Watch the gold bead. It moves up and down as the wave travels right. What happens when you shake the rope faster?'}</p>
<small>{cs?'Čtyřikrát zpomaleno.':'Shown at quarter speed.'}</small>
