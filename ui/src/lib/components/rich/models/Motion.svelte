<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  export let cs: boolean;
  export let rate: number;
  let phase = 0;
  let paused = false;
  let reduced = false;
  let visible = false;
  function observe(node: HTMLElement) {
    const preference = matchMedia('(prefers-reduced-motion: reduce)');
    const update = () => reduced = preference.matches;
    update();
    preference.addEventListener('change', update);
    const observer = new IntersectionObserver(([entry]) => visible = entry.isIntersecting);
    observer.observe(node);
    return { destroy() {
      observer.disconnect();
      preference.removeEventListener('change', update);
    }};
  }
  function animate(_node: HTMLElement) {
    let last = performance.now();
    let id = requestAnimationFrame(frame);
    function frame(now: number) {
      phase = (phase + Math.max(0, Math.min(now - last, 80)) * rate / 1000) % 1;
      last = now;
      id = requestAnimationFrame(frame);
    }
    return { destroy: () => cancelAnimationFrame(id) };
  }
</script>

<div use:observe>
  {#if visible && !paused && !reduced}<span use:animate></span>{/if}
  <slot {phase}/>
</div>
<div class="controls">
  {#if !reduced}
    <Button variant="secondary" onclick={() => paused = !paused}>
      {paused ? (cs ? 'Pokračovat' : 'Resume') : (cs ? 'Pozastavit' : 'Pause')}
    </Button>
  {/if}
  <Button variant="secondary" onclick={() => { paused = true; phase = (phase + .125) % 1; }}>
    {cs ? 'O krok dál' : 'Step forward'}
  </Button>
</div>
