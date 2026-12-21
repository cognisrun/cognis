<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  export let parameters: Record<string, unknown>;
  export let cs: boolean;
  const id = `lamp-${crypto.randomUUID()}`;
  let voltage = Number(parameters.voltage ?? 6);
  let resistance = Number(parameters.resistance ?? 6);
  let closed = parameters.closed !== false;
  let visible = false;
  const format = (n: number) => n.toLocaleString(cs ? 'cs' : 'en', { maximumSignificantDigits: 3 });
  const wires = 'M48 140V156Q48 174 66 174H224Q242 174 242 156V134 M218 134H194V58Q194 46 182 46H155 M95 46H64Q48 46 48 62V63';
  $: power = voltage ** 2 / resistance;
  $: brightness = .16 + .84 * Math.log1p(power) / Math.log(145);

  function observe(node: HTMLElement) {
    const observer = new IntersectionObserver(([entry]) => visible = entry.isIntersecting);
    observer.observe(node);
    return { destroy: () => observer.disconnect() };
  }
</script>

<div use:observe>
  {#each [true,false] as on}
    <div class:alternate={on !== closed}>
      <div class="scene">
        <svg viewBox="0 0 320 205" aria-hidden="true" fill="none" stroke="currentColor"
          stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
          {#if on}
            <defs>
              <radialGradient id={id}>
                <stop stop-color="lightyellow"/>
                <stop offset=".42" stop-color="gold"/>
                <stop offset="1" stop-color="darkorange" stop-opacity="0"/>
              </radialGradient>
            </defs>
            <circle cx="238" cy="82" r="82" stroke="none" fill={`url(#${id})`} opacity={brightness}/>
            <path d="M238 22V31 M195 40l7 7 M280 40l-7 7 M290 82h9 M280 121l-6-6 M177 82h9"
              stroke="darkorange" stroke-width="4" opacity={brightness}/>
          {/if}
          <path d={wires} stroke-width="9" opacity=".22"/>
          <path d={wires} stroke-width="5" stroke="var(--rich-surface)"/>
          <rect x="39" y="52" width="18" height="14" rx="4" fill="var(--wash)" transform="translate(0 11)"/>
          <rect x="26" y="70" width="44" height="70" rx="8" fill="var(--ink)"/>
          <path d="M27 92V79Q27 71 35 71H61Q69 71 69 79V92Z" fill="sandybrown" stroke="none"/>
          <path d="M33 78V132" stroke="white" opacity=".38" stroke-width="4"/>
          <path d="M42 82h12m-6-6v12" stroke="saddlebrown"/>
          <path d="M42 128h12" stroke="var(--rich-surface)"/>
          <path d="M43 112l8-13-1 8h5l-9 13 2-8Z" fill="var(--rich-surface)" stroke="none"/>
          <rect x="79" y="44" width="92" height="18" rx="8" fill="var(--wash)"/>
          <circle cx="155" cy="46" r="7" fill="sandybrown"/>
          <path d={`M95 46L155 ${on ? 46 : 13}`} stroke-width="10"/>
          <path d={`M95 46L155 ${on ? 46 : 13}`} stroke="sandybrown" stroke-width="5"/>
          <circle cx="95" cy="46" r="8" fill="var(--rich-surface)"/>
          <circle cx="155" cy={on ? 46 : 13} r="10" fill="var(--ink)"/>
          {#if on && closed}
            <path class="drift" d={wires.replace('M95 46','H95')} stroke="var(--ink)" stroke-width="6"
              stroke-dasharray=".1 19.9" style:animation-duration={`${.7 * resistance / voltage}s`}
              style:animation-play-state={visible ? 'running' : 'paused'}/>
          {/if}
          <g transform="translate(238 82)">
            <path d="M-16 38C-16 26-36 24-36 0A36 36 0 1 1 36 0C36 24 16 26 16 38Z"
              fill={on ? 'lemonchiffon' : 'var(--wash)'} fill-opacity={on ? .3+brightness*.7 : 1}/>
            <path d="M-24-9Q-19-23-6-25" stroke="white" stroke-width="5"/>
            <path d="M-8 39L-14-2L-7 6L0-4L7 6L14-2L8 39" stroke={on ? 'saddlebrown' : 'currentColor'}/>
            <rect x="-20" y="37" width="40" height="22" rx="7" fill="var(--wash)"/>
            <path d="M-17 46L17 42M-17 53L17 49"/>
          </g>
        </svg>
        <div class="lever controls">
          <Button variant="link" aria-label={cs ? 'Vypínač' : 'Switch'} aria-pressed={closed}
            onclick={() => closed = !closed} />
        </div>
      </div>
      <div role="status" aria-atomic="true">
        <strong>{on ? (cs ? 'Žárovka svítí!' : 'Lamp on!') : (cs ? 'Žárovka nesvítí.' : 'Lamp off.')}</strong>
        {#if !parameters.simple}
          {format(on ? voltage/resistance : 0)} A · {format(on ? power : 0)} W
        {/if}
      </div>
    </div>
  {/each}
</div>
<div class="controls">
  <label class="toggle"><input type="checkbox" bind:checked={closed}/>{cs ? 'Uzavřít obvod' : 'Close switch'}</label>
</div>
{#if !parameters.simple}
  <div class="sliders">
    <label><span>{cs ? 'Napětí' : 'Voltage'} <span class="measure">· {voltage} V</span></span><input type="range" min="1" max="12" bind:value={voltage}/></label>
    <label><span>{cs ? 'Odpor' : 'Resistance'} <span class="measure">· {resistance} Ω</span></span><input type="range" min="1" max="24" bind:value={resistance}/></label>
  </div>
{/if}
<p>{#if parameters.simple}
    {closed ? (cs ? 'Proud může téct dokola. Zkus vypínač!' : 'Electricity can go all the way around. Try the switch!') :
      (cs ? 'Cesta je přerušená. Spoj ji vypínačem!' : 'The path is broken. Tap the switch to join it!')}
  {:else}
    {closed ? (cs ? 'Tečky ukazují, jak se elektrony posouvají od − k +, proti směru proudu.' : 'Dots show electron drift from − to +, opposite the current.') :
      (cs ? 'Elektrony se nepohybují obvodem. Vypínač přerušil cestu.' : 'The open switch stops the flow of electrons.')}
    {cs ? 'Čím vyšší je výkon, tím jasněji žárovka svítí.' : 'More power means a brighter lamp.'}
  {/if}</p>
<style>
  .alternate { display:none; }
  .scene { position:relative; max-width:26rem; margin:auto; }
  .scene .lever { position:absolute; inset:0 auto auto 22%; width:34%; height:47%; }
  .lever :global(button) { width:100%; height:100%; justify-content:center; align-items:flex-end; padding:0; background:transparent; }
  [role=status] { text-align:center; font-variant-numeric:tabular-nums; }
  strong { margin-inline-end:.5rem; }
  .controls .toggle { display:flex; align-items:center; gap:.6rem; cursor:pointer; }
  input[type=checkbox] { width:1.4rem; height:1.4rem; }
  @keyframes flow { to { stroke-dashoffset:-20; } }
  @media screen and (prefers-reduced-motion:no-preference) { .drift { animation:flow linear infinite; } }
  @media print { .alternate { display:block; } p { display:none; } }
</style>
