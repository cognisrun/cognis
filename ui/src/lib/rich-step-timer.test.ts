import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  currentStepIndex, endingIndex, finalTarget, formatAmount, formatClock, nextStep, normalizeSteps, scaleFactor, scaleText,
  shownTarget, stepProgress, totalProgress, totalSeconds,
} from './rich-step-timer';

const shared = JSON.parse(readFileSync(resolve(process.cwd(), '../tests/fixtures/rich_step_timer_scaling.json'), 'utf8')) as {
  scale_text: { factor: number; unit: string; decimal: string; text: string; expected: string }[];
  format_clock: { seconds: number; expected: string }[];
  format_amount: { value: number; decimal: string; expected: string }[];
};

const steps = normalizeSteps([
  { at: 0, label: 'Bloom', sub: '50 g, swirl gently', target: 50 },
  { at: 45, label: 'Second pour', sub: '+50 g in circles until 1:00', target: 100 },
  { at: 180, label: 'Drawdown', target: 250, end: true },
]);

describe('text like the server', () => {
  it.each(shared.scale_text)('scales $text', ({ factor, unit, decimal, text, expected }) => {
    expect(scaleText(text, factor, unit, decimal)).toBe(expected);
  });
  it.each(shared.format_clock)('reads $seconds s as $expected', ({ seconds, expected }) => {
    expect(formatClock(seconds)).toBe(expected);
  });
  it.each(shared.format_amount)('formats $value', ({ value, decimal, expected }) => {
    expect(formatAmount(value, decimal)).toBe(expected);
  });
});

describe('which step is current', () => {
  it.each([
    [0, 0], [44.9, 0], [45, 1], [100, 1], [179.99, 1], [180, 2], [500, 2],
  ])('at %d s it is step %d', (elapsed, index) => {
    expect(currentStepIndex(steps, elapsed)).toBe(index);
  });

  it('is before the first step when the recipe starts later', () => {
    const late = normalizeSteps([{ at: 10, label: 'Rinse' }, { at: 20, label: 'Pour' }]);
    expect(currentStepIndex(late, 5)).toBe(-1);
    expect(nextStep(late, 5)).toEqual({ label: 'Rinse', inSeconds: 5 });
    expect(stepProgress(late, 5)).toBe(0);
  });

  it('runs the whole timer to 30 s after the last step starts', () => {
    expect(totalSeconds(steps)).toBe(210);
    expect(totalProgress(steps, 105)).toBe(0.5);
    expect(totalProgress(steps, 999)).toBe(1);
  });

  it('measures the inner ring inside the current step and ends the last step with the run', () => {
    expect(stepProgress(steps, 22.5)).toBe(0.5);
    expect(stepProgress(steps, 195)).toBe(0.5);
  });

  it('names the next step and the seconds to it, rounded up', () => {
    expect(nextStep(steps, 40.2)).toEqual({ label: 'Second pour', inSeconds: 5 });
    expect(nextStep(steps, 190)).toBeUndefined();
  });

  it('shows the target of the current step, else the last one before it', () => {
    const mixed = normalizeSteps([{ at: 0, label: 'A', target: 40 }, { at: 30, label: 'B' }]);
    expect(shownTarget(mixed, 31)).toBe(40);
    expect(shownTarget(normalizeSteps([{ at: 0, label: 'A' }]), 5)).toBeUndefined();
    expect(finalTarget(steps)).toBe(250);
  });

  it('ends on the marked step, else on the last', () => {
    expect(endingIndex(steps)).toBe(2);
    expect(endingIndex(normalizeSteps([{ at: 0, label: 'A', end: true }, { at: 9, label: 'B' }]))).toBe(0);
    expect(endingIndex(normalizeSteps([{ at: 0, label: 'A' }, { at: 9, label: 'B' }]))).toBe(1);
  });
});

describe('scale and steps', () => {
  it('scales by value over base, and by 1 without a valid scale', () => {
    expect(scaleFactor({ base: 15, value: 20 })).toBeCloseTo(4 / 3);
    expect(scaleFactor(undefined)).toBe(1);
    expect(scaleFactor({ base: 0, value: 20 })).toBe(1);
  });

  it('drops what is not a step', () => {
    expect(normalizeSteps([{ at: 0, label: 'Ok' }, { at: -1, label: 'Early' }, { label: 'No time' }, null, 'x', { at: 5, label: '' }]))
      .toEqual([{ at: 0, label: 'Ok' }]);
    expect(normalizeSteps(undefined)).toEqual([]);
  });
});
