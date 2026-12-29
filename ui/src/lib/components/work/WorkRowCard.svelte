<script lang="ts">
  /**
   * The live work of one board row: work started on the row (its anchor) first, otherwise work about
   * the row's external item started elsewhere (a chat); of several, the newest active one. Its Open
   * shows the conversation as a mini chat at the row.
   */
  import WorkItemCard from './WorkItemCard.svelte';
  import { rowWork, splitFinished, workAnchorVerb, type WorkLanguage } from './work-item-view';
  import { openWorkMiniChat, workContextLine } from './work-mini-chat';
  import { workAgents, workClock, workItemsAbout, workItemsFor, type WorkOriginRef } from '$lib/stores/workItems';

  let { origin, rowKey, externalKey, externalKeys, verbLabels, language, anchor }: {
    origin: WorkOriginRef;
    rowKey: string;
    externalKey: string | null;
    /** Every external key of the list: one read serves all rows. */
    externalKeys: string[];
    verbLabels: Record<string, string>;
    language: WorkLanguage;
    /** The row element the mini chat points at. */
    anchor: () => HTMLElement | null;
  } = $props();

  // Keyed by value: a new array or origin object with the same contents keeps the same subscription.
  const originId = $derived(`${origin.type}\u0000${origin.id}`);
  const keysId = $derived(JSON.stringify([...new Set(externalKeys)].sort()));
  const started = $derived.by(() => { const [type, id] = originId.split('\u0000'); return workItemsFor({ type: type as WorkOriginRef['type'], id }); });
  const about = $derived(workItemsAbout(JSON.parse(keysId) as string[]));
  // Finished work leaves the row after a day; the item detail's Runs keeps it.
  const shown = $derived(rowWork(
    splitFinished([...$started, ...$about.filter((item) => !$started.some((own) => own.id === item.id))], $workClock).shown,
    origin, rowKey, externalKey,
  ));

  function open(item: (typeof shown)[number], from: HTMLElement) {
    const verb = workAnchorVerb(item.origin?.anchor);
    const agent = item.agent_id ? $workAgents.get(item.agent_id)?.name : undefined;
    const title = [verb ? verbLabels[verb] ?? verb : item.title, agent].filter(Boolean).join(' · ');
    void openWorkMiniChat(item, anchor() ?? from, { title, context: workContextLine(item) });
  }
</script>

{#each shown as item (item.id)}
  <div class="work-cards" data-testid="row-work" data-work-row={rowKey}>
    <WorkItemCard {item} now={$workClock} {language} thread onopen={(from) => open(item, from)} />
  </div>
{/each}
