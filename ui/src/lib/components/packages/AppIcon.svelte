<script lang="ts">
  import ProjectGlyph from '$lib/components/projects/ProjectGlyph.svelte';
  import { accentClass, packageIconId } from '$lib/packages';
  import type { PackageAppInfo } from '$lib/types/api';

  /** `src` is a store icon; without it, the app's glyph on its accent. */
  let { app = null, src = null, label = '', class: className = 'h-10 w-10' }: {
    app?: PackageAppInfo | null; src?: string | null; label?: string; class?: string;
  } = $props();
  let failed = $state(false);
</script>

<span class={`inline-flex shrink-0 items-center justify-center overflow-hidden rounded-[22%] ${src && !failed ? 'bg-inset' : accentClass(app?.accent)} ${className}`}
  role={label ? 'img' : undefined} aria-label={label || undefined} aria-hidden={label ? undefined : 'true'}>
  {#if src && !failed}
    <img {src} alt="" class="h-full w-full object-cover" loading="lazy" decoding="async" onerror={() => { failed = true; }} />
  {:else}
    <ProjectGlyph icon={packageIconId(app?.icon)} class="h-[55%] w-[55%]" />
  {/if}
</span>
