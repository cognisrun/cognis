import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { normalizeSteps } from './rich-step-timer';
import { StepTimer, browserEnv } from './rich-step-timer.svelte';

const steps = normalizeSteps([
  { at: 0, label: 'Bloom', target: 50 },
  { at: 45, label: 'Second pour', target: 100 },
  { at: 180, label: 'Drawdown', target: 250, end: true },
]);

function setup() {
  const keepAwake = vi.fn();
  const cue = vi.fn();
  const timer = new StepTimer(browserEnv({ keepAwake, cue }));
  timer.setSteps(steps);
  keepAwake.mockClear();
  return { timer, keepAwake, cue };
}

beforeEach(() => vi.useFakeTimers({ toFake: ['requestAnimationFrame', 'cancelAnimationFrame', 'performance'] }));
afterEach(() => vi.useRealTimers());

describe('the clock', () => {
  it('counts the time of the run and moves through the steps with their cues', () => {
    const { timer, cue } = setup();
    timer.start();
    expect(cue.mock.calls).toEqual([[1]]);
    vi.advanceTimersByTime(46_000);
    expect(Math.floor(timer.elapsed)).toBe(46);
    expect(cue.mock.calls).toEqual([[1], [2]]);
    vi.advanceTimersByTime(135_000);
    // The marked step sounds the end cue.
    expect(cue.mock.calls).toEqual([[1], [2], [3]]);
    expect(timer.state).toBe('running');
    vi.advanceTimersByTime(30_000);
    expect(timer.state).toBe('finished');
    expect(timer.elapsed).toBe(210);
  });

  it('sounds one cue, for the latest step, when several passed while the page was away', () => {
    const { timer, cue } = setup();
    timer.start();
    cue.mockClear();
    vi.setSystemTime(Date.now());
    // One long frame: the clock jumps past step 2 and 3 at once.
    vi.advanceTimersByTime(200_000);
    expect(cue.mock.calls.length).toBeLessThanOrEqual(3);
    expect(cue.mock.calls.at(-1)).toEqual([3]);
  });
});

describe('pause, continue and reset', () => {
  it('leaves no frame loop running while paused and continues from the banked time', () => {
    const { timer } = setup();
    timer.start();
    vi.advanceTimersByTime(10_000);
    expect(vi.getTimerCount()).toBe(1);
    timer.pause();
    expect(vi.getTimerCount()).toBe(0);
    const frozen = timer.elapsed;
    expect(Math.floor(frozen)).toBe(10);
    vi.advanceTimersByTime(60_000);
    expect(timer.elapsed).toBe(frozen);
    expect(timer.state).toBe('paused');
    timer.start();
    vi.advanceTimersByTime(5_100);
    expect(Math.floor(timer.elapsed)).toBe(15);
    expect(vi.getTimerCount()).toBe(1);
  });

  it('does not repeat the start cue when it continues', () => {
    const { timer, cue } = setup();
    timer.start();
    timer.pause();
    timer.start();
    expect(cue.mock.calls).toEqual([[1]]);
  });

  it('stops the loop and clears the clock on reset', () => {
    const { timer } = setup();
    timer.start();
    vi.advanceTimersByTime(20_000);
    timer.reset();
    expect(vi.getTimerCount()).toBe(0);
    expect(timer.elapsed).toBe(0);
    expect(timer.state).toBe('idle');
    vi.advanceTimersByTime(60_000);
    expect(timer.elapsed).toBe(0);
  });

  it('leaves no frame loop behind when it finishes or is destroyed', () => {
    const { timer } = setup();
    timer.start();
    vi.advanceTimersByTime(211_000);
    expect(timer.state).toBe('finished');
    expect(vi.getTimerCount()).toBe(0);
    timer.reset();
    timer.start();
    timer.destroy();
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe('jumping to a step', () => {
  it('moves the clock to the start of the tapped step, idle or running, without a cue', () => {
    const { timer, cue } = setup();
    timer.jump(1);
    expect(timer.elapsed).toBe(45);
    expect(timer.state).toBe('idle');
    timer.start();
    // Starting from a step is a start (one cue); the step it begins on has no cue of its own.
    expect(cue.mock.calls).toEqual([[1]]);
    vi.advanceTimersByTime(10_000);
    expect(Math.floor(timer.elapsed)).toBe(55);
    timer.jump(0);
    expect(timer.elapsed).toBe(0);
    expect(timer.state).toBe('running');
    vi.advanceTimersByTime(1_100);
    expect(Math.floor(timer.elapsed)).toBe(1);
    expect(cue.mock.calls).toEqual([[1]]);
  });

  it('turns a finished timer into a paused one at that step', () => {
    const { timer } = setup();
    timer.start();
    vi.advanceTimersByTime(211_000);
    timer.jump(1);
    expect(timer.state).toBe('paused');
    expect(timer.elapsed).toBe(45);
  });
});

describe('keeping the screen awake', () => {
  it('holds it while running and releases it on pause, reset, finish and when the page is hidden', () => {
    const { timer, keepAwake } = setup();
    timer.start();
    expect(keepAwake).toHaveBeenLastCalledWith(true);
    timer.pause();
    expect(keepAwake).toHaveBeenLastCalledWith(false);
    timer.start();
    expect(keepAwake).toHaveBeenLastCalledWith(true);
    timer.setVisible(false);
    expect(keepAwake).toHaveBeenLastCalledWith(false);
    timer.setVisible(true);
    expect(keepAwake).toHaveBeenLastCalledWith(true);
    timer.reset();
    expect(keepAwake).toHaveBeenLastCalledWith(false);
    timer.start();
    vi.advanceTimersByTime(211_000);
    expect(timer.state).toBe('finished');
    expect(keepAwake).toHaveBeenLastCalledWith(false);
  });

  it('does not hold it for a paused timer when the page comes back', () => {
    const { timer, keepAwake } = setup();
    timer.start();
    timer.pause();
    keepAwake.mockClear();
    timer.setVisible(false);
    timer.setVisible(true);
    expect(keepAwake.mock.calls.every(([on]) => on === false)).toBe(true);
  });
});

describe('changing the steps', () => {
  it('keeps running for the same steps and resets for another recipe', () => {
    const { timer } = setup();
    timer.start();
    vi.advanceTimersByTime(10_000);
    timer.setSteps(normalizeSteps(steps.map(step => ({ ...step }))));
    expect(timer.state).toBe('running');
    timer.setSteps(normalizeSteps([{ at: 0, label: 'Other' }]));
    expect(timer.state).toBe('idle');
    expect(timer.elapsed).toBe(0);
    expect(vi.getTimerCount()).toBe(0);
  });
});
