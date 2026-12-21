import { getRichViewerContext } from './viewer-context';
import { resolveNumberFormat } from '$lib/rich-value-tone';

// Keep the author's civil date even when the viewer is across midnight.
export function editionStamp(value: unknown, locale?: string) {
  if (typeof value !== 'string') return '';
  const date = new Date(value.slice(0, 10) + 'T00:00:00Z');
  if (!Number.isFinite(date.getTime())) return '';
  const cs = locale?.startsWith('cs');
  const label = date.toLocaleDateString(cs ? 'cs-CZ' : 'en-GB', {
    weekday: 'long', day: 'numeric', month: cs ? 'long' : 'short', timeZone: 'UTC',
  });
  return `${label.replace(',', '')} · ${value.slice(11, 16)}`;
}

export function editionLanguage() {
  const viewer = getRichViewerContext();
  return () => !!resolveNumberFormat(viewer?.numberFormat(), undefined).locale?.startsWith('cs');
}

export function byline(card: Record<string, unknown>, cs: boolean) {
  const minutes = Math.floor((Date.parse(String(card.edition_at)) - Date.parse(String(card.published_at))) / 60000);
  const unit = minutes < 60 ? 'min' : minutes < 1440 ? 'h' : 'd';
  const age = `${Math.floor(minutes / (unit === 'min' ? 1 : unit === 'h' ? 60 : 1440))} ${unit}`;
  return [card.outlet, minutes >= 0 ? (cs ? `před ${age}` : `${age} ago`) : '', card.topic].filter(Boolean).join(' · ');
}
