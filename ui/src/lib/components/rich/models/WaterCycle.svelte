<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  import Motion from './Motion.svelte';
  export let parameters: Record<string, unknown>;
  export let cs: boolean;
  let route = String(parameters.route ?? 'river');
  let step = 0;
  $: names = cs ? ['Vypařování','Kondenzace','Srážky','Odtok','Vsakování']
    : ['Evaporation','Condensation','Precipitation','Runoff','Infiltration'];
  $: notes = cs ? ['Slunce zahřívá vodu. Do vzduchu stoupá neviditelná vodní pára.',
    'Vzduch se ochladí. Pára se mění v drobné kapky, které tvoří oblak.',
    'Kapky se spojují a padají jako déšť.', 'Voda teče po povrchu do řeky a zpět do moře.',
    'Voda se vsakuje do půdy. Pod zemí může pomalu doputovat až do moře.']
    : ['Sunlight warms water. Invisible water vapour rises into the air.',
    'The air cools. Vapour turns into tiny droplets that form a cloud.',
    'Droplets join together and fall as rain.', 'Water runs downhill into a river and back to the sea.',
    'Water soaks into soil. Groundwater can slowly flow back to the sea.'];
  const paths = ['M58 162Q43 89 111 59','M111 59Q170 18 245 54','M245 54L235 119',
    'M235 119Q205 145 171 146T102 173L58 162','M235 119Q264 210 173 206T58 162'];
  $: active = step === 3 && route === 'groundwater' ? 4 : step;
</script>

<Motion {cs} rate={.24} let:phase>
  <svg viewBox="0 0 320 230" role="img" aria-label={names[active]}>
    <rect width="320" height="230" rx="18" fill="lightcyan"/>
    <circle cx="45" cy="40" r="31" fill="gold" opacity=".3"/>
    <circle cx="45" cy="40" r="21" fill="orange"/>
    <path d="M0 158Q35 165 80 157T180 159V230H18Q0 230 0 212Z" fill="steelblue"/>
    <path d="M80 177L178 100L208 127L273 70L320 125V212Q320 230 302 230H102Z" fill="tan"/>
    <path d="M80 177L178 100L208 127L273 70L320 125V160Q231 120 80 190Z" fill="seagreen"/>
    <path d="M247 93L273 70L297 98L276 91L268 99Z" fill="white"/>
    <path d="M133 69C109 69 110 36 141 37C149 9 191 7 206 30C231 14 254 26 255 40C288 36 292 69 270 69Z" fill="white" stroke="lightsteelblue" stroke-width="3"/>
    <path d="M221 78l-6 15m45-18-5 12m-27 9-5 12M25 181h26m-8 17h33" stroke="skyblue" stroke-width="4" stroke-linecap="round"/>
    {#each paths as d,i}
      {#if i === 0}
        <path {d} fill="none" stroke="steelblue" opacity={active === 0 ? .85 : .5}
          stroke-width={active===0?4:2} stroke-linecap="round" stroke-dasharray="4 7"/>
      {:else}
        <path {d} fill="none" stroke={i===active?'midnightblue':'steelblue'} stroke-width={i===active?6:3} stroke-dasharray={i===active?'none':'6 5'}/>
      {/if}
    {/each}
    <path d={paths[active]} pathLength="1" stroke="gold" stroke-width="12" stroke-linecap="round" fill="none" stroke-dasharray=".001 1" stroke-dashoffset={-phase}/>
  </svg>
</Motion>
<div class="controls">
  <Button variant={step===0?'primary':'secondary'} onclick={()=>step=0}>{cs?'Zahřát':'Warm'}</Button>
  <Button variant={step===1?'primary':'secondary'} onclick={()=>step=1}>{cs?'Ochladit':'Cool'}</Button>
  <Button variant={step===2?'primary':'secondary'} onclick={()=>step=2}>{cs?'Déšť':'Rain'}</Button>
  <Button variant={step===3?'primary':'secondary'} onclick={()=>step=3}>{cs?'Návrat':'Return'}</Button>
</div>
<div class="controls">
  {#each ['river','groundwater'] as value,i}
    <label><input type="radio" value={value} bind:group={route} on:change={()=>step=3}/>
      {cs ? ['Řekou','Pod zemí'][i] : ['River','Groundwater'][i]}</label>
  {/each}
</div>
<p aria-live="polite">{#if !parameters.simple}<strong>{names[active]}.</strong>{' '}{/if}{notes[active]}</p>
