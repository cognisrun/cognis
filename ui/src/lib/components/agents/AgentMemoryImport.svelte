<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  import { api, asApiError } from '$lib/api/client';
  import type { AgentMemoryImportResult, MemoryImportBackend } from '$lib/types/api';

  // Copies the person's memories with this agent from its other backend into the saved one.
  let { agentId, backend, installed, disabled = false }: {
    agentId: string;
    /** The agent's saved memory backend, the target of an import. */
    backend: string;
    installed: string[];
    disabled?: boolean;
  } = $props();

  const NAMES: Record<MemoryImportBackend, string> = { mnemory: 'Mnemory', notes: 'Notes' };
  const source = $derived<MemoryImportBackend | null>(
    backend === 'notes' && installed.includes('mnemory') ? 'mnemory'
      : backend === 'mnemory' && installed.includes('notes') ? 'notes'
        : null
  );
  let busy = $state(false);
  let result = $state<AgentMemoryImportResult | null>(null);
  let error = $state('');

  function plural(count: number, one: string, many: string): string {
    return `${count} ${count === 1 ? one : many}`;
  }

  const summary = $derived.by(() => {
    if (!result) return '';
    const parts = [result.copied ? `Copied ${plural(result.copied, 'memory', 'memories')}.` : 'Nothing new to copy.'];
    if (result.already_copied) parts.push(`${plural(result.already_copied, 'memory was', 'memories were')} copied before.`);
    const overBudget = result.skipped.over_budget ?? 0;
    if (overBudget) parts.push(`${plural(overBudget, 'memory does', 'memories do')} not fit; the agent consolidates its notes and you can import again.`);
    const agentNotes = result.skipped.agent_notes ?? 0;
    if (agentNotes) parts.push(`${plural(agentNotes, 'note', 'notes')} the agent wrote for itself stayed in Notes; Mnemory stores only memories about you as written.`);
    return parts.join(' ');
  });

  async function runImport(): Promise<void> {
    if (!source) return;
    busy = true;
    error = '';
    result = null;
    try {
      result = await api.agents.importMemories(agentId, source);
    } catch (caught) {
      error = `Import failed: ${asApiError(caught).message}`;
    } finally {
      busy = false;
    }
  }
</script>

{#if source}
  <div class="mt-4 border-t border-separator pt-4">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="min-w-0">
        <h3 class="text-sm font-medium text-foreground">Import memories</h3>
        <p class="text-xs text-muted">Copy what this agent remembers about you in {NAMES[source]}. Running it again copies only what is new.</p>
      </div>
      <Button variant="secondary" onclick={() => void runImport()} disabled={disabled || busy}>
        {busy ? 'Importing…' : `Import from ${NAMES[source]}`}
      </Button>
    </div>
    {#if summary}<p role="status" class="mt-3 text-xs text-muted">{summary}</p>{/if}
    {#if error}<p role="alert" class="mt-3 text-xs text-danger">{error}</p>{/if}
  </div>
{/if}
