<script lang="ts">
  /**
   * The agent work on one item as a timeline: one entry per action, the latest last. Work that goes on or waits
   * for the person is always open, and so are the last entry and the one the card was opened for; the others are one
   * line that opens in place. The follow-up field sits under the last entry; every entry leads to its conversation.
   */
  import Play from 'lucide-svelte/icons/play';
  import Button from '$lib/components/ui/Button.svelte';
  import type { ItemCopy } from '$lib/items/copy';
  import { shortWhen } from '$lib/items/clock';
  import { readWorkItem, workClock, workItemsAbout, workItemsFor, type ShownWorkItem, type WorkOriginRef } from '$lib/stores/workItems';
  import WorkItemCard from './WorkItemCard.svelte';
  import WorkResult from './WorkResult.svelte';
  import { rowAnchorKey, workAnchorVerb, workCopy, workIsBusy, type WorkLanguage } from './work-item-view';
  import { openWorkMiniChat, workContextLine } from './work-mini-chat';

  let { origin, rowKey, externalKey, verbLabels, language, copy, zone, run = null, onstart, goesOn = $bindable(false) }: {
    origin: WorkOriginRef;
    /** The item's row, for work started on it; null for work that belongs to no row here. */
    rowKey: string | null;
    externalKey: string | null;
    verbLabels: Record<string, string>;
    language: WorkLanguage;
    copy: ItemCopy;
    zone: string;
    /** The work the card was opened for, with what the document recorded of it in case the work itself is gone. */
    run?: { id: string; title: string; text: string; cut: boolean; seen: { label: string; run: () => void } | null } | null;
    /** Start agent work on the item; absent when the viewer cannot. */
    onstart?: (anchor: HTMLElement) => void;
    /** Whether an entry runs or waits: it shows the next step, so Start work steps aside. */
    goesOn?: boolean;
  } = $props();

  const words = $derived(workCopy(language));
  // Keyed by value: a new origin object with the same contents keeps the same subscription.
  const originId = $derived(`${origin.type}\u0000${origin.id}`);
  const started = $derived.by(() => { const [type, id] = originId.split('\u0000'); return workItemsFor({ type: type as WorkOriginRef['type'], id }); });
  const about = $derived(workItemsAbout(externalKey ? [externalKey] : [], { history: true }));

  // The work the card was opened for: its item may have left the board or have another key by now.
  const runId = $derived(run?.id ?? '');
  let opened = $state<ShownWorkItem | null>(null);
  let gone = $state(false);
  $effect(() => {
    let current = true;
    opened = null; gone = false;
    if (runId) void readWorkItem(runId).then((item) => { if (current) opened = item; }, () => { if (current) gone = true; });
    return () => { current = false; };
  });

  const going = (item: ShownWorkItem) => workIsBusy(item) || item.state === 'waiting_for_you' || !!item.agent_on_it;
  const endedAt = (item: ShownWorkItem) => item.last_result?.at ?? item.failure?.at ?? item.updated_at;
  const entries = $derived.by(() => {
    const found = new Map<string, ShownWorkItem>(opened ? [[opened.id, opened]] : []);
    for (const item of $started) if (item.id === runId || (rowKey !== null && workAnchorVerb(item.origin?.anchor) && rowAnchorKey(item.origin?.anchor) === rowKey)) found.set(item.id, item);
    for (const item of $about) found.set(item.id, item);
    return [...found.values()].sort((a, b) => Number(going(a)) - Number(going(b)) || endedAt(a).localeCompare(endedAt(b)));
  });
  $effect(() => { goesOn = entries.some(going); });
  let chosen = $state<Record<string, boolean>>({});
  const isOpen = (item: ShownWorkItem) => going(item) || (chosen[item.id] ?? (item.id === runId || item.id === entries.at(-1)?.id));

  function label(item: ShownWorkItem): string {
    const verb = workAnchorVerb(item.origin?.anchor);
    return (verb && verbLabels[verb]) || item.title;
  }
  function openChat(item: ShownWorkItem, from: HTMLElement) {
    void openWorkMiniChat(item, from, { title: label(item), context: workContextLine(item) });
  }
</script>

{#if run && !entries.some((item) => item.id === runId)}
  <div class="recorded" data-testid="work-run-recorded">
    <strong>{run.title}</strong>
    {#if gone}<p class="quiet">{words.gone}{#if run.cut} {words.cut}{/if}</p>{/if}
    {#if run.text}<WorkResult result={{ summary: run.cut ? run.text.replace(/\s+\S*$/, '') + '…' : run.text }} {language} label={run.title} whole />{/if}
    {#if run.seen}<Button variant="secondary" size="sm" onclick={run.seen.run}>{run.seen.label}</Button>{/if}
  </div>
{:else if !entries.length}<p class="quiet">{copy.runsEmpty}</p>{/if}
{#if entries.length}
  <ol class="work-runs">
    {#each entries as item, index (item.id)}
      {@const shown = isOpen(item)}
      <li data-testid="work-run" data-open={shown}>
        <WorkItemCard {item} now={$workClock} {language} title={label(item)} compact={!shown} agentLabel whole thread={shown}
          field={index === entries.length - 1 && item.state !== 'waiting_for_you' && (item.actions.includes('send') || item.actions.includes('continue'))}
          when={going(item) ? '' : shortWhen(Date.parse(endedAt(item)), $workClock, zone, language)}
          ontoggle={going(item) ? undefined : () => { chosen = { ...chosen, [item.id]: !shown }; }}
          seen={item.id === runId && !going(item) ? run?.seen : null} onopen={(from) => openChat(item, from)} />
      </li>
    {/each}
  </ol>
{/if}
{#if onstart && !entries.some(going)}
  <Button variant="secondary" size="sm" class="work-start" data-testid="item-detail-start" aria-haspopup="dialog"
    onclick={(event) => onstart(event.currentTarget as HTMLElement)}><Play size={16} aria-hidden="true" />{copy.startWork}</Button>
{/if}

<style>
  .work-runs { display: flex; flex-direction: column; gap: .5rem; margin: 0; padding: 0; list-style: none; }
  .recorded { display: flex; flex-direction: column; align-items: flex-start; gap: .5rem; margin-bottom: .5rem; }
  .recorded > :global(.work-output) { width: 100%; }
  .quiet { margin: 0; color: rgb(var(--color-muted)); font-size: .875rem; }
  :global(.work-start) { gap: .375rem; margin-top: .75rem; }
  @media (pointer: coarse) { :global(.work-start) { min-height: 44px; } }
</style>
