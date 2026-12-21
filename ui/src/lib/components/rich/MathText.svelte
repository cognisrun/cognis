<script lang="ts">
  import { escapeText, loadMath, prose } from './math';
  let { text, enabled, cs }: {text:string; enabled?:boolean; cs:boolean} = $props();
  let status = $state('pending');
  $effect(() => {
    if (enabled) loadMath().then(() => status = 'ready', () => status = 'failed');
  });
</script>
{#if enabled}{@html prose(text, escapeText, cs, status === 'failed')}{:else}{text}{/if}
