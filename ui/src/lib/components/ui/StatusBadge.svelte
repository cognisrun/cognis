<script lang="ts">
  import Badge from './Badge.svelte';
  import { statusPresentation, type StatusPresentation } from '$lib/status';
  let { status, presentation: override = null, class: className = '' }: {
    status: string; presentation?: StatusPresentation | null; class?: string;
  } = $props();
  const presentation = $derived(override ?? statusPresentation(status));
</script>
<Badge class={`${presentation.className} ${className}`}><span aria-hidden="true" class="mr-1">{presentation.icon}</span>{presentation.label}</Badge>
