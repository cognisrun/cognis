<script lang="ts">
  import Badge from '$lib/components/ui/Badge.svelte';
  import type { Copy, Evidence } from './genealogy';

  let { evidence, copy }: { evidence: Evidence; copy: Copy } = $props();
  const TONES: Record<Evidence, string> = {
    documented: 'tone-success', probable: 'tone-warning', family: 'tone-info', other_tree: 'tone-neutral', unknown: 'muted',
  };
</script>

<Badge class={`evidence-chip ${TONES[evidence]}`}>{copy.evidence[evidence]}</Badge>

<style>
  /* The profile sheet is portalled out of the document, where only the app tokens exist. */
  :global(.evidence-chip.primitive-badge) {
    display: inline-block; align-self: flex-start; width: fit-content; max-width: 100%; overflow: hidden;
    padding: 0 .4rem; white-space: nowrap; text-overflow: ellipsis;
    vertical-align: middle; font-size: .6875rem; font-weight: var(--rich-fw-medium, 500); line-height: 1rem;
  }
  :global(.evidence-chip.tone-success.primitive-badge) {
    border-color: var(--rich-tone-success-border, rgb(var(--color-success-border) / var(--alpha-success-border, 1)));
    background: var(--rich-tone-success-bg, rgb(var(--color-success-subtle) / var(--alpha-success-subtle, 1)));
    color: var(--rich-tone-success-fg, rgb(var(--color-success)));
  }
  :global(.evidence-chip.tone-warning.primitive-badge) {
    border-color: var(--rich-tone-warning-border, rgb(var(--color-warning-border) / var(--alpha-warning-border, 1)));
    background: var(--rich-tone-warning-bg, rgb(var(--color-warning-subtle) / var(--alpha-warning-subtle, 1)));
    color: var(--rich-tone-warning-fg, rgb(var(--color-warning)));
  }
  :global(.evidence-chip.tone-info.primitive-badge) {
    border-color: var(--rich-tone-info-border, rgb(var(--color-info-border) / var(--alpha-info-border, 1)));
    background: var(--rich-tone-info-bg, rgb(var(--color-info-subtle) / var(--alpha-info-subtle, 1)));
    color: var(--rich-tone-info-fg, rgb(var(--color-info)));
  }
  :global(.evidence-chip.tone-neutral.primitive-badge) {
    border-color: var(--rich-tone-neutral-border, rgb(var(--color-separator)));
    background: var(--rich-tone-neutral-bg, rgb(var(--color-inset)));
    color: var(--rich-tone-neutral-fg, rgb(var(--color-secondary)));
  }
  :global(.evidence-chip.muted.primitive-badge) {
    border-color: var(--rich-line, rgb(var(--color-separator)));
    background: transparent;
    color: var(--rich-muted, rgb(var(--color-muted)));
  }
</style>
