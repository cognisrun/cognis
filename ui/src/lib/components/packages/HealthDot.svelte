<script lang="ts">
  import { packageHealthPresentation } from '$lib/status';
  import type { PackageHealthStatus } from '$lib/types/api';

  /** A dot that carries its meaning as text for assistive technology. */
  let { status, class: className = '' }: { status: PackageHealthStatus | null | undefined; class?: string } = $props();
  const shown = $derived(packageHealthPresentation(status));
</script>

<span class={`inline-block h-2.5 w-2.5 shrink-0 rounded-full ring-2 ring-surface ${shown.fillClass} ${className}`} data-health={status ?? 'unknown'} role="img" aria-label={`Health: ${shown.label}`}></span>
