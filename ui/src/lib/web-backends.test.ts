import { describe, expect, it } from 'vitest';

import type { WebConfigStatus } from '$lib/types/api';
import {
  browserSearchKnobSettings,
  browserSearchKnobsFrom,
  createWebBackendEditValue,
  excludedWebBackends,
  knownWebBackendOrder,
  moveWebBackend,
  WEB_FETCH_BACKEND_NAMES,
  webBackendConfigured,
  webBackendOrderStatus,
  webBackendStatusLabel
} from '$lib/web-backends';

function webConfig(overrides: Partial<WebConfigStatus> = {}): WebConfigStatus {
  return {
    backend: 'direct',
    search_backend: 'direct',
    fetch_backend: 'direct',
    search_backends: ['browser', 'searxng', 'brave', 'tavily', 'direct'],
    fetch_backends: ['direct', 'browser'],
    active_search_backends: ['searxng', 'direct'],
    active_fetch_backends: ['direct', 'browser'],
    browser_search_enabled: false,
    fetch_fallback_browser: true,
    browser_fetch_session_idle_seconds: 60,
    browser_fetch_wait_timeout_seconds: 30,
    browser_fetch_navigation_timeout_seconds: 60,
    browser_fetch_wait_until: 'domcontentloaded',
    browser_fetch_network_idle_after_dom_seconds: 3,
    browser_fetch_headed_fallback_enabled: false,
    browser_search_engines: ['startpage', 'google'],
    browser_search_parallel: 1,
    browser_search_max_sessions_per_user: 2,
    browser_search_session_idle_seconds: 600,
    browser_search_min_interval_seconds: 5,
    browser_search_captcha_cooldown_seconds: 3600,
    browser_human_timing: 'high',
    search_browser_budget_seconds: 60,
    fetch_primary_budget_ratio: 0.3,
    tavily_configured: true,
    tavily_enabled: false,
    brave_configured: false,
    brave_enabled: true,
    searxng_url: 'https://search.example.com',
    searxng_engines: 'google,bing',
    searxng_categories: 'general',
    searxng_language: 'en-US',
    searxng_configured: true,
    searxng_enabled: true,
    available_backends: ['browser', 'direct', 'searxng'],
    available_search_backends: ['direct', 'searxng'],
    available_fetch_backends: ['direct', 'browser'],
    ...overrides
  };
}

describe('web backend editor state', () => {
  it('preserves disabled configured state without exposing an API key', () => {
    const config = webConfig();

    expect(createWebBackendEditValue('tavily', config)).toMatchObject({
      backend: 'tavily',
      enabled: false,
      apiKey: ''
    });
    expect(webBackendConfigured('tavily', config)).toBe(true);
    expect(webBackendStatusLabel('tavily', config)).toBe('Disabled');
  });

  it('loads all editable SearXNG defaults', () => {
    const value = createWebBackendEditValue('searxng', webConfig());

    expect(value).toEqual({
      backend: 'searxng',
      enabled: true,
      apiKey: '',
      searxngUrl: 'https://search.example.com',
      searxngEngines: 'google,bing',
      searxngCategories: 'general',
      searxngLanguage: 'en-US'
    });
  });

  it('distinguishes missing configuration from a disabled backend', () => {
    const config = webConfig();

    expect(webBackendStatusLabel('brave', config)).toBe('Not configured');
    expect(webBackendConfigured('brave', config)).toBe(false);
  });
});

describe('web backend priority order', () => {
  it('moves a backend one step and ignores moves past either end', () => {
    const order = ['browser', 'searxng', 'direct'];

    expect(moveWebBackend(order, 1, -1)).toEqual(['searxng', 'browser', 'direct']);
    expect(moveWebBackend(order, 1, 1)).toEqual(['browser', 'direct', 'searxng']);
    expect(moveWebBackend(order, 0, -1)).toEqual(order);
    expect(moveWebBackend(order, 2, 1)).toEqual(order);
    expect(order).toEqual(['browser', 'searxng', 'direct']);
  });

  it('keeps backends the configured order leaves out excluded', () => {
    const order = knownWebBackendOrder(['direct', 'retired'], WEB_FETCH_BACKEND_NAMES);

    expect(order).toEqual(['direct']);
    expect(excludedWebBackends(order, WEB_FETCH_BACKEND_NAMES)).toEqual(['browser', 'tavily']);
  });

  it('explains why a backend in the order is skipped', () => {
    const config = webConfig();

    expect(webBackendOrderStatus('searxng', 'search', config)).toBe('Active');
    expect(webBackendOrderStatus('browser', 'search', config)).toBe('Disabled');
    expect(webBackendOrderStatus('tavily', 'search', config)).toBe('Disabled');
    expect(webBackendOrderStatus('brave', 'search', config)).toBe('Not configured');
    expect(webBackendOrderStatus('browser', 'fetch', config)).toBe('Active');
  });
});

describe('browser search settings', () => {
  it('saves only the knobs edited since the page loaded', () => {
    const saved = browserSearchKnobsFrom(webConfig());
    const knobs = browserSearchKnobsFrom(webConfig());
    knobs.parallel = '3' as unknown as number; // number inputs can hand back strings
    knobs.minIntervalSeconds = '5' as unknown as number; // unchanged value as a string
    knobs.engines = ['google', 'startpage'];
    knobs.humanTiming = 'low';

    expect(Object.fromEntries(browserSearchKnobSettings(knobs, saved))).toEqual({
      'web.browser_search.engines': ['google', 'startpage'],
      'web.browser_search.parallel': 3,
      'web.browser.human_timing': 'low'
    });
    expect(browserSearchKnobSettings(saved, saved)).toEqual([]);
  });
});
