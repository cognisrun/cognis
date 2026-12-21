import { atClock, daysUntil, zonedDay } from './clock';

export type SnoozePreset = 'hour' | 'evening' | 'morning' | 'next_week' | 'pick';

export interface SnoozeClocks {
  /** Minutes after midnight of the document's morning and evening times. */
  morning: number;
  evening: number;
}

export interface ResolvedSnooze {
  preset: Exclude<SnoozePreset, 'pick'>;
  at: number;
  /** For `morning`, whether the next morning is tomorrow (else later today, before dawn). */
  tomorrow: boolean;
}

const FIVE_MINUTES = 300_000;

/**
 * The instant each preset means at `now` in the document zone. In an hour rounds up
 * to the next five minutes; this evening is tomorrow's evening once it has passed;
 * the morning is the next one to come; next week is the next Monday's morning.
 */
export function resolveSnooze(preset: Exclude<SnoozePreset, 'pick'>, now: number, zone: string, clocks: SnoozeClocks): ResolvedSnooze {
  const today = zonedDay(now, zone);
  if (preset === 'hour') {
    return { preset, at: Math.ceil((now + 3_600_000) / FIVE_MINUTES) * FIVE_MINUTES, tomorrow: false };
  }
  if (preset === 'evening') {
    const tonight = atClock(today.day, clocks.evening, zone);
    return { preset, at: tonight > now ? tonight : atClock(today.day, clocks.evening, zone, 1), tomorrow: tonight <= now };
  }
  if (preset === 'morning') {
    const early = atClock(today.day, clocks.morning, zone);
    return early > now ? { preset, at: early, tomorrow: false } : { preset, at: atClock(today.day, clocks.morning, zone, 1), tomorrow: true };
  }
  return { preset, at: atClock(today.day, clocks.morning, zone, daysUntil(today.weekday, 1)), tomorrow: false };
}
