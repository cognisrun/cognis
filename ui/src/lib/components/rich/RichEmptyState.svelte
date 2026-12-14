<script lang="ts">
  // What a block shows instead of nothing: an accent icon tile, one sentence and, when the
  // document declares one, a button that runs an action. The document may word it with
  // `empty: {title, body, run}`; without it a short neutral line stands in.
  import Inbox from 'lucide-svelte/icons/inbox';
  import RichIconTile from './RichIconTile.svelte';
  import { getActionsContext } from './actions';

  type Empty = { title?: string; body?: string; run?: string };
  let { empty = null, fallback = 'Nothing here yet' }: { empty?: unknown; fallback?: string } = $props();

  const actionState = getActionsContext()?.state;
  const declared = $derived(empty && typeof empty === 'object' && !Array.isArray(empty) ? empty as Empty : {});
  const title = $derived(typeof declared.title === 'string' && declared.title.trim() ? declared.title : '');
  const body = $derived(typeof declared.body === 'string' ? declared.body : '');
  const run = $derived(typeof declared.run === 'string' ? declared.run : '');
</script>

<div class="rich-empty-state" role="status" data-rich-empty>
  <RichIconTile tone="accent"><Inbox size={22} strokeWidth={2} /></RichIconTile>
  <div class="text">
    <strong>{title || (body ? '' : fallback)}</strong>
    {#if body}<p>{body}</p>{/if}
  </div>
  {#if run && $actionState?.interactive}
    {#await import('./ActionControl.svelte') then module}
      <module.default name={run} launcher />
    {/await}
  {/if}
</div>

<style>
  .rich-empty-state {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--rich-space-3) var(--rich-space-4);
    padding: var(--rich-space-4);
    border-radius: calc(var(--rich-radius-lg) + .375rem);
    background: var(--rich-surface-raised);
    box-shadow: 0 0 0 1px var(--rich-line), 0 1px 3px var(--rich-shadow);
  }
  .text { flex: 1 1 14rem; min-width: 0; }
  strong { display: block; color: var(--rich-text); font-weight: var(--rich-fw-semibold); }
  strong:empty { display: none; }
  p { margin: .125rem 0 0; color: var(--rich-muted); font-size: var(--rich-fs-sm-plus); }
</style>
