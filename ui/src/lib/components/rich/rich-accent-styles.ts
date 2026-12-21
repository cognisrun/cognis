// Loaded only by documents that can have an accent: the hue tokens' theme renditions, the accent rules,
// and the logic that resolves and applies the accent, so the chat's critical path carries none of it.
import { CHART_HUE_TOKENS } from '$lib/rich-chart-colors';
import type { RichLiveTheme } from '$lib/rich-deliverable';
import './rich-chart-hues.css';
import './rich-accent.css';

const HEX = /^#[0-9a-fA-F]{6}$/;
const isToken = (value: unknown): value is string => (CHART_HUE_TOKENS as readonly string[]).includes(value as string);

/** `viewer_identity.accent`, else the hue the server derived from an image icon at write time; "none" turns it off. */
function resolveAccent(identity: Record<string, unknown>, manifest?: Record<string, Record<string, unknown>>): string | null {
  const accent = identity.accent;
  if (accent === 'none') return null;
  if (isToken(accent) || (typeof accent === 'string' && HEX.test(accent))) return accent;
  const icon = identity.icon as { key?: unknown } | undefined;
  const derived = typeof icon?.key === 'string' ? manifest?.[icon.key]?.dominant_hue : undefined;
  return isToken(derived) ? derived : null;
}

/**
 * Marks viewer roots with their document's accent. The hue tokens hold RGB channels that each theme renders
 * in its own shade, so a token becomes `rgb(var(--chart-hue-<token>))`; an exact colour renders as written.
 */
export function applyAccent(roots: (HTMLElement | null | undefined | false)[], identity: Record<string, unknown>,
  manifest?: Record<string, Record<string, unknown>>, live?: RichLiveTheme | null) {
  // A live theme's accent replaces the authored one; its other fields shape the app band.
  const accent = resolveAccent(live?.accent ? { ...identity, accent: live.accent } : identity, manifest);
  const end = accent && typeof live?.accent_end === 'string' && HEX.test(live.accent_end) ? live.accent_end : '';
  for (const root of roots) {
    if (!root) continue;
    if (accent) root.setAttribute('data-doc-accent', identity.header === 'plain' ? 'plain' : 'tint');
    else root.removeAttribute('data-doc-accent');
    root.style.setProperty('--doc-accent', accent && (HEX.test(accent) ? accent : `rgb(var(--chart-hue-${accent}))`) || '');
    root.style.setProperty('--doc-accent-end', end);
    if (accent && live?.band_tone === 'dark') root.setAttribute('data-band-tone', 'dark');
    else root.removeAttribute('data-band-tone');
  }
}

/**
 * Evaluates the open document again when its theme asks (a minute apart at least, six hours at most), so a
 * time-of-day accent and the blocks that follow it change without a reload. Returns the cancel.
 */
export function scheduleThemeRefresh(live: RichLiveTheme | null, refresh: () => unknown): (() => void) | undefined {
  const due = live?.refresh_at ? Date.parse(live.refresh_at) : NaN;
  if (!Number.isFinite(due)) return undefined;
  const timer = setTimeout(refresh, Math.min(6 * 3600_000, Math.max(60_000, due - Date.now())));
  return () => clearTimeout(timer);
}
