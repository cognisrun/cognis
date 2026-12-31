<script lang="ts">
  import Globe from 'lucide-svelte/icons/globe';

  /** Another instance next to a name that comes from there. The name is somebody's own words, the instance is not. */
  let { instance, class: className = '' }: { instance: string; class?: string } = $props();
</script>

<span class={`inline-flex min-w-0 items-start gap-1 text-xs font-medium text-secondary ${className}`} data-testid="project-instance">
  <Globe size={12} class="mt-0.5 shrink-0" aria-hidden="true" />
  <span class="sr-only">on the instance </span>
  <span class="min-w-0 [overflow-wrap:anywhere]">{instance}</span>
</span>
