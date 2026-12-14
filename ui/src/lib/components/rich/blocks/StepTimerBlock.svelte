<script lang="ts">
  import { onDestroy, untrack } from 'svelte';
  import { renderInlineMarkdown } from '$lib/markdown';
  import Button from '../../ui/Button.svelte';
  import { blockTitle, type RichBlock } from '$lib/rich-deliverable';
  import { releaseKeepAwake, keepAwake } from '$lib/rich-custom/wake-lock';
  import {
    STEP_TIMER_DEFAULT_UNIT, currentStepIndex, finalTarget, formatAmount, formatClock, nextStep, normalizeSteps,
    scaleFactor, scaleText, shownTarget, stepProgress, totalProgress, totalSeconds,
  } from '$lib/rich-step-timer';
  import { StepTimer, browserEnv } from '$lib/rich-step-timer.svelte';
  import { createCuePlayer } from '$lib/rich-step-timer-cues';
  import type { RichViewerContext } from '../viewer-context';

  /**
   * A guided timer through timed steps. Exports and offline copies cannot run one, so they get
   * the numbered list the static renderer prints. The clock lives in StepTimer; this view only
   * reads it.
   */
  let { block, viewer }: { block: RichBlock; viewer: RichViewerContext | undefined } = $props();

  const LABELS = {
    en: { start: 'Start', pause: 'Pause', resume: 'Continue', reset: 'Reset', scale: 'Scale shows', next: 'Next', inSeconds: 'in', done: 'Done', total: 'Total', jump: 'Jump to this step', ready: 'Ready' },
    cs: { start: 'Start', pause: 'Pauza', resume: 'Pokračovat', reset: 'Znovu', scale: 'Váha ukazuje', next: 'Další', inSeconds: 'za', done: 'Hotovo', total: 'Celkem', jump: 'Přeskočit na tento krok', ready: 'Připraveno' },
  } as const;

  // A changed param clears the evaluation until the new one arrives (status 'loading', bound
  // fields empty). The timer keeps the last data meanwhile, so a dose change never stops the clock.
  const read = () => ({ steps: normalizeSteps(block.steps), scale: block.scale, summary: block.summary });
  let held = $state.raw(untrack(read));
  $effect.pre(() => { if (block.__data_status !== 'loading') held = read(); });
  const loading = $derived(block.__data_status === 'loading');

  const steps = $derived(held.steps);
  const unit = $derived(typeof block.target_unit === 'string' && block.target_unit ? block.target_unit : STEP_TIMER_DEFAULT_UNIT);
  const factor = $derived(scaleFactor(held.scale));
  const decimal = $derived(viewer?.language() === 'cs' ? ',' : '.');
  const text = $derived(LABELS[viewer?.language() === 'cs' ? 'cs' : 'en']);
  const title = $derived(blockTitle(block));
  const pills = $derived(Array.isArray(held.summary)
    ? (held.summary as unknown[]).filter((pill): pill is { label: string; value: string | number } =>
      !!pill && typeof pill === 'object' && typeof (pill as { label?: unknown }).label === 'string' && (pill as { value?: unknown }).value !== undefined)
    : []);
  const amount = (value: number) => `${formatAmount(value * factor, decimal)} ${unit}`;
  const meta = (step: { at: number; target?: number }) =>
    step.target === undefined ? formatClock(step.at) : `${formatClock(step.at)} · ${amount(step.target)}`;
  const detail = (sub: string | undefined) => (sub ? renderInlineMarkdown(scaleText(sub, factor, unit, decimal)) : '');
  const total = $derived(finalTarget(steps));

  // The one owner of the screen lock for this timer.
  const owner = {};
  const cues = createCuePlayer();
  const timer = new StepTimer(browserEnv({
    keepAwake: on => void keepAwake(owner, on),
    cue: count => cues.play(count),
  }));
  $effect(() => timer.setSteps(steps));
  onDestroy(() => { timer.destroy(); releaseKeepAwake(owner); });

  const R_OUTER = 92;
  const R_INNER = 76;
  const C_OUTER = 2 * Math.PI * R_OUTER;
  const C_INNER = 2 * Math.PI * R_INNER;
  const elapsed = $derived(timer.elapsed);
  const index = $derived(currentStepIndex(steps, elapsed));
  const finished = $derived(timer.state === 'finished');
  const clock = $derived(formatClock(finished ? totalSeconds(steps) : elapsed));
  const shown = $derived(shownTarget(steps, elapsed));
  const next = $derived(nextStep(steps, elapsed));
  const outer = $derived(C_OUTER * (1 - totalProgress(steps, elapsed)));
  const inner = $derived(C_INNER * (1 - (finished ? 1 : stepProgress(steps, elapsed))));

  function press(action: () => void): void {
    cues.prime();
    action();
  }
