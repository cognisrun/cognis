<script lang="ts">
  /**
   * What an agent wants to do, for the person who decides: why (the human summary), what it touches
   * and how risky it is. The tool name, scope fields, the raw payload and anything in `details` (IDs,
   * session) are internals and stay behind one Details disclosure.
   */
  import type { Snippet } from 'svelte';
  import { displayToolName } from '$lib/tools-display';

  let {
    toolName,
    argumentsDisplay,
    reasoning = null,
    risk = null,
    tone = 'sky',
    details,
  }: {
    toolName: string | null | undefined;
    argumentsDisplay: Record<string, unknown> | null | undefined;
    reasoning?: string | null;
    risk?: string | null;
    tone?: 'sky' | 'emerald';
    /** More internals shown inside the Details disclosure. */
    details?: Snippet;
  } = $props();

  const rawPayload = $derived(
    argumentsDisplay ? JSON.stringify(argumentsDisplay, null, 2) : null
  );
  const primary = $derived.by(() => {
    if (!argumentsDisplay) return null;
    for (const key of ['action', 'command', 'url', 'path', 'file_path', 'query', 'script', 'description']) {
      const value = argumentsDisplay[key];
      if (typeof value === 'string' && value.trim()) return { key, value };
    }
    return null;
  });
  const accent = $derived(tone === 'emerald' ? 'text-success' : 'text-info');
  const scopeDetails = $derived(
    Object.entries(argumentsDisplay ?? {}).filter(([key, value]) =>
      ['agent_id', 'session_id', 'page_size', 'max_results', 'include_headers', 'operation', 'target'].includes(key)
      && (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean')
    )
  );
</script>

<div class="mt-2 space-y-2 text-sm">
  {#if reasoning}
    <p class="request-prose text-foreground">{reasoning}</p>
  {/if}
  <!-- Without a human summary the target says what happens, in three lines at most; the whole of
       it (a command, a script) stays in the raw payload under Details. -->
  {#if primary && !reasoning}
    <pre class="line-clamp-3 rounded-xl bg-inset px-3 py-2 text-xs leading-5 text-foreground whitespace-pre-wrap break-words">{primary.value}</pre>
  {/if}
  {#if risk}
    <span class={`inline-flex rounded-full border border-current/25 px-2 py-0.5 text-xs font-medium ${accent}`}>{risk} risk</span>
  {/if}
  <details class="text-xs text-secondary" data-testid="tool-invocation-details">
    <summary class="cursor-pointer py-1 font-medium">Details</summary>
    <dl class="mt-1 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
      <dt class="opacity-70">tool</dt>
      <dd class="break-words font-mono">{displayToolName(toolName ?? 'escalated action')}</dd>
      {#each scopeDetails as [key, value]}
        <dt class="opacity-70">{key.replaceAll('_', ' ')}</dt>
        <dd class="break-words">{String(value)}</dd>
      {/each}
    </dl>
    {#if details}{@render details()}{/if}
    {#if rawPayload}
      <p class="mt-2 font-medium opacity-80">Raw payload</p>
      <pre class="mt-1 overflow-x-auto rounded-xl bg-inset px-3 py-2 leading-5 text-foreground whitespace-pre-wrap break-words">{rawPayload}</pre>
    {/if}
  </details>
</div>
