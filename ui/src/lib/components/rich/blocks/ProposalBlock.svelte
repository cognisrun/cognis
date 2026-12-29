<script lang="ts">
  /**
   * `proposal`: actions an agent suggests, grouped, each with a switch; one Apply runs the
   * declared `apply` action once with `{proposal_id, selected: [n]}`. What the actions do is
   * the app's business: rows that have a `result` show it, from the next data load.
   */
  import Check from 'lucide-svelte/icons/check';
  import Clock from 'lucide-svelte/icons/clock-3';
  import X from 'lucide-svelte/icons/x';
  import Button from '$lib/components/ui/Button.svelte';
  import RichEmptyState from '../RichEmptyState.svelte';
  import { getActionsContext } from '../actions';
  import { getLiveContext } from '../live-data';
  import { getRichViewerContext } from '../viewer-context';
  import { resolveNumberFormat } from '$lib/rich-value-format';
  import type { RichBlock } from '$lib/rich-deliverable';

  type Row = {
    n: number; title: string; group?: string; meta?: string; mode?: string; selected?: boolean;
    result?: 'pending' | 'done' | 'failed' | 'waiting'; reason?: string; proposal_id?: string;
  };

  let { block }: { block: RichBlock } = $props();
  const uid = $props.id();
  const actions = getActionsContext();
  const actionState = actions?.state;
  const liveState = getLiveContext()?.state;
  const viewer = getRichViewerContext();
  const cs = $derived((viewer?.language()
    ?? (resolveNumberFormat(viewer?.numberFormat(), undefined).locale?.toLowerCase().startsWith('cs') ? 'cs' : 'en')) === 'cs');
  const copy = $derived(cs ? {
    auto: 'Proběhne hned', ask: 'Po tvém potvrzení', apply: (n: number) => n ? `Použít ${n}` : 'Nic nevybráno',
    dismiss: 'Zahodit', applying: 'Probíhá…', applied: 'Použito', empty: 'Žádné návrhy',
    results: { pending: 'Čeká na spuštění', done: 'Hotovo', failed: 'Selhalo', waiting: 'Čeká' },
  } : {
    auto: 'Runs now', ask: 'After your OK', apply: (n: number) => n ? `Apply ${n}` : 'Nothing selected',
    dismiss: 'Dismiss', applying: 'Applying…', applied: 'Applied', empty: 'No proposed actions',
    results: { pending: 'Pending', done: 'Done', failed: 'Failed', waiting: 'Waiting' },
  });

  const rows = $derived((Array.isArray(block.rows) ? block.rows : []).filter(
    (row): row is Row => !!row && typeof row === 'object' && Number.isInteger((row as Row).n) && typeof (row as Row).title === 'string',
  ));
  const proposalId = $derived(rows.find((row) => row.proposal_id)?.proposal_id ?? '');
  const groups = $derived.by(() => {
    const found = new Map<string, Row[]>();
    for (const row of rows) found.set(row.group ?? '', [...(found.get(row.group ?? '') ?? []), row]);
    return [...found];
  });
  // A row with a result was applied already; only the others can still be chosen.
  const open = $derived(rows.filter((row) => !row.result));

  // The reader's choices for this proposal; another proposal starts from its own defaults.
  let choices = $state<Record<string, boolean>>({});
  const choiceKey = (row: Row) => `${proposalId}\u0000${row.n}`;
  const isOn = (row: Row) => choices[choiceKey(row)] ?? row.selected !== false;
  const selected = $derived(open.filter(isOn).map((row) => row.n));

  const canAct = $derived(!!$actionState?.interactive && !!$actionState?.canAct && !!actions?.runtime);
  let pendingId = $state<string | null>(null);
  let failure = $state('');
  const pending = $derived(pendingId ? $actionState?.pending.find((item) => item.id === pendingId) : undefined);
  // The runtime drops a saved run after a moment; the rows' results then tell the outcome. A run
  // that completed but whose data did not reload stays applied: another Apply would repeat it.
  const busy = $derived(!!pending && pending.phase !== 'saved' && (pending.phase !== 'failed' || !!pending.committed));
  const status = $derived(failure || (pending?.phase === 'failed' ? pending.error
    : busy ? copy.applying : pending?.phase === 'saved' ? copy.applied : ''));

  async function submit(action: string, inputs: Record<string, unknown>) {
    const runtime = actions?.runtime;
    if (!runtime || busy) return;
    failure = '';
    const id = runtime.begin(action, inputs, {});
    pendingId = id;
    try {
      // One key per confirmation: a second tap while it runs is ignored above, a retry is new.
      await runtime.run(action, inputs, $liveState?.params ?? {}, crypto.randomUUID(), id);
    } catch (error) {
      runtime.discard(id);
      pendingId = null;
      failure = (error as Error).message;
    }
  }
