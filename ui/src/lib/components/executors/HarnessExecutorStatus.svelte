<script lang="ts">
  /** Whether each selected executor can run Claude Code or Codex, and what to do if not. */
  import Button from '$lib/components/ui/Button.svelte';
  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import { harnessReport, harnessStatus } from '$lib/harness-providers';
  import type { ExecutorConfig, HarnessKind } from '$lib/types/api';

  let { executors, harness, sharedProvider = false, retrying = false, onretry = null }: {
    executors: ExecutorConfig[];
    harness: HarnessKind;
    sharedProvider?: boolean;
    retrying?: boolean;
    /** Null when nothing can be installed yet, for example before the provider is saved. */
    onretry?: (() => void) | null;
  } = $props();
</script>

<ul class="divide-y divide-separator rounded-xl border border-separator bg-canvas/60" aria-label="Selected executors" aria-live="polite">
  {#each executors as executor (executor.executor_id)}
    {@const report = harnessReport(executor, harness, sharedProvider)}
    <li class="space-y-1.5 px-3 py-3" data-testid={`harness-executor-${executor.executor_id}`}>
      <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="min-w-0 truncate text-sm font-medium text-foreground">{executor.name}</span>
        {#if report}<StatusBadge status={report.state} presentation={harnessStatus(report)} />{/if}
      </div>
      {#if report && report.state !== 'ready'}
        <p class="text-sm text-secondary">{report.message}</p>
        {#if report.can_retry && onretry}
          <Button size="sm" variant="secondary" disabled={retrying} onclick={onretry}>{report.state === 'install_failed' ? 'Try again' : 'Install now'}</Button>
        {/if}
      {/if}
    </li>
  {:else}
    <li class="px-3 py-3 text-sm text-secondary">No executor has these labels.</li>
  {/each}
</ul>
