import type { WebConfigStatus } from '$lib/types/api';

export type EditableWebBackend = 'tavily' | 'brave' | 'searxng';

export interface WebBackendEditValue {
  backend: EditableWebBackend;
  enabled: boolean;
  apiKey: string;
  searxngUrl: string;
  searxngEngines: string;
  searxngCategories: string;
  searxngLanguage: string;
}

export function createWebBackendEditValue(
  backend: EditableWebBackend,
  config: WebConfigStatus
): WebBackendEditValue {
  return {
    backend,
    enabled: config[`${backend}_enabled`],
    apiKey: '',
    searxngUrl: config.searxng_url,
    searxngEngines: config.searxng_engines,
    searxngCategories: config.searxng_categories,
    searxngLanguage: config.searxng_language
  };
}

export function webBackendConfigured(
  backend: EditableWebBackend,
  config: WebConfigStatus
): boolean {
  return config[`${backend}_configured`];
}

export type WebSearchBackendName = 'browser' | 'searxng' | 'brave' | 'tavily' | 'direct';
export type WebFetchBackendName = 'direct' | 'browser' | 'tavily';
export type WebBackendAxis = 'search' | 'fetch';

export const WEB_SEARCH_BACKEND_NAMES: readonly WebSearchBackendName[] = [
  'browser',
  'searxng',
  'brave',
  'tavily',
  'direct'
];
export const WEB_FETCH_BACKEND_NAMES: readonly WebFetchBackendName[] = ['direct', 'browser', 'tavily'];

/** The configured order, limited to backends this page knows. */
export function knownWebBackendOrder<T extends string>(
  configured: readonly string[],
  names: readonly T[]
): T[] {
  return configured.filter((name): name is T => (names as readonly string[]).includes(name));
}

/** Known backends the order leaves out; they are never used until added back. */
export function excludedWebBackends<T extends string>(order: readonly T[], names: readonly T[]): T[] {
  return names.filter((name) => !order.includes(name));
}

/** Return a copy of a priority order with the item at `index` moved by `delta` positions. */
export function moveWebBackend<T>(order: readonly T[], index: number, delta: -1 | 1): T[] {
  const target = index + delta;
  const next = [...order];
  if (index < 0 || index >= next.length || target < 0 || target >= next.length) return next;
  [next[index], next[target]] = [next[target], next[index]];
  return next;
}

/** Whether a backend in the configured order is used, and why not when it is skipped. */
export function webBackendOrderStatus(
  backend: string,
  axis: WebBackendAxis,
  config: WebConfigStatus
): 'Active' | 'Disabled' | 'Not configured' {
  const available = axis === 'search' ? config.available_search_backends : config.available_fetch_backends;
  if (available.includes(backend)) return 'Active';
  if (backend === 'browser') return 'Disabled';
  if (backend === 'tavily' || backend === 'brave' || backend === 'searxng') {
    return webBackendConfigured(backend, config) ? 'Disabled' : 'Not configured';
  }
  return 'Disabled';
}

export type BrowserSearchEngine = 'google' | 'duckduckgo' | 'brave' | 'startpage';
export type HumanTimingIntensity = WebConfigStatus['browser_human_timing'];

export const BROWSER_SEARCH_ENGINE_NAMES: readonly BrowserSearchEngine[] = [
  'google',
  'duckduckgo',
  'brave',
  'startpage'
];
export const HUMAN_TIMING_INTENSITIES: readonly HumanTimingIntensity[] = ['off', 'low', 'normal', 'high'];

/** Browser search and time-budget settings as edited on the page. */
export interface BrowserSearchKnobs {
  engines: BrowserSearchEngine[];
  parallel: number;
  maxSessionsPerUser: number;
  sessionIdleSeconds: number;
  minIntervalSeconds: number;
  captchaCooldownSeconds: number;
  humanTiming: HumanTimingIntensity;
  searchBrowserBudgetSeconds: number;
  fetchPrimaryBudgetRatio: number;
}

/** Server defaults, shown until the web configuration has loaded. */
export function defaultBrowserSearchKnobs(): BrowserSearchKnobs {
  return {
    engines: [...BROWSER_SEARCH_ENGINE_NAMES],
    parallel: 2,
    maxSessionsPerUser: 4,
    sessionIdleSeconds: 900,
    minIntervalSeconds: 3,
    captchaCooldownSeconds: 1800,
    humanTiming: 'normal',
    searchBrowserBudgetSeconds: 75,
    fetchPrimaryBudgetRatio: 0.4
  };
}

export function browserSearchKnobsFrom(config: WebConfigStatus): BrowserSearchKnobs {
  return {
    engines: knownWebBackendOrder(config.browser_search_engines, BROWSER_SEARCH_ENGINE_NAMES),
    parallel: config.browser_search_parallel,
    maxSessionsPerUser: config.browser_search_max_sessions_per_user,
    sessionIdleSeconds: config.browser_search_session_idle_seconds,
    minIntervalSeconds: config.browser_search_min_interval_seconds,
    captchaCooldownSeconds: config.browser_search_captcha_cooldown_seconds,
    humanTiming: config.browser_human_timing,
    searchBrowserBudgetSeconds: config.search_browser_budget_seconds,
    fetchPrimaryBudgetRatio: config.fetch_primary_budget_ratio
  };
}

function knobPairs(knobs: BrowserSearchKnobs): [string, unknown][] {
  return [
    ['web.browser_search.engines', [...knobs.engines]],
    ['web.browser_search.parallel', Number(knobs.parallel)],
    ['web.browser_search.max_sessions_per_user', Number(knobs.maxSessionsPerUser)],
    ['web.browser_search.session_idle_seconds', Number(knobs.sessionIdleSeconds)],
    ['web.browser_search.min_interval_seconds', Number(knobs.minIntervalSeconds)],
    ['web.browser_search.captcha_cooldown_seconds', Number(knobs.captchaCooldownSeconds)],
    ['web.browser.human_timing', knobs.humanTiming],
    ['web.search_browser_budget_seconds', Number(knobs.searchBrowserBudgetSeconds)],
    ['web.fetch_primary_budget_ratio', Number(knobs.fetchPrimaryBudgetRatio)]
  ];
}

/**
 * Setting key and value pairs for the knobs edited since `saved` was loaded,
 * so saving the page never rewrites a value someone else changed meanwhile.
 */
export function browserSearchKnobSettings(
  knobs: BrowserSearchKnobs,
  saved: BrowserSearchKnobs
): [string, unknown][] {
  const previous = new Map(knobPairs(saved).map(([key, value]) => [key, JSON.stringify(value)]));
  return knobPairs(knobs).filter(([key, value]) => previous.get(key) !== JSON.stringify(value));
}

export function webBackendStatusLabel(
  backend: EditableWebBackend,
  config: WebConfigStatus
): string {
  if (!webBackendConfigured(backend, config)) return 'Not configured';
  return config[`${backend}_enabled`] ? 'Enabled' : 'Disabled';
}
