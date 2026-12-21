<script lang="ts">
  export let parameters: Record<string, unknown>;
  export let cs: boolean;
  let kind = String(parameters.kind ?? 'plant');
  let selected = 0;
  $: plant = kind === 'plant';
  $: names = cs ? ['Jádro','Membrána','Mitochondrie','Buněčná stěna','Chloroplast','Centrální vakuola']
    : ['Nucleus','Membrane','Mitochondrion','Cell wall','Chloroplast','Central vacuole'];
  $: notes = cs ? ['Uchovává většinu DNA buňky.', 'Řídí, co vstoupí do buňky a co ji opustí.',
    'Pomáhá buňce získat využitelnou energii ze živin.', 'Pevná vrstva chrání buňku a drží její tvar.',
    'Při fotosyntéze využívá světlo k tvorbě cukrů.', 'Zadržuje vodu a pomáhá udržet buňku pevnou.']
    : ['Stores most of the cell’s DNA.', 'Controls what enters and leaves the cell.',
    'Helps release usable energy from nutrients.', 'A rigid layer protects the cell and supports its shape.',
    'Uses light to make sugars during photosynthesis.', 'Holds water and helps keep the cell firm.'];
  $: points = [[90,110],[160,26],[135,171],[27,63],[203,53],[228,122]].slice(0,plant?6:3);
</script>

<div class="controls">
  {#each ['plant','animal'] as value,i}
    <label><input type="radio" value={value} bind:group={kind} on:change={()=>selected=0}/>
      {cs?['Buňka listu','Živočišná buňka'][i]:['Leaf cell','Animal cell'][i]}</label>
  {/each}
</div>
<svg viewBox="0 0 320 220" role="img" aria-label={names[selected]}>
  <rect width="320" height="220" rx="18" fill="var(--wash)"/>
  {#if plant}
    <rect x="18" y="12" width="284" height="196" rx="34" fill="palegreen" stroke="seagreen" stroke-width="9"/>
    <rect x="31" y="26" width="258" height="168" rx="23" fill="lightyellow" stroke="teal" stroke-width="4"/>
    <rect x="175" y="80" width="99" height="99" rx="31" fill="paleturquoise" stroke="steelblue" stroke-width="3"/>
    {#each [73,203] as x}
      <g transform="translate({x} 53)">
        <ellipse rx="32" ry="17" fill="mediumseagreen" stroke="darkgreen" stroke-width="2"/>
        <path d="M-20 -7v14M-15 -9v18M15 -9v18M20 -7v14" stroke="darkgreen" stroke-width="3"/>
      </g>
    {/each}
  {:else}
    <ellipse cx="160" cy="110" rx="135" ry="84" fill="mistyrose" stroke="teal" stroke-width="5"/>
  {/if}
  <circle cx="90" cy="110" r="34" fill="plum" stroke="indigo" stroke-width="3"/>
  <circle cx="105" cy="96" r="9" fill="darkorchid"/>
  {#each (plant ? [[135,171]] : [[135,171],[218,92]]) as [x,y]}
    <g transform="translate({x} {y}) rotate(-12)">
      <rect x="-32" y="-14" width="64" height="28" rx="14" fill="orange" stroke="sienna" stroke-width="2"/>
      <path d="M-25 3l6-11 7 16 7-16 7 16 7-16 7 16 7-14" fill="none" stroke="sienna" stroke-width="3"/>
    </g>
  {/each}
  {#each points as [x,y],i}
    <circle cx={x} cy={y} r={i===selected?14:11} fill={i===selected?'gold':'white'} stroke="midnightblue" stroke-width={i===selected?3:1}/>
    <text {x} y={y+5} fill="midnightblue" text-anchor="middle">{i+1}</text>
  {/each}
</svg>
<div class="controls">
  {#each points as _,i}
    <label><input type="radio" bind:group={selected} value={i}/>{i+1}. {names[i]}</label>
  {/each}
</div>
<p aria-live="polite"><strong>{names[selected]}.</strong> {notes[selected]}</p>
{#if !parameters.simple}
  <small>{cs?'Obě buňky mají části 1–3. Části 4–6 najdeš jen v zobrazené buňce listu.':'Both cells have parts 1–3. Only the leaf cell shown here has parts 4–6.'}</small>
{/if}
