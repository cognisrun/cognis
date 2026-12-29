<script lang="ts">
  /**
   * `work_list`: the live work this document (or its app) started, grouped by state, as work
   * rows with their inline answers. It reads the shared `workItems` store for the document's
   * work origin, which only the owner gets; anyone else, and every export, sees nothing.
   */
  import { readable } from 'svelte/store';
  import WorkItemCard from '$lib/components/work/WorkItemCard.svelte';
  import { rowAnchorKey, workAnchorVerb, workCopy, workStatus, type WorkLanguage } from '$lib/components/work/work-item-view';
  import { pageFilterScope } from '$lib/items/page-filter';
  import { workCardOf } from '$lib/items/work-card';
  import { workAgents, workClock, workItemsFor, type ShownWorkItem } from '$lib/stores/workItems';
  import RichEmptyState from '../RichEmptyState.svelte';
  import { getActionsContext } from '../actions';
  import { getRichViewerContext } from '../viewer-context';
  import { timeZone } from '$lib/rich-chart-time';
  import type { RichBlock } from '$lib/rich-deliverable';

  let { block }: { block: RichBlock } = $props();
  const actionState = getActionsContext()?.state;
  const viewer = getRichViewerContext();
  const language: WorkLanguage = viewer?.language() ?? 'en';
  const copy = workCopy(language);
  const zone = timeZone(viewer?.timezone());
  // On a page that also lists finished work, a row opens the card of its item; elsewhere the work itself.
  const { open: openCard } = workCardOf(viewer);

  // Keyed by value: a fresh origin object from a runs reload must not resubscribe.
  const key = $derived($actionState?.workOrigin ? JSON.stringify([$actionState.workOrigin.type, $actionState.workOrigin.id]) : '');
  const source = $derived.by(() => {
    if (!key) return readable<ShownWorkItem[]>([]);
    const [type, id] = JSON.parse(key);
    return workItemsFor({ type, id });
  });
  const limit = $derived(Math.min(50, Math.max(1, Number(block.limit) || 10)));
  const filter = $derived((block.filter && typeof block.filter === 'object' ? block.filter : {}) as { agent?: string; items?: boolean; states?: string[] });
  // The page's search and filters, where the block says which columns its facts stand for.
  const { active } = pageFilterScope();
  const columns = $derived((block.filter_columns ?? null) as Partial<Record<'title' | 'agent' | 'verb' | 'key', string>> | null);
  function passes(item: ShownWorkItem): boolean {
    if (!columns || !$active) return true;
    const facts = { title: item.external?.title ?? item.title, agent: item.agent_id ? $workAgents.get(item.agent_id)?.name ?? item.agent_id : '',
      verb: workAnchorVerb(item.origin?.anchor), key: item.external?.key ?? rowAnchorKey(item.origin?.anchor) };
    return $active.passes(Object.fromEntries(Object.entries(columns).map(([fact, column]) => [column, facts[fact as keyof typeof facts]])));
  }

  const day = (at: number) => new Intl.DateTimeFormat('en-CA', { timeZone: zone }).format(at);
  // The groups are the states the rows say; queued work reads In progress like the rest.
  const says = (item: ShownWorkItem) => workStatus(item, copy, 0).id;
  const GROUPS = [
    { id: 'waiting', label: copy.waiting, has: (item: ShownWorkItem) => ['waiting', 'paused'].includes(says(item)) },
    { id: 'running', label: copy.progress, has: (item: ShownWorkItem) => says(item) === 'progress' },
    { id: 'done', label: language === 'cs' ? 'Dokončeno dnes' : 'Finished today', has: (item: ShownWorkItem, today: string) => item.state === 'done'
      && day(Date.parse(item.last_result?.at ?? item.updated_at) || 0) === today },
    { id: 'failed', label: copy.failed, has: (item: ShownWorkItem) => says(item) === 'failed' },
  ];
  const groups = $derived.by(() => {
    const today = day($workClock);
    const items = $source.filter((item) => (!filter.agent || item.agent_id === filter.agent)
      && (!filter.items || workAnchorVerb(item.origin?.anchor) !== null) && passes(item));
    return GROUPS.filter((group) => !filter.states || filter.states.includes(group.id) || (group.id === 'running' && filter.states.includes('queued'))).map((group) => {
      const members = items.filter((item) => group.has(item, today));
      return { ...group, items: members.slice(0, limit), more: Math.max(0, members.length - limit) };
    }).filter((group) => group.items.length);
  });
  const shown = $derived(!!key && !(block.hide_when_empty === true && !groups.length));
</script>

<!-- Without the owner's work origin there is nothing to show, not even the title; nor
     without any work when the block hides when empty. -->
<section class="rich-work-list" data-rich-block-type="work_list" hidden={!shown}>
  {#if shown}
    {#if block.title}<h4>{block.title}</h4>{/if}
    {#if block.description}<p class="work-list-description">{block.description}</p>{/if}
    {#if !groups.length}
      <RichEmptyState empty={block.empty} fallback={language === 'cs' ? 'Teď tu nic neběží' : 'Nothing is running here'} />
    {/if}
    {#each groups as group (group.id)}
      <div class="work-list-group" data-work-group={group.id}>
        <h5 class="work-list-label">{group.label} <span class="work-list-count">{group.items.length + group.more}</span></h5>
        <ul class="work-list-rows" aria-label={group.label}>
          {#each group.items as item (item.id)}
            <li><WorkItemCard {item} now={$workClock} {language} row agentLabel thread={group.id !== 'failed'} onopen={$openCard && workAnchorVerb(item.origin?.anchor) ? () => $openCard?.(item) : undefined} /></li>
          {/each}
        </ul>
        {#if group.more}<p class="work-list-more">{language === 'cs' ? `a ${group.more} dalších` : `and ${group.more} more`}</p>{/if}
      </div>
    {/each}
  {/if}
</section>

<style>
  .rich-work-list[hidden] { display: none; }
  .rich-work-list { display: flex; flex-direction: column; gap: var(--rich-space-3, .75rem); font-family: var(--rich-font-sans, inherit); color: var(--rich-text); min-width: 0; }
  h4 { margin: 0; }
  .work-list-description, .work-list-more { margin: 0; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm, .875rem); }
  .work-list-more { padding: 0 .75rem; font-size: var(--rich-fs-xs, .75rem); }
  .work-list-group { display: flex; flex-direction: column; gap: var(--rich-space-1, .25rem); }
  .work-list-label {
    display: flex; gap: .375rem; margin: 0; padding: 0 .75rem; color: var(--rich-muted); font-size: var(--rich-fs-xs, .75rem);
    font-weight: var(--rich-fw-semibold, 600); text-transform: uppercase; letter-spacing: .04em;
  }
  .work-list-count { font-variant-numeric: tabular-nums; font-weight: 400; }
  .work-list-rows {
    margin: 0; padding: 0; list-style: none; overflow: hidden; border-radius: var(--rich-radius-card, .875rem);
    background: var(--rich-surface-solid); box-shadow: var(--rich-shadow-surface);
  }
  .work-list-rows > li + li { border-top: 1px solid var(--rich-line); }
</style>
