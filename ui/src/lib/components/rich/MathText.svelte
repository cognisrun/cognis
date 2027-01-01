<script lang="ts">
  import { escapeText, loadMath, mathState, prose } from './math';
  let { text, enabled, cs }: {text:string; enabled?:boolean; cs:boolean} = $props();
  $effect(() => {
    if (enabled) loadMath().catch(() => undefined);
  });
  // Once the engine settles, formulas are typeset or shown as their source.
  const settled = $derived($mathState === 'ready' || $mathState === 'failed');
</script>
{#if enabled && settled}{@html prose(text, escapeText, cs)}{:else}{text}{/if}
