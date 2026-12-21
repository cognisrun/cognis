import type { CodexUsageWindow } from '$lib/types/api';

/** Name of a provider rate-limit window by its duration; `compact` is the short form. */
export function usageWindowName(
  window: Pick<CodexUsageWindow, 'window_duration_mins'>,
  position: 'primary' | 'secondary',
  compact = true,
): string {
  const minutes = window.window_duration_mins ?? 0;
  if (minutes === 300) return compact ? '5-hour' : '5-hour rolling limit';
  if (minutes >= 10080) return compact ? 'Weekly' : 'Weekly rolling limit';
  if (minutes >= 1440) return compact ? 'Long-term' : 'Long-term rolling limit';
  return position === 'primary' ? 'Short-term' : 'Secondary';
}
