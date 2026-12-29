<script lang="ts">
  import type { MCPValueIssueResponse } from '$lib/types/api';

  /** Why an MCP server does not run, or runs with an older value, on some of its executors. */
  let { issues }: { issues: MCPValueIssueResponse[] } = $props();

  function subject(field: string): string {
    if (field === 'auth_config.credential_ref') return 'Token';
    if (field === 'auth_config.client_secret_ref') return 'Client secret';
    return field.replace(/^(env|headers)\./, '');
  }
</script>

{#if issues.length > 0}
  <ul class="space-y-2" aria-label="Problems with stored values" data-testid="mcp-value-issues">
    {#each issues as issue}
      <li class="rounded-2xl border px-4 py-3 text-sm {issue.severity === 'error' ? 'border-danger-border bg-danger-subtle' : 'border-warning-border bg-warning-subtle'}">
        <p class="font-medium text-foreground">
          {issue.severity === 'error' ? 'Not running' : 'Running with an older value'} on {issue.executor_name}{issue.field === 'values' ? '' : ` · ${subject(issue.field)}`}
        </p>
        <p class="mt-0.5 break-words text-secondary">{issue.message}</p>
      </li>
    {/each}
  </ul>
{/if}
