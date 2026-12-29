<script lang="ts">
  /**
   * What a person sees when they tap a document button (or a Needs you row) whose action did not
   * succeed: one small surface, a bottom sheet on a phone and a dialog on a wide screen. It says what
   * happened in a sentence and offers what to do: try again and, out of the way, the technical details of
   * the run. A refusal (the document's own check) only shows the author's message, with a way to try
   * again. `agentAction` takes a real failure to the document's agent (`AgentFixActions`).
   */
  import type { Snippet } from 'svelte';

  import Button from '$lib/components/ui/Button.svelte';
  import BlockingDialog from '$lib/components/ui/BlockingDialog.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { isCompactViewport } from '$lib/stores/viewport';

  let {
    kind, label, message = null, when = null, changed = false, czech = false, canInspect = false,
    busy = false, question = '', portalTarget, agentAction, choices, onClose, onTry, onEdit, onRefresh, onTechnical,
  }: {
    kind: 'refusal' | 'failure';
    label: string;
    /** The author's message (a refusal), or the human reason of a failure when there is one. */
    message?: string | null;
    /** The day it happened, as a short date. */
    when?: string | null;
    /** The run met a newer revision of the document: refreshing comes before trying again. */
    changed?: boolean;
    czech?: boolean;
    /** Whether the person may look at the run's log. */
    canInspect?: boolean;
    busy?: boolean;
    /** Asked before a repeat that may do something twice; Try again then means yes. */
    question?: string;
    portalTarget?: HTMLElement;
    onClose: () => void;
    onTry?: () => void;
    /** Opens the form with what the person entered; absent when there is nothing to change. */
    onEdit?: () => void;
    onRefresh?: () => void;
    /** The detail's slot for an agent action on a real failure; nothing is shown when it is not given. */
    agentAction?: Snippet;
    /** Replaces the buttons: a detail opened from a link brings its own (`ActionRunActions`). */
    choices?: Snippet;
    onTechnical?: () => void;
  } = $props();

  const sentence = $derived(changed ? (czech ? 'Dokument se změnil.' : 'The document changed.') : message
    ?? (czech ? 'Při spuštění se něco pokazilo.' : 'Something went wrong while running this.'));
  const dated = $derived(when ? `${czech ? 'Nepovedlo se' : "Didn't go through"} (${when})` : '');
</script>

{#snippet titleRow()}
  <h2 class="text-lg font-semibold" data-testid="action-detail-title">{label}</h2>
{/snippet}
{#snippet body()}
  <div class="flex flex-col gap-3" data-testid="action-detail" data-kind={kind}>
    {#if sentence}<p class="text-sm text-strong" data-testid="action-detail-message">{sentence}</p>{/if}
    {#if dated && kind === 'failure'}<p class="text-xs text-muted" data-testid="action-detail-date">{dated}</p>{/if}
    {#if question}<p class="text-sm text-strong" role="alert">{question}</p>{/if}
    {#if choices}{@render choices()}{:else}
    <div class="flex flex-wrap items-center gap-2">
      {#if kind === 'failure' && changed && onRefresh}
        <Button size="sm" disabled={busy} onclick={onRefresh}>{czech ? 'Obnovit' : 'Refresh'}</Button>
      {/if}
      {#if kind === 'failure'}{@render agentAction?.()}{/if}
      <Button size="sm" variant="secondary" disabled={busy} onclick={onTry}>{question ? (czech ? 'Spustit znovu' : 'Run it again') : (czech ? 'Zkusit znovu' : 'Try again')}</Button>
      {#if onEdit}<Button size="sm" variant="ghost" disabled={busy} onclick={onEdit}>{czech ? 'Upravit údaje' : 'Change what I entered'}</Button>{/if}
    </div>
    {/if}
    {#if kind === 'failure' && !changed && canInspect && onTechnical}
      <Button class="self-start text-xs text-muted" variant="ghost" size="inline" aria-haspopup="dialog" onclick={onTechnical}>
        {czech ? 'Technické podrobnosti' : 'Technical details'}
      </Button>
    {/if}
  </div>
{/snippet}

{#if $isCompactViewport}
  <Sheet open {label} {portalTarget} {onClose}>
    {#snippet header()}{@render titleRow()}{/snippet}
    {#snippet children()}{@render body()}{/snippet}
  </Sheet>
{:else}
  <BlockingDialog {label} {portalTarget} {onClose}>
    {#snippet header()}{@render titleRow()}{/snippet}
    {#snippet children()}{@render body()}{/snippet}
  </BlockingDialog>
{/if}
