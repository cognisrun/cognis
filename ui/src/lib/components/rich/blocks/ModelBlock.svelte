<script lang="ts">
  import type { RichBlock } from '$lib/rich-deliverable';
  import Button from '$lib/components/ui/Button.svelte';
  import Circuit from '../models/Circuit.svelte';
  import Fractions from '../models/Fractions.svelte';
  import Process from '../models/Process.svelte';
  import Orbit from '../models/Orbit.svelte';
  import Waves from '../models/Waves.svelte';

  import Particles from '../models/Particles.svelte';
  import Lever from '../models/Lever.svelte';
  import Angle from '../models/Angle.svelte';
  import WaterCycle from '../models/WaterCycle.svelte';
  import Cell from '../models/Cell.svelte';

  const registry = { circuit: Circuit, fractions: Fractions, process: Process, orbit: Orbit,
    waves: Waves, particles: Particles, lever: Lever, water_cycle: WaterCycle, angle: Angle, cell: Cell };
  export let block: RichBlock;
  export let cs: boolean;
  let reset = 0;
  $: parameters = block.parameters as Record<string, unknown>;
  $: name = parameters?.name as keyof typeof registry;
</script>

<section class="native-model" data-rich-block-type="model" aria-label={String(block.title)}>
  <header><h3>{block.title}</h3>
    <div class="controls"><Button variant="link" onclick={() => reset++}>{cs ? 'Začít znovu' : 'Reset'}</Button></div>
  </header>
  {#if block.version === 1 && Object.hasOwn(registry, name)}
    {#if block.description}<p>{block.description}</p>{/if}
    {#if block.change_description}<p>{block.change_description}</p>{/if}
    {#key reset}
      <svelte:component this={registry[name]} {parameters} {cs} />
    {/key}
  {:else}
    <p role="status">{cs ? 'Neznámá verze modelu.' : 'Unsupported model version.'}</p>
  {/if}
</section>

<style>
  .native-model { display:grid; grid-template-columns:minmax(0,1fr); gap:1rem; overflow-wrap:anywhere; container-type:inline-size;
    --ink:var(--rich-accent); --wash:color-mix(in srgb,var(--ink) 13%,var(--rich-surface)); }
  header { display:flex; align-items:center; justify-content:space-between; gap:1rem; }
  header h3 { margin:0; }
  .native-model :global(button), .native-model :global(label) { min-height:44px; min-width:44px; }
  .native-model :global(input) { accent-color:var(--ink); cursor:pointer; }
  .native-model :global(input[type=range]) { height:44px; width:100%; min-width:0; margin:0; }
  .native-model :global(.sliders) { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:1rem; font-variant-numeric:tabular-nums; }
  .native-model :global(svg) { display:block; width:100%; max-width:26rem; margin:auto; }
  .native-model :global(.controls) { display:flex; flex-wrap:wrap; gap:.75rem; align-items:center; }
  .native-model :global(.sliders label) { display:grid; gap:.25rem; grid-template-rows:1fr auto; }
  .native-model :global(.sliders .measure) { white-space:nowrap; }
  .native-model :global(.controls label) { display:inline-flex; align-items:center; gap:.4rem; cursor:pointer; }
  @media print {
    .native-model { break-inside:avoid; }
    .native-model :global(.controls), .native-model :global(.sliders) { display:none; }
  }
</style>
