<script lang="ts">
  import Button from '$lib/components/ui/Button.svelte';
  import type { GateDraft } from '$lib/types/api';

  // Shows a gate's draft; "Edit draft" swaps in a textarea. `onchange` reports the
  // edited text, or null when it equals the draft. Key this component by
  // `draft.sha256` so an edit never carries over to another draft.
  let {
    draft,
    disabled = false,
    compact = false,
    labels = { draft: 'Draft', edit: 'Edit draft', edited: 'Edited', restore: 'Restore original' },
    onchange,
  } = $props<{
    draft: GateDraft;
    disabled?: boolean;
    compact?: boolean;
    labels?: { draft: string; edit: string; edited: string; restore: string };
    onchange: (text: string | null) => void;
  }>();

  let text = $state<string | null>(null);
  const changed = $derived(text !== null && text !== draft.text);

  function update(value: string): void {
    text = value;
    onchange(value === draft.text ? null : value);
  }
</script>

<div class="space-y-2" data-testid="gate-draft">
  <div class="flex flex-wrap items-center gap-2">
    <p class="text-xs font-semibold uppercase tracking-[0.18em] text-muted">{labels.draft}</p>
    {#if changed}<span class="text-xs text-warning">{labels.edited}</span>{/if}
    {#if draft.editable && text === null}
      <Button size="sm" variant="secondary" {disabled} onclick={() => { text = draft.text; }}>{labels.edit}</Button>
    {/if}
    {#if changed}
      <Button size="sm" variant="ghost" {disabled} onclick={() => update(draft.text)}>{labels.restore}</Button>
    {/if}
  </div>
  {#if text !== null}
    <textarea
      value={text}
      aria-label={labels.draft}
      {disabled}
      oninput={(event) => update(event.currentTarget.value)}
      class={`w-full rounded-xl border border-control-border bg-canvas/80 px-3 py-2 text-sm ${compact ? 'min-h-32' : 'min-h-48'}`}
    ></textarea>
  {:else}
    <p class="max-h-80 overflow-y-auto whitespace-pre-wrap break-words rounded-xl border border-separator bg-inset px-3 py-3 text-sm text-foreground">{draft.text}</p>
  {/if}
</div>
