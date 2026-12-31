<script lang="ts">
  /** How an executor installs and runs Claude Code and Codex for providers that select it. */
  import Input from '$lib/components/ui/Input.svelte';
  import type { ExecutorConfig, ExecutorHarnessRuntimeConfig } from '$lib/types/api';

  let { executor, onchange }: {
    executor: ExecutorConfig;
    onchange: (config: ExecutorHarnessRuntimeConfig) => void;
  } = $props();
  const config = $derived(executor.config?.harness_runtime ?? {});

  function number(name: 'max_sessions' | 'idle_seconds', raw: string): void {
    const value = parseInt(raw, 10);
    if (!isNaN(value)) onchange({ ...config, [name]: value });
  }
  function path(name: 'claude_code_path' | 'codex_path', raw: string): void {
    onchange({ ...config, [name]: raw.trim() || null });
  }
</script>

<details class="group">
  <summary class="cursor-pointer select-none text-xs uppercase tracking-wider text-muted hover:text-secondary">
    Claude Code and Codex
    <span class="ml-1 text-quiet">{config.auto_install === false ? '(automatic installation off)' : '(automatic installation)'}</span>
  </summary>
  <div class="mt-3 space-y-3 pl-1">
    <label class="flex items-center gap-2 text-sm text-secondary">
      <input type="checkbox" checked={config.auto_install !== false}
        class="rounded border-control-border bg-raised text-success focus:ring-success/30"
        onchange={(event) => onchange({ ...config, auto_install: event.currentTarget.checked })} />
      Install automatically when a provider needs it
    </label>
    <div class="grid gap-3 md:grid-cols-2">
      <label class="space-y-1 text-sm text-secondary">
        <span class="text-xs text-muted">Path of an existing Claude Code (optional)</span>
        <Input value={config.claude_code_path ?? ''} placeholder="/usr/local/bin/claude" onchange={(event) => path('claude_code_path', event.currentTarget.value)} />
      </label>
      <label class="space-y-1 text-sm text-secondary">
        <span class="text-xs text-muted">Path of an existing Codex (optional)</span>
        <Input value={config.codex_path ?? ''} placeholder="/usr/local/bin/codex" onchange={(event) => path('codex_path', event.currentTarget.value)} />
      </label>
      <label class="space-y-1 text-sm text-secondary">
        <span class="text-xs text-muted">Sessions at the same time</span>
        <Input value={config.max_sessions ?? 8} type="number" min="1" max="256" onchange={(event) => number('max_sessions', event.currentTarget.value)} />
      </label>
      <label class="space-y-1 text-sm text-secondary">
        <span class="text-xs text-muted">Close an idle session after (seconds)</span>
        <Input value={config.idle_seconds ?? 600} type="number" min="30" max="86400" onchange={(event) => number('idle_seconds', event.currentTarget.value)} />
      </label>
    </div>
  </div>
</details>
