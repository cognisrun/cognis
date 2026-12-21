<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  export let parameters: Record<string, unknown>;
  export let cs: boolean;
  const steps = parameters.steps as {label: string; explanation: string}[];
  let index = 0;
</script>

<ol>
  {#each steps as step, i}
    <li class:active={index===i}>
      <Button variant="link" aria-current={index===i ? 'step' : undefined} onclick={() => index=i}>
        <span class="node">{i+1}<span class="sr-only">.</span></span> {step.label}
      </Button>
      <p>{step.explanation}</p>
    </li>
  {/each}
</ol>
<div role="status" aria-atomic="true">
  <strong>{index+1}/{steps.length} · {steps[index].label}</strong>
  <p>{steps[index].explanation}</p>
</div>
<div class="controls">
  <Button disabled={!index} onclick={() => index--}>{cs ? 'Zpět' : 'Back'}</Button>
  <Button disabled={index === steps.length-1} onclick={() => index++}>{cs ? 'Další' : 'Next'}</Button>
</div>
<style>
  ol { list-style:none; margin:0; padding:0; display:flex; flex-direction:column; gap:1rem; }
  li { flex:1; position:relative; min-width:0; }
  li:not(:last-child)::after { content:''; position:absolute; top:50%; left:21px; height:calc(50% + 1rem + 22px); width:2px; background:var(--ink); pointer-events:none; }
  li :global(button) { width:100%; height:auto; white-space:normal; justify-content:flex-start; padding:0; gap:.75rem; text-align:left; color:inherit; }
  .node { display:grid; place-items:center; width:44px; height:44px; flex:none; border-radius:50%; background:var(--wash); z-index:1; font-weight:bold; }
  .active .node { background:var(--ink); color:var(--rich-surface); box-shadow:0 0 0 5px var(--wash); }
  .active :global(button) { font-weight:700; }
  [role=status] { padding:1rem; background:var(--wash); border-inline-start:4px solid var(--ink); }
  [role=status] p { margin:.5rem 0 0; }
  li p { display:none; }
  @container (min-width: 520px) {
    ol { flex-direction:row; }
    li :global(button) { flex-direction:column; text-align:center; }
    li:not(:last-child)::after { top:21px; left:50%; width:calc(100% + 1rem); height:2px; }
  }
  @media print { li p { display:block; } [role=status] { display:none; } }
</style>
