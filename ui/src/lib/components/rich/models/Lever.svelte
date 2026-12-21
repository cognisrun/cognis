<script lang="ts">
  export let parameters: Record<string, unknown>;
  export let cs: boolean;
  const simple = parameters.simple;
  let force = Number(parameters.force ?? 2);
  let distance = Number(parameters.distance ?? 4);
  $: moment = force * distance;
  $: tilt = Math.sign(moment - 8);
  $: result = (cs ? ['Převažuje vlevo','Rovnováha','Převažuje vpravo']
    : ['Left side drops','Balanced','Right side drops'])[tilt+1];
  $: equation = tilt === 0
    ? `4 N × 2 m = ${force} N × ${distance} m = 8 N·m`
    : `8 N·m ${tilt > 0 ? '<' : '>'} ${moment} N·m`;
</script>

<svg viewBox="0 0 320 212" role="img" aria-label={result}>
  <rect width="320" height="212" rx="20" fill="var(--wash)"/>
  <ellipse cx="160" cy="193" rx="121" ry="8" fill="var(--ink)" opacity=".15"/>
  <path d="M12 128H308" stroke="currentColor" stroke-dasharray="4 5" opacity=".55"/>
  <path d="M160 120L121 191H199Z" fill="teal" stroke="darkslategray" stroke-width="3"/>
  <g transform="rotate({tilt*10} 160 128)">
    <rect x="16" y="120" width="288" height="16" rx="6" fill="burlywood" stroke="saddlebrown" stroke-width="2"/>
    {#each [-4,-3,-2,-1,1,2,3,4] as mark}
      <path d="M{160+32*mark} 120v7" stroke="saddlebrown" stroke-width="2"/>
    {/each}
    {#each [-2,distance] as arm}
      {@const load = arm < 0 ? 4 : force}
      <g transform="translate({32*arm} 0)">
        <rect x="145" y="94" width="30" height="25" rx="5" fill={arm<0?'steelblue':'darkorange'} stroke="midnightblue"/>
        <path d="M150 98h20" stroke="white" stroke-width="3" opacity=".65"/>
        <g transform="rotate({-tilt*10} 160 94)">
          <path d="M160 89v{-load*6}M153 81l7 8 7-8" stroke="currentColor" stroke-width="3" fill="none"/>
          {#if !simple}<text x="160" y={72-load*6} text-anchor="middle" fill="currentColor">{load} N</text>{/if}
        </g>
      </g>
      <path d="M160 148h{32*arm}v-7" stroke="currentColor" fill="none"/>
      <rect x={139+16*arm} y="152" width="42" height="24" rx="12" fill="var(--rich-surface)"/>
      <text x={160+16*arm} y="169" text-anchor="middle" fill="currentColor">{Math.abs(arm)}{simple?'':' m'}</text>
    {/each}
  </g>
  <circle cx="160" cy="128" r="10" stroke="darkslategray" stroke-width="3" fill="gold"/>
</svg>
<div class="sliders">
  <label><span>{cs?'Síla vpravo':'Right force'} <span class="measure">· {force}{simple?'':' N'}</span></span>
    <input type="range" min="1" max="8" bind:value={force}/></label>
  <label><span>{cs?'Od osy':'From pivot'} <span class="measure">· {distance}{simple?'':' m'}</span></span>
    <input type="range" min="1" max="4" bind:value={distance}/></label>
</div>
<strong aria-live="polite">{simple ? result : `${result}: ${equation}`}</strong>
{#if !simple}
  <small>{cs?'Momenty platí pro vodorovnou páku. Náklon ukazuje jen směr.':'Moments are for the level beam. Tilt shows direction only.'}</small>
{/if}
<p>{cs?'Posuň oranžové závaží blíž k ose. Jak musíš změnit sílu, aby se páka vyrovnala?':'Move the orange weight closer to the pivot. How must the force change to balance the beam?'}</p>
