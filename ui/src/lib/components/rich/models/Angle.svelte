<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  export let parameters: Record<string, unknown>;
  export let cs: boolean;
  let degrees = Number(parameters.degrees ?? 60);
  let length = Number(parameters.length ?? 5);
  $: radians = degrees * Math.PI / 180;
  $: kind = (cs ? ['Nulový','Ostrý','Pravý','Tupý','Přímý'] : ['Zero','Acute','Right','Obtuse','Straight'])
    [degrees === 0 ? 0 : degrees < 90 ? 1 : degrees === 90 ? 2 : degrees < 180 ? 3 : 4];
</script>

<svg viewBox="0 0 320 200" role="img" aria-label={`${kind} · ${degrees}°`}>
  <rect width="320" height="200" rx="18" fill="var(--wash)"/>
  <g transform="translate(160 166)">
    <path d="M-138 0A138 138 0 0 1 138 0Z" fill="var(--rich-surface)" stroke="var(--ink)"/>
    {#each Array(37) as _,i}
      <path d="M138 0h{i%3 ? -5 : -11}" transform="rotate({-5*i})" stroke="currentColor"/>
    {/each}
    <path d="M0 -138V0" stroke="currentColor" stroke-dasharray="4 3"/>
    {#if degrees === 90}
      <rect x="0" y="-21" width="21" height="21" fill="none" stroke="currentColor" stroke-width="2"/>
    {:else}
      <path d="M0 0H50A50 50 0 0 0 {50*Math.cos(radians)} {-50*Math.sin(radians)}Z" fill="orange" fill-opacity=".4" stroke="darkorange" stroke-width="2"/>
    {/if}
    {#each [0,-degrees] as rotation,i}
      <g transform="rotate({rotation})" fill={i ? 'darkorange':'var(--ink)'}>
        <rect x="0" y="-3" width={length*20} height="6"/>
        <path d="M{length*20} 0l-12-8v16Z"/>
      </g>
    {/each}
    <circle r="6" fill="currentColor"/>
    <text y="-144" text-anchor="middle" fill="currentColor">90°</text>
  </g>
</svg>
<div class="sliders">
  <label><span>{cs?'Úhel':'Angle'} <span class="measure">· {degrees}°</span></span>
    <input type="range" min="0" max="180" bind:value={degrees}/></label>
  <label><span>{cs?'Délka ramen':'Arm length'} <span class="measure">· {length}</span></span>
    <input type="range" min="3" max="6" bind:value={length}/></label>
</div>
<div class="controls">
  <Button variant="secondary" onclick={()=>degrees=90}>{cs?'Pravý úhel':'Right angle'} · 90°</Button>
  <strong aria-live="polite">{kind} · {degrees}°</strong>
</div>
<p>{cs?'Prodluž ramena. Změnil se úhel?':'Lengthen the arms. Did the angle change?'}
  {#if !parameters.simple}{cs?'Rozhoduje rozevření, ne délka ramen.':'The opening determines the angle, not the length of the arms.'}{/if}</p>
