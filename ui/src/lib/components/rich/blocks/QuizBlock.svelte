<script lang="ts">
  import { tick } from 'svelte';
  import MathText from '../MathText.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import type { RichBlock } from '$lib/rich-deliverable';
  import type { RichViewerContext } from '../viewer-context';
  import { attempt, blank, check, instruction, type Quiz } from '../quiz';

  let { block, viewer }: { block: RichBlock; viewer?: RichViewerContext } = $props();
  const uid = $props.id();
  let root: HTMLElement;
  let quiz = $derived(block as unknown as Quiz);
  let cs = $derived.by(() => { void block; return viewer?.language() === 'cs'; });
  let responses = $derived(attempt(viewer, viewer?.revision() ?? '', quiz));
  let done = $derived($responses.filter(r => r.result));
  let score = $derived(done.filter(r => r.result?.correct).length);
  let announcement = $state('');

  async function move(i: number, pos: number, delta: number, target: EventTarget | null) {
    const r = $responses[i];
    const next = pos + delta;
    if (next < 0 || next >= r.selected.length || r.result) return;
    const ids = [...r.selected];
    const [id] = ids.splice(pos, 1);
    ids.splice(next, 0, id);
    $responses[i] = { ...r, selected: ids, arranged: true, error: '' };
    const label = quiz.questions[i].options!.find(o => o.id === id)!.label;
    announcement = `${label}, ${cs ? 'pozice' : 'position'} ${next + 1} / ${ids.length}`;
    await tick();
    if (target instanceof HTMLElement) target.focus();
  }

  async function reset() {
    $responses = blank(quiz);
    announcement = '';
    await tick();
    root.querySelector('legend')?.focus();
  }
</script>

<section class="practice" data-rich-block-type="quiz" bind:this={root} lang={cs ? 'cs' : 'en'}>
  <h3>{quiz.title}</h3>
  {#each quiz.questions as q, i (q.id)}
    {@const r = $responses[i]}
    {@const group = `${uid}-${i}`}
    <fieldset aria-describedby="{group}-hint {group}-feedback">
      <legend tabindex="-1">{i + 1}. <MathText text={q.prompt} enabled={quiz.math} {cs} /></legend>
      <div id="{group}-hint">{instruction(q, cs)}</div>
      {#if q.kind === 'ordering'}
        {#each r.selected as id, pos (id)}
          {@const label = q.options!.find(o => o.id === id)!.label}
          <div class="order">
            <span>{pos + 1}. <MathText text={label} enabled={quiz.math} {cs} /></span>
            {#each [-1, 1] as delta}
              {@const name = delta < 0 ? (cs ? 'Posunout nahoru' : 'Move up') : (cs ? 'Posunout dolů' : 'Move down')}
              <Button variant="secondary" type="button" disabled={!!r.result}
                aria-disabled={!r.selected[pos+delta]} aria-label="{name}: {label}"
                onclick={e => move(i, pos, delta, e.currentTarget)}>{delta < 0 ? '↑' : '↓'}</Button>
            {/each}
          </div>
        {/each}
        <label><input type="checkbox" disabled={!!r.result} bind:checked={$responses[i].arranged} />
          {cs ? 'Potvrzuji pořadí' : 'Confirm order'}</label>
      {:else if q.kind === 'single' || q.kind === 'multiple'}
        {#each q.options ?? [] as option}
          <label>
            {#if q.kind === 'single'}
              <input type="radio" name={group} value={option.id} disabled={!!r.result}
                checked={r.value === option.id} onchange={() => $responses[i].value = option.id} />
            {:else}
              <input type="checkbox" disabled={!!r.result} checked={r.selected.includes(option.id)}
                onchange={e => $responses[i].selected = e.currentTarget.checked
                  ? [...r.selected, option.id] : r.selected.filter(id => id !== option.id)} />
            {/if}
            <MathText text={option.label} enabled={quiz.math} {cs} />
          </label>
        {/each}
      {:else}
        <input type="text" autocomplete="off" spellcheck="false"
          inputmode={q.kind === 'numeric' ? 'decimal' : 'text'} maxlength="480"
          aria-label={q.prompt} aria-describedby="{group}-feedback" aria-invalid={!!r.error}
          readonly={!!r.result} bind:value={$responses[i].value} />
      {/if}
      <Button type="button" variant="secondary" aria-disabled={!!r.result}
        onclick={() => $responses[i] = check(q,r,cs)}>{cs ? 'Zkontrolovat' : 'Check'}</Button>
      <div role="status" id="{group}-feedback">
        {#if r.result}
          <strong>{r.result.correct ? (cs ? 'Správně.' : 'Correct.') : (cs ? 'Nesprávně.' : 'Incorrect.')}</strong>
          {cs ? 'Správná odpověď' : 'Correct answer'}: <MathText text={r.result.answer} enabled={quiz.math} {cs} />
          <p><MathText text={r.result.explanation} enabled={quiz.math} {cs} /></p>
        {:else if r.error}{r.error}{/if}
      </div>
    </fieldset>
  {/each}
  <div role="status">{announcement}</div>
  <p>{done.length === quiz.questions.length ? (cs ? 'Výsledek' : 'Final score') : (cs ? 'Průběžné skóre' : 'Score so far')}: {score} / {done.length}</p>
  <Button type="button" variant="secondary" onclick={reset}>{cs ? 'Zkusit znovu' : 'Try again'}</Button>
</section>

<style>
  .practice { overflow-wrap: anywhere; color: var(--rich-text); }
  fieldset { border: 0; padding: 0; margin: 1.5rem 0; min-width: 0; }
  legend { font-weight: 600; padding: 0; max-width: 100%; }
  label, .order { display: flex; align-items: center; gap: .65rem; min-height: 44px; margin-block: .25rem; }
  .order span { flex: 1; min-width: 0; }
  input { accent-color: var(--rich-accent); margin: 0; flex-shrink: 0; }
  input[type=text], .practice :global(button) {
    background: var(--rich-surface); color: var(--rich-text); border: 1px solid currentColor;
    font: inherit; border-radius: .5rem; min-height: 44px; min-width: 44px; padding: .5rem;
  }
  input[type=text] { display: block; box-sizing: border-box; width: 100%; margin-block: .75rem; }
  .practice :global(:focus-visible) { outline: 2px solid currentColor; outline-offset: 2px; }
  .practice :global([aria-disabled=true]) { border-style: dashed; cursor: default; }
  [role=status]:not(:empty) { margin-top: .75rem; }
  @media print { .practice { display: none; } }
</style>
