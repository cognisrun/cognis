/** The snooze presets of a dashboard row (kept apart from `notices.ts`, which the app shell imports). */
import { resolveSnooze } from '$lib/items/snooze';

export interface SnoozeOption { id: 'hour' | 'evening' | 'morning' | 'next_week'; label: string }

export const SNOOZE_OPTIONS: readonly SnoozeOption[] = [
  { id: 'hour', label: 'In an hour' },
  { id: 'evening', label: 'This evening' },
  { id: 'morning', label: 'Tomorrow morning' },
  { id: 'next_week', label: 'Next week' },
];

/** The instant a snooze preset ends, in the person's time zone; mornings at 08:00, evenings at 18:00. */
export function snoozeUntil(preset: SnoozeOption['id'], now: number, zone = Intl.DateTimeFormat().resolvedOptions().timeZone): string {
  return new Date(resolveSnooze(preset, now, zone, { morning: 8 * 60, evening: 18 * 60 }).at).toISOString();
}
