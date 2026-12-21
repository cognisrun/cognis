<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  import Panel from '$lib/components/ui/Panel.svelte';
  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import { healthActions, safeText } from '$lib/packages';
  import { packageHealthPresentation } from '$lib/status';
  import type { PackageHealth } from '$lib/types/api';

  /** An app's health: its issues, each with what to do next, and a way to look again. */
  let { health, canChange, canOpenSchedules = true, checking = false, error = '', onCheck, onPlanAgain, onApprove }: {
    onApprove?: () => void;
    health: PackageHealth; canChange: boolean; canOpenSchedules?: boolean; checking?: boolean; error?: string; onCheck: () => void; onPlanAgain: () => void;
  } = $props();
</script>

<Panel title="Health">
  {#snippet actions()}
    <StatusBadge status={health.status} presentation={packageHealthPresentation(health.status)} />
    <Button variant="secondary" size="sm" disabled={checking} onclick={onCheck}>{checking ? 'Checking…' : 'Check again'}</Button>
  {/snippet}
  <div data-testid="health-card" aria-live="polite">
    {#if error}<p class="mb-3 text-sm text-danger" role="alert">{error}</p>{/if}
    {#if health.issues.length}
      {@const approval = health.issues.find((issue) => issue.code === 'needs_owner_approval')}
      <ul class="divide-y divide-separator" aria-label="Health issues">
        {#each health.issues.filter((item) => item.code !== 'needs_owner_approval' || item === approval) as issue, index (`${issue.code}:${issue.resource_key ?? index}`)}
          <li class="flex min-w-0 flex-wrap items-start justify-between gap-x-4 gap-y-2 py-3 first:pt-0 last:pb-0" data-testid="health-issue">
            <div class="flex min-w-0 flex-1 flex-col items-start gap-0.5 sm:flex-row sm:gap-2">
              <!-- The severity is written out, so it never depends on colour alone. -->
              {#key issue.severity}
                {@const shown = packageHealthPresentation(issue.severity)}
                <span class={`inline-flex shrink-0 sm:mt-0.5 sm:w-[4.5rem] items-center gap-1 text-xs font-medium ${shown.textClass}`} data-testid="health-severity"><span aria-hidden="true">{shown.icon}</span>{shown.label}</span>
              {/key}
              <div class="min-w-0">
                <p class="text-sm font-medium text-foreground [overflow-wrap:anywhere]">{issue.title}</p>
                <p class="text-sm text-secondary [overflow-wrap:anywhere]">{safeText(issue.message, 600)}</p>
              </div>
            </div>
            <div class="flex flex-wrap items-center gap-2">
              {#if issue === approval && canChange && onApprove}
                <Button size="sm" onclick={onApprove}>Approve</Button>
              {/if}
              {#each healthActions(issue, canChange, canOpenSchedules && issue !== approval) as action (action.label)}
                {#if action.kind === 'link'}
                  <a href={action.href} class="text-sm font-medium text-accent hover:underline">{action.label}</a>
                {:else}
                  <Button variant="secondary" size="sm" onclick={onPlanAgain}>{action.label}</Button>
                {/if}
              {/each}
            </div>
          </li>
        {/each}
      </ul>
    {:else}
      <p class="text-sm text-secondary">No problems found.</p>
    {/if}
  </div>
</Panel>
