<script lang="ts">
  import Motion from './Motion.svelte';
  export let parameters: Record<string, unknown>;
  export let cs: boolean;
  const states = ['solid','liquid','gas'];
  let state = String(parameters.state ?? 'solid');
  let heated = Boolean(parameters.heated);
  $: labels = cs ? ['Pevná látka','Kapalina','Plyn'] : ['Solid','Liquid','Gas'];
  $: notes = cs
    ? ['Částice kmitají na místě.', 'Částice zůstávají blízko sebe, ale mění sousedy.', 'Částice létají celou nádobou.']
    : ['Particles vibrate in place.', 'Particles stay close but slip past each other.', 'Particles fly throughout the container.'];

  function bounce(t: number) {
    return Math.abs(2 * (t % 1) - 1);
  }
  function position(i: number, phase: number, material: string) {
    const row = Math.floor(i / 6), col = i % 6;
    const a = 2 * Math.PI * phase;
    if (material === 'solid') return [105+22*col+2*Math.sin(5*a+i), 171-22*row+2*Math.cos(4*a+i*i)];
    if (material === 'liquid') {
      return [65+32*col+17*Math.sin(a*(1+row%2)+row*2)+4*Math.cos(a+i),
        171-24*row+3*Math.sin(3*a+i*5)];
    }
    return [44+232*bounce(phase*(2+i%3)+i*.38197), 36+134*bounce(phase*(3+i%2)+i*i*.137)];
  }
</script>

<div class="controls">
  {#each states as material,i}
    <label><input type="radio" bind:group={state} value={material}/>{labels[i]}</label>
  {/each}
</div>
<Motion {cs} rate={heated ? .28 : .13} let:phase>
  <svg viewBox="0 0 320 214" role="img" aria-label={notes[states.indexOf(state)]}>
    <rect width="320" height="214" rx="20" fill="var(--wash)"/>
    <ellipse cx="160" cy="194" rx="132" ry="9" fill="var(--ink)" opacity=".16"/>
    <rect x="28" y="18" width="264" height="170" rx="18" fill="var(--rich-surface)" stroke="var(--ink)" stroke-width="3"/>
    <path d="M37 36V167M283 36V167" stroke="var(--ink)" stroke-width="5" opacity=".14"/>
    {#each Array(24) as _,i}
      {@const [x,y] = position(i, phase, state)}
      <g transform="translate({x} {y})">
        <circle r="9" fill={i===14?'orange':'lightseagreen'} stroke={i===14?'saddlebrown':'darkslategray'} stroke-width="1.5"/>
        <ellipse cx="-3" cy="-3" rx="3" ry="2" fill="white" opacity=".8"/>
      </g>
    {/each}
    <path d="M58 190H262" stroke={heated?'orangered':'var(--ink)'} stroke-width="7" stroke-linecap="round"/>
  </svg>
</Motion>
<div class="controls"><label><input type="checkbox" bind:checked={heated}/>{cs?'Zahřát':'Heat up'}</label></div>
<strong aria-live="polite">{notes[states.indexOf(state)]} {heated ? (cs?'Teď se pohybují rychleji.':'Now they move faster.') : ''}</strong>
<small>{cs?'Sleduj zlatou částici.':'Follow the gold particle.'}
  {parameters.simple ? (cs?'Skupenství vybíráš ty.':'You choose the state.') :
    (cs?'Schéma 24 částic. Zahřátí mění rychlost, nepočítá změny skupenství.':'Schematic of 24 particles. Heating changes speed, not the selected state.')}
</small>

<style>
  .controls label { display:inline-flex; align-items:center; gap:.4rem; cursor:pointer; white-space:nowrap; }
  input { margin:0; width:1rem; height:1rem; }
</style>