</script>

<svelte:document onvisibilitychange={() => timer.setVisible(document.visibilityState === 'visible')} />

<section class="rich-step-timer" data-rich-block-type="step_timer" data-timer-state={viewer?.exportMode ? 'static' : timer.state}>
  {#if title}<h4>{@html renderInlineMarkdown(title)}</h4>{/if}
  {#if pills.length}
    <ul class="st-pills">
      {#each pills as pill}<li><span>{pill.label}</span><strong>{pill.value}</strong></li>{/each}
    </ul>
  {/if}
  {#if viewer?.exportMode}
    <ol class="st-static">
      {#each steps as step, i}
        <li>
          <span class="st-num">{i + 1}</span>
          <div>
            <strong>{step.label}</strong>
            <small>{meta(step)}</small>
            {#if step.sub}<p>{@html detail(step.sub)}</p>{/if}
          </div>
        </li>
      {/each}
    </ol>
    {#if total !== undefined}<p class="st-total">{text.total} {amount(total)}</p>{/if}
  {:else if loading && !steps.length}
    <p class="st-loading" role="status">Loading data…</p>
  {:else}
    <div class="st-body">
      <div class="st-panel">
        <div class="st-dial">
          <svg viewBox="0 0 200 200" aria-hidden="true">
            <g transform="rotate(-90 100 100)" fill="none" stroke-width="7" stroke-linecap="round">
              <circle class="st-track" cx="100" cy="100" r={R_OUTER} />
              <circle class="st-outer" cx="100" cy="100" r={R_OUTER} stroke-dasharray={C_OUTER} stroke-dashoffset={outer} />
              <circle class="st-track" cx="100" cy="100" r={R_INNER} />
              <circle class="st-inner" cx="100" cy="100" r={R_INNER} stroke-dasharray={C_INNER} stroke-dashoffset={inner} />
            </g>
          </svg>
          <div class="st-centre">
            <span class="st-clock" role="timer">{clock}</span>
            {#if shown !== undefined}
              <span class="st-scale">{text.scale} <strong>{amount(shown)}</strong></span>
            {/if}
            <span class="st-now">{finished ? text.done : index >= 0 ? steps[index].label : text.ready}</span>
            {#if next && !finished}
              <span class="st-next">{text.next}: {next.label} {text.inSeconds} {next.inSeconds} s</span>
            {/if}
          </div>
        </div>
        <div class="st-controls">
          {#if timer.state === 'running'}
            <Button class="st-btn st-primary" onclick={() => press(() => timer.pause())}>{text.pause}</Button>
          {:else if finished}
            <Button class="st-btn st-primary" onclick={() => press(() => timer.reset())}>{text.reset}</Button>
          {:else}
            <Button class="st-btn st-primary" onclick={() => press(() => timer.start())}>{timer.state === 'paused' ? text.resume : text.start}</Button>
          {/if}
          {#if !finished}
            <Button variant="secondary" class="st-btn" disabled={timer.state === 'idle' && elapsed === 0} onclick={() => press(() => timer.reset())}>{text.reset}</Button>
          {/if}
        </div>
      </div>
      <ol class="st-steps">
        {#each steps as step, i}
          <li class:st-past={i < index || finished} class:st-current={i === index && !finished}>
            <Button variant="ghost" class="st-step" aria-current={i === index && !finished ? 'step' : undefined}
              aria-label={`${step.label}, ${formatClock(step.at)}. ${text.jump}`} onclick={() => press(() => timer.jump(i))}>
              <span class="st-num">{i + 1}</span>
              <span class="st-step-text">
                <strong>{step.label}</strong>
                <small>{meta(step)}</small>
                {#if step.sub}<span class="st-sub">{@html detail(step.sub)}</span>{/if}
              </span>
            </Button>
          </li>
        {/each}
      </ol>
    </div>
  {/if}
</section>

<style>
  .rich-step-timer { display: grid; gap: var(--rich-space-3, .75rem); min-width: 0; }
  h4 { margin: 0; }
  .st-pills { display: flex; flex-wrap: wrap; gap: var(--rich-space-2, .5rem); margin: 0; padding: 0; list-style: none; }
  .st-pills li { display: grid; min-width: 0; padding: .35rem .75rem; border: 1px solid var(--rich-line); border-radius: var(--rich-radius-pill, 999px);
    background: var(--rich-surface-raised); font-variant-numeric: tabular-nums; }
  .st-pills span { color: var(--rich-text-secondary); font-size: var(--rich-fs-xs); }
  .st-pills strong { font-size: var(--rich-fs-sm); font-weight: var(--rich-fw-semibold); overflow-wrap: anywhere; }
  .st-body { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 18rem), 1fr)); gap: var(--rich-space-5, 1.25rem); align-items: start; }
  .st-body > * { min-width: 0; }
  .st-panel { display: grid; gap: var(--rich-space-3, .75rem); justify-items: center; }
  .st-dial { position: relative; width: min(100%, 20rem); aspect-ratio: 1; }
  .st-dial svg { display: block; width: 100%; height: 100%; }
  .st-track { stroke: var(--rich-line); }
  .st-outer { stroke: var(--rich-accent); }
  .st-inner { stroke: var(--rich-tone-warning-accent, var(--rich-text-secondary)); }
  .st-centre { position: absolute; inset: 17%; display: grid; align-content: center; justify-items: center; gap: .15rem; text-align: center; min-width: 0; }
  .st-clock { font-size: clamp(2rem, 11vw, 3rem); font-weight: var(--rich-fw-bold); line-height: 1; font-variant-numeric: tabular-nums; }
  .st-scale, .st-next { color: var(--rich-text-secondary); font-size: var(--rich-fs-sm); font-variant-numeric: tabular-nums; }
  .st-scale strong { color: var(--rich-text); }
  .st-now { font-size: var(--rich-fs-md); font-weight: var(--rich-fw-semibold); overflow-wrap: anywhere; }
  .st-next { font-size: var(--rich-fs-xs); overflow-wrap: anywhere; }
  .st-controls { display: flex; flex-wrap: wrap; justify-content: center; gap: var(--rich-space-2, .5rem); }
  /* Button is a child component: its root takes these through :global. */
  .rich-step-timer :global(.st-btn) { min-width: 6.5rem; min-height: 2.75rem; padding: 0 1.25rem; border-radius: var(--rich-radius-md, .5rem);
    font-weight: var(--rich-fw-semibold); }
  .rich-step-timer :global(.st-btn.st-primary) { border: 1px solid var(--rich-accent); background: var(--rich-accent); color: var(--rich-on-accent, rgb(var(--color-on-accent))); }
  .rich-step-timer :global(.st-btn:focus-visible), .rich-step-timer :global(.st-step:focus-visible) { outline: 2px solid var(--rich-accent); outline-offset: 2px; }
  .st-steps, .st-static { display: grid; gap: var(--rich-space-2, .5rem); margin: 0; padding: 0; list-style: none; }
  .rich-step-timer :global(.st-step) { display: grid; grid-template-columns: 2rem minmax(0, 1fr); justify-content: stretch; align-items: start; gap: var(--rich-space-3, .75rem);
    width: 100%; min-height: 2.75rem; padding: .6rem .75rem; text-align: left; border: 1px solid var(--rich-line); border-radius: var(--rich-radius-md, .5rem);
    background: transparent; color: var(--rich-text); font-weight: inherit; }
  .st-current :global(.st-step) { border-color: var(--rich-accent); background: color-mix(in srgb, var(--rich-accent) 12%, transparent); }
  .st-past :global(.st-step) { color: var(--rich-text-secondary); }
  .st-num { display: grid; place-items: center; width: 2rem; height: 2rem; border-radius: 50%; background: var(--rich-surface-wash);
    font-size: var(--rich-fs-sm); font-weight: var(--rich-fw-bold); font-variant-numeric: tabular-nums; }
  .st-current .st-num { background: var(--rich-accent); color: var(--rich-on-accent, rgb(var(--color-on-accent))); }
  .st-step-text { display: grid; gap: .1rem; min-width: 0; }
  .st-step-text strong, .st-static strong { font-weight: var(--rich-fw-semibold); overflow-wrap: anywhere; }
  .st-step-text small, .st-static small { color: var(--rich-text-secondary); font-size: var(--rich-fs-sm); font-variant-numeric: tabular-nums; }
  .st-sub { color: var(--rich-text-secondary); font-size: var(--rich-fs-sm); overflow-wrap: anywhere; }
  .st-static li { display: grid; grid-template-columns: 2rem minmax(0, 1fr); gap: var(--rich-space-3, .75rem); }
  .st-static small { display: block; }
  .st-loading { margin: 0; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm); }
  .st-static p, .st-total { margin: 0; color: var(--rich-text-secondary); font-size: var(--rich-fs-sm); }
</style>
