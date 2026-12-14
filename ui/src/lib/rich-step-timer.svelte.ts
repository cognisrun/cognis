import {
  currentStepIndex, endingIndex, stepsSignature, totalSeconds, type TimerStep,
} from '$lib/rich-step-timer';
import type { CueCount } from '$lib/rich-step-timer-cues';

export type TimerState = 'idle' | 'running' | 'paused' | 'finished';

export interface StepTimerEnv {
  now(): number;
  requestFrame(callback: () => void): number;
  cancelFrame(id: number): void;
  /** Keep the screen awake (true) or let it sleep (false). */
  keepAwake(on: boolean): void;
  cue(count: CueCount): void;
}

/**
 * The clock of one step timer. Elapsed time is the time banked by earlier runs plus the running
 * time of this one, so a paused or hidden timer loses nothing. One frame loop runs while the
 * timer runs; pausing, resetting and finishing end it, and a generation number makes a frame
 * that was already queued a no-op.
 */
export class StepTimer {
  state = $state<TimerState>('idle');
  /** Seconds on the clock, refreshed once per frame while running. */
  elapsed = $state(0);

  private steps: TimerStep[] = [];
  private signature = '';
  private banked = 0;
  private startedAt = 0;
  private frame: number | null = null;
  private generation = 0;
  private cuedIndex = -1;
  private visible = true;

  constructor(private readonly env: StepTimerEnv) {}

  /**
   * The steps to run. Another recipe resets the timer; the same steps (a changed scale, a new
   * evaluation) leave the clock alone.
   */
  setSteps(steps: TimerStep[]): void {
    const signature = stepsSignature(steps);
    const changed = signature !== this.signature;
    this.steps = steps;
    this.signature = signature;
    if (changed) this.reset();
  }

  start(): void {
    if (this.state === 'running' || !this.steps.length) return;
    if (this.state === 'finished') this.reset();
    const fresh = this.state === 'idle';
    this.state = 'running';
    this.startedAt = this.env.now();
    this.cuedIndex = currentStepIndex(this.steps, this.banked);
    if (fresh) this.env.cue(1);
    this.syncKeepAwake();
    this.loop();
  }

  pause(): void {
    if (this.state !== 'running') return;
    this.banked = this.clock();
    this.elapsed = this.banked;
    this.state = 'paused';
    this.stopLoop();
    this.env.keepAwake(false);
  }

  reset(): void {
    this.stopLoop();
    this.banked = 0;
    this.elapsed = 0;
    this.cuedIndex = -1;
    this.state = 'idle';
    this.env.keepAwake(false);
  }

  /** Move the clock to the start of a step (for a late start); a running timer keeps running. */
  jump(index: number): void {
    const step = this.steps[index];
    if (!step) return;
    this.banked = step.at;
    this.elapsed = step.at;
    this.startedAt = this.env.now();
    this.cuedIndex = currentStepIndex(this.steps, step.at);
    if (this.state === 'finished') this.state = 'paused';
  }

  /** The page was hidden or shown: a hidden page does not hold the screen awake. */
  setVisible(visible: boolean): void {
    this.visible = visible;
    this.syncKeepAwake();
  }

  destroy(): void {
    this.stopLoop();
    this.env.keepAwake(false);
  }

  private clock(): number {
    return this.banked + (this.env.now() - this.startedAt) / 1000;
  }

  private syncKeepAwake(): void {
    this.env.keepAwake(this.state === 'running' && this.visible);
  }

  private stopLoop(): void {
    this.generation++;
    if (this.frame !== null) this.env.cancelFrame(this.frame);
    this.frame = null;
  }

  private loop(): void {
    const generation = ++this.generation;
    const tick = () => {
      if (generation !== this.generation || this.state !== 'running') return;
      const total = totalSeconds(this.steps);
      const elapsed = this.clock();
      const index = currentStepIndex(this.steps, elapsed);
      // Several steps passed while the page was hidden sound as one cue, for the latest.
      if (index > this.cuedIndex) {
        this.cuedIndex = index;
        this.env.cue(index === endingIndex(this.steps) ? 3 : 2);
      }
      if (elapsed >= total) {
        this.banked = total;
        this.elapsed = total;
        this.state = 'finished';
        this.frame = null;
        this.env.keepAwake(false);
        return;
      }
      this.elapsed = elapsed;
      this.frame = this.env.requestFrame(tick);
    };
    this.frame = this.env.requestFrame(tick);
  }
}

/** The browser's clock and frame loop. */
export function browserEnv(parts: Pick<StepTimerEnv, 'keepAwake' | 'cue'>): StepTimerEnv {
  return {
    now: () => performance.now(),
    requestFrame: callback => requestAnimationFrame(callback),
    cancelFrame: id => cancelAnimationFrame(id),
    ...parts,
  };
}
