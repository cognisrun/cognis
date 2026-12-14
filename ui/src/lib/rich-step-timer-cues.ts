/**
 * Beeps and vibration of the step timer: one at the start, two at each step, three at the
 * end. The audio context is created from the Start tap, as browsers only allow sound after a
 * gesture, and is never reopened.
 */
export type CueCount = 1 | 2 | 3;

const BEEP_HZ = 880;
const LAST_BEEP_HZ = 1180;
const BEEP_SECONDS = 0.14;
const GAP_SECONDS = 0.09;

export interface CuePlayer {
  /** Call from a tap: opens (or resumes) the audio context. */
  prime(): void;
  play(count: CueCount): void;
}

export function createCuePlayer(): CuePlayer {
  let context: AudioContext | null = null;
  return {
    prime() {
      const Context = typeof window === 'undefined' ? undefined
        : window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
      if (!Context) return;
      context ??= new Context();
      void context.resume();
    },
    play(count) {
      if (typeof navigator !== 'undefined' && 'vibrate' in navigator) {
        navigator.vibrate(Array.from({ length: count * 2 - 1 }, (_, i) => (i % 2 === 0 ? 120 : 80)));
      }
      if (!context || context.state !== 'running') return;
      const start = context.currentTime + 0.02;
      for (let i = 0; i < count; i++) {
        const at = start + i * (BEEP_SECONDS + GAP_SECONDS);
        const oscillator = context.createOscillator();
        const gain = context.createGain();
        oscillator.frequency.value = i === count - 1 && count > 1 ? LAST_BEEP_HZ : BEEP_HZ;
        gain.gain.setValueAtTime(0.0001, at);
        gain.gain.exponentialRampToValueAtTime(0.25, at + 0.01);
        gain.gain.exponentialRampToValueAtTime(0.0001, at + BEEP_SECONDS);
        oscillator.connect(gain).connect(context.destination);
        oscillator.start(at);
        oscillator.stop(at + BEEP_SECONDS + 0.02);
      }
    },
  };
}
