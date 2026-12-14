import { chartPaletteColors } from '$lib/rich-data';
import { CHART_HUE_TOKENS } from '$lib/rich-chart-colors';
import '$lib/components/rich/rich-chart-hues.css';
import type { CustomFrameTheme } from './bridge';

/** Stable `--cognis-*` names for the document tokens a custom view may use. */
const COLORS: Record<string, string> = {
  '--cognis-surface': '--rich-surface-solid',
  '--cognis-surface-raised': '--rich-surface-raised',
  '--cognis-text': '--rich-text',
  '--cognis-text-secondary': '--rich-text-secondary',
  '--cognis-muted': '--rich-muted',
  '--cognis-line': '--rich-line',
  '--cognis-accent': '--rich-accent',
  '--cognis-positive': '--rich-tone-success-fg',
  '--cognis-warning': '--rich-tone-warning-fg',
  '--cognis-critical': '--rich-tone-danger-fg',
  '--cognis-info': '--rich-tone-info-fg',
};

/** The theme's hue tokens (violet, rose, ...) as `--cognis-hue-<token>`, so a view marks a kind as the lists do. */
const HUE_PREFIX = '--cognis-hue-';

/** Resolve the viewer's current theme to concrete values; the frame cannot read the parent's CSS. */
export function customFrameTheme(element: HTMLElement): CustomFrameTheme {
  const mode = element.closest('[data-viewer-theme]')?.getAttribute('data-viewer-theme') === 'light' ? 'light' : 'dark';
  const probe = document.createElement('span');
  probe.style.display = 'none';
  element.append(probe);
  const tokens: Record<string, string> = {};
  try {
    for (const [name, source] of Object.entries(COLORS)) {
      probe.style.color = `var(${source})`;
      tokens[name] = getComputedStyle(probe).color;
    }
    for (const hue of CHART_HUE_TOKENS) {
      probe.style.color = `rgb(var(--chart-hue-${hue}))`;
      tokens[HUE_PREFIX + hue] = getComputedStyle(probe).color;
    }
    const style = getComputedStyle(element);
    for (const [name, source] of [['--cognis-font-sans', '--rich-font-sans'], ['--cognis-font-mono', '--rich-font-mono'], ['--cognis-radius', '--rich-radius-md']]) {
      const value = style.getPropertyValue(source).trim();
      if (value) tokens[name] = value;
    }
  } finally {
    probe.remove();
  }
  const series = [...chartPaletteColors('default')];
  series.forEach((color, index) => { tokens[`--cognis-series-${index + 1}`] = color; });
  return { mode, tokens, series };
}