</script>

<section class="rich-proposal" data-rich-block-type="proposal" aria-busy={busy}>
  {#if block.title}<h4>{block.title}</h4>{/if}
  {#if block.description}<p class="proposal-description">{block.description}</p>{/if}
  {#if !rows.length}
    <RichEmptyState empty={block.empty} fallback={copy.empty} />
  {:else}
    {#each groups as [group, members] (group)}
      <div class="proposal-group" role="group" aria-label={group || (typeof block.title === 'string' ? block.title : undefined)}>
        {#if group}<h5 class="proposal-group-label">{group}</h5>{/if}
        <ul class="proposal-list">
          {#each members as row (row.n)}
            {@const id = `${uid}-${row.n}`}
            <li class="proposal-row" data-proposal-n={row.n} data-result={row.result}>
              <label class="proposal-text" for={row.result || !canAct ? undefined : id}>
                <span class="proposal-title">{row.title}</span>
                {#if row.meta}<span class="proposal-meta">{row.meta}</span>{/if}
                {#if !row.result}
                  <span class="proposal-mode" data-mode={row.mode === 'auto' ? 'auto' : 'ask'}>{row.mode === 'auto' ? copy.auto : copy.ask}</span>
                {:else if row.reason}
                  <span class="proposal-reason">{row.reason}</span>
                {/if}
              </label>
              {#if row.result}
                <span class="proposal-result" data-result={row.result}>
                  {#if row.result === 'done'}<Check size={14} aria-hidden="true" />
                  {:else if row.result === 'failed'}<X size={14} aria-hidden="true" />
                  {:else}<Clock size={14} aria-hidden="true" />{/if}
                  {copy.results[row.result]}
                </span>
              {:else if canAct}
                <input {id} class="proposal-switch" type="checkbox" role="switch" checked={isOn(row)} disabled={busy}
                  onchange={(event) => { choices[choiceKey(row)] = event.currentTarget.checked; }} />
              {/if}
            </li>
          {/each}
        </ul>
      </div>
    {/each}
    {#if canAct && (open.length || status)}
      <div class="proposal-actions">
        {#if open.length}
          <Button class="proposal-apply" disabled={busy || !selected.length || !proposalId}
            onclick={() => submit(String(block.apply), { proposal_id: proposalId, selected })}>{copy.apply(selected.length)}</Button>
          {#if typeof block.dismiss === 'string'}
            <Button variant="secondary" class="proposal-dismiss" disabled={busy || !proposalId}
              onclick={() => submit(String(block.dismiss), { proposal_id: proposalId })}>{copy.dismiss}</Button>
          {/if}
        {/if}
        <p class="proposal-status" role="status" data-failed={failure || pending?.phase === 'failed' ? '' : undefined}>{status}</p>
      </div>
    {/if}
  {/if}
</section>

<style>
  .rich-proposal { display: flex; flex-direction: column; gap: var(--rich-space-3, .75rem); font-family: var(--rich-font-sans, inherit); color: var(--rich-text); min-width: 0; }
  h4 { margin: 0; }
  .proposal-description { margin: 0; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm, .875rem); }
  .proposal-group { display: flex; flex-direction: column; gap: var(--rich-space-1, .25rem); }
  .proposal-group-label {
    margin: 0; padding: 0 .75rem; color: var(--rich-muted); font-size: var(--rich-fs-xs, .75rem);
    font-weight: var(--rich-fw-semibold, 600); text-transform: uppercase; letter-spacing: .04em;
  }
  .proposal-list {
    margin: 0; padding: 0; list-style: none; overflow: hidden; border-radius: var(--rich-radius-card, .875rem);
    background: var(--rich-surface-solid); box-shadow: var(--rich-shadow-surface);
  }
  .proposal-row {
    display: flex; align-items: center; gap: .75rem; min-height: 3.25rem; padding: .5rem .75rem;
    border-top: 1px solid var(--rich-line);
  }
  .proposal-row:first-child { border-top: 0; }
  .proposal-text { display: flex; flex: 1; flex-direction: column; min-width: 0; gap: .0625rem; cursor: default; }
  .proposal-text[for] { cursor: pointer; }
  .proposal-title { font-weight: var(--rich-fw-semibold, 600); font-size: var(--rich-fs-sm, .875rem); overflow-wrap: anywhere; }
  .proposal-meta, .proposal-reason { color: var(--rich-text-secondary); font-size: var(--rich-fs-xs, .75rem); overflow-wrap: anywhere; }
  .proposal-mode { color: var(--rich-muted); font-size: var(--rich-fs-xs, .75rem); }
  .proposal-mode[data-mode='auto'] { color: var(--rich-accent); }
  .proposal-result {
    display: inline-flex; flex: none; align-items: center; gap: .25rem; padding: .125rem .5rem;
    border-radius: var(--rich-radius-pill, 999px); font-size: var(--rich-fs-xs, .75rem); font-weight: var(--rich-fw-semibold, 600);
    color: var(--rich-text-secondary); background: var(--rich-surface-wash);
  }
  .proposal-result[data-result='done'] { color: var(--rich-tone-success-fg, var(--rich-text)); background: var(--rich-tone-success-bg, var(--rich-surface-wash)); }
  .proposal-result[data-result='failed'] { color: var(--rich-tone-danger-fg); background: var(--rich-tone-danger-bg, var(--rich-surface-wash)); }
  /* A system switch: a 51 × 31 track with a 44 px hit area. */
  .proposal-switch {
    appearance: none; flex: none; position: relative; width: 51px; height: 31px; margin: 6.5px 0; border-radius: 999px;
    background: color-mix(in srgb, var(--rich-text) 16%, transparent); cursor: pointer; transition: background-color .2s;
  }
  .proposal-switch::before {
    content: ''; position: absolute; top: 2px; left: 2px; width: 27px; height: 27px; border-radius: 50%;
    background: white; box-shadow: 0 2px 4px color-mix(in srgb, black 20%, transparent); transition: transform .2s;
  }
  .proposal-switch::after { content: ''; position: absolute; inset: -6.5px -3px; }
  .proposal-switch:checked { background: var(--rich-tone-success-accent, var(--rich-accent)); }
  .proposal-switch:checked::before { transform: translateX(20px); }
  .proposal-switch:focus-visible { outline: 2px solid var(--rich-accent); outline-offset: 2px; }
  .proposal-switch:disabled { opacity: .5; cursor: default; }
  .proposal-actions { display: flex; flex-wrap: wrap; align-items: center; gap: var(--rich-space-2, .5rem); }
  .proposal-actions :global(.proposal-apply), .proposal-actions :global(.proposal-dismiss) { min-height: 44px; }
  .proposal-status { flex-basis: 100%; margin: 0; min-height: 1.25em; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm, .875rem); }
  .proposal-status[data-failed] { color: var(--rich-tone-danger-fg); }
  @media (prefers-reduced-motion: reduce) { .proposal-switch, .proposal-switch::before { transition: none; } }
  @media (max-width: 639.98px) {
    .proposal-actions :global(.proposal-apply) { flex: 1; }
  }
</style>
