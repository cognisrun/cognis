/**
 * Pure rules of the Rich `step_timer` block: which step is current, how amounts scale and how
 * the clock reads. Mirrored by packages/common/src/cognis/rendering/rich_step_timer.py; both
 * read tests/fixtures/rich_step_timer_scaling.json.
 */

export interface TimerStep {
  at: number;
  label: string;
  sub?: string;
  target?: number;
  end?: boolean;
}

export interface TimerScale {
  base: number;
  value: number;
}

export const STEP_TIMER_DEFAULT_UNIT = 'g';
/** Seconds the clock keeps running after the last step starts; the outer ring covers them. */
export const STEP_TIMER_TAIL_SECONDS = 30;

const NUMBER = '\\d+(?:[.,]\\d+)?';
// Letters and digits that continue a word, so "50 grams" is not "50 g".
const WORD = 'A-Za-z0-9_\\u00C0-\\u024F';

/** The steps the evaluator delivered, in order; anything that is not a step is dropped. */
export function normalizeSteps(raw: unknown): TimerStep[] {
  if (!Array.isArray(raw)) return [];
  const steps: TimerStep[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const { at, label, sub, target, end } = item as Record<string, unknown>;
    if (typeof at !== 'number' || !Number.isFinite(at) || at < 0 || typeof label !== 'string' || !label) continue;
    steps.push({
      at,
      label,
      ...(typeof sub === 'string' && sub ? { sub } : {}),
      ...(typeof target === 'number' && Number.isFinite(target) ? { target } : {}),
      ...(end === true ? { end: true } : {}),
    });
  }
  return steps;
}

/** `value / base` of a `{base, value}` scale, or 1 without one. */
export function scaleFactor(raw: unknown): number {
  if (!raw || typeof raw !== 'object') return 1;
  const { base, value } = raw as Record<string, unknown>;
  return typeof base === 'number' && typeof value === 'number' && base > 0 && value > 0 ? value / base : 1;
}

/** Half up like the server, so both print the same digits. */
function roundTenth(value: number): number {
  return Math.floor(value * 10 + 0.5) / 10;
}

/** An amount with at most one decimal place. */
export function formatAmount(value: number, decimal = '.'): string {
  const rounded = roundTenth(value);
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1).replace('.', decimal);
}

/** Scale every amount written with `unit` in `text`, ranges included; a factor of 1 leaves the text alone. */
export function scaleText(text: string, factor: number, unit: string, decimal = '.'): string {
  if (factor === 1) return text;
  const escaped = unit.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const pattern = new RegExp(
    `(?<![${WORD}.,])(${NUMBER})(?:(\\s*[–—-]\\s*)(${NUMBER}))?(\\s*)(${escaped})(?![${WORD}])`,
    'g',
  );
  const one = (raw: string) => formatAmount(Number(raw.replace(',', '.')) * factor, decimal);
  return text.replace(pattern, (_match, first: string, separator: string | undefined, second: string | undefined, space: string, suffix: string) =>
    `${one(first)}${second === undefined ? '' : `${separator}${one(second)}`}${space}${suffix}`);
}

/** `m:ss`, or `h:mm:ss` from an hour on. */
export function formatClock(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor((whole % 3600) / 60);
  const secs = String(whole % 60).padStart(2, '0');
  return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${secs}` : `${minutes}:${secs}`;
}

/** The last step that has started, or -1 before the first one. */
export function currentStepIndex(steps: TimerStep[], elapsed: number): number {
  let index = -1;
  for (let i = 0; i < steps.length && steps[i].at <= elapsed; i++) index = i;
  return index;
}

/** Seconds on the clock when the run is over. */
export function totalSeconds(steps: TimerStep[]): number {
  return steps.length ? steps[steps.length - 1].at + STEP_TIMER_TAIL_SECONDS : 0;
}

/** The step the end cue belongs to: the one marked `end`, else the last. */
export function endingIndex(steps: TimerStep[]): number {
  const marked = steps.findIndex(step => step.end);
  return marked >= 0 ? marked : steps.length - 1;
}

/** Share of the whole run done, 0 to 1. */
export function totalProgress(steps: TimerStep[], elapsed: number): number {
  const total = totalSeconds(steps);
  return total > 0 ? Math.min(1, Math.max(0, elapsed / total)) : 0;
}

/** Share of the current step done, 0 to 1; the last step runs to the end of the run. */
export function stepProgress(steps: TimerStep[], elapsed: number): number {
  const index = currentStepIndex(steps, elapsed);
  if (index < 0) return 0;
  const end = index + 1 < steps.length ? steps[index + 1].at : totalSeconds(steps);
  const span = end - steps[index].at;
  return span > 0 ? Math.min(1, Math.max(0, (elapsed - steps[index].at) / span)) : 1;
}

/** What the scale shows at the current step: its target, else the latest one before it (unscaled). */
export function shownTarget(steps: TimerStep[], elapsed: number): number | undefined {
  for (let i = currentStepIndex(steps, elapsed); i >= 0; i--) {
    if (steps[i].target !== undefined) return steps[i].target;
  }
  return undefined;
}

/** The step after the current one and the whole seconds until it starts. */
export function nextStep(steps: TimerStep[], elapsed: number): { label: string; inSeconds: number } | undefined {
  const next = steps[currentStepIndex(steps, elapsed) + 1];
  return next ? { label: next.label, inSeconds: Math.max(0, Math.ceil(next.at - elapsed)) } : undefined;
}

/** What identifies the recipe: another one resets a running clock, a new scale does not. */
export function stepsSignature(steps: TimerStep[]): string {
  return JSON.stringify(steps.map(step => [step.at, step.label, step.sub ?? '', step.target ?? null, step.end === true]));
}

/** The total the steps reach: the last target (unscaled). */
export function finalTarget(steps: TimerStep[]): number | undefined {
  for (let i = steps.length - 1; i >= 0; i--) if (steps[i].target !== undefined) return steps[i].target;
  return undefined;
}
