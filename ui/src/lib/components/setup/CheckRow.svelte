<script lang="ts">
  import type { Snippet } from 'svelte';
  import type { CheckTone } from '$lib/setup';

  let { title, detail = '', tone, status, action }: {
    title: string; detail?: string; tone: CheckTone; status: string; action?: Snippet;
  } = $props();
  const DOT: Record<CheckTone, string> = {
    success: 'bg-success', danger: 'bg-danger', warning: 'bg-warning', neutral: 'bg-muted', running: 'bg-info animate-pulse motion-reduce:animate-none',
  };
</script>

<li class="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3">
  <div class="min-w-0 flex-1">
    <p class="break-words text-sm text-foreground">{title}</p>
    {#if detail}<p class="break-words text-xs text-muted">{detail}</p>{/if}
  </div>
  <p class="flex items-center gap-1.5 text-xs {tone === 'danger' ? 'text-danger' : 'text-secondary'}">
    <span class="h-2 w-2 shrink-0 rounded-full {DOT[tone]}" aria-hidden="true"></span>{status}
  </p>
  {@render action?.()}
</li>
