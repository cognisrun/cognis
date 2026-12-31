import { expect, test, type Page } from '@playwright/test';
import { DEFAULT_USER_PREFERENCES } from '../src/lib/user-preferences';

/** The Claude Code provider form with synthetic data; one screenshot per state, size and appearance. */

type Report = Record<string, unknown>;
const READY: Report = { state: 'ready', version: '2.1.0', message: 'Claude Code (2.1.0) is ready.' };
const INSTALLING: Report = { state: 'installing', message: 'The executor is installing Claude Code.' };
const OFFLINE: Report = {
  state: 'unusable', code: 'executor_offline',
  message: 'The executor is not connected. Start it and check its connection.'
};

/** The models that the controller's catalog offers for Claude Code. */
const CATALOG = ([
  ['claude-fable-5', 'Claude Fable 5', 1000000, 128000, 10.0, 50.0],
  ['claude-mythos-5', 'Claude Mythos 5', 1000000, 128000, 10.0, 50.0],
  ['claude-fable-5-2', 'Claude Fable 5.2', 1000000, 128000, 8.0, 40.0],
  ['claude-fable-5-1', 'Claude Fable 5.1', 1000000, 128000, 10.0, 50.0],
  ['claude-opus-4-8', 'Claude Opus 4.8', 1000000, 128000, 5.0, 25.0],
  ['claude-opus-5', 'Claude Opus 5', 1000000, 128000, 5.0, 25.0],
  ['claude-opus-5-6', 'Claude Opus 5.6', 1000000, 128000, 4.0, 20.0],
  ['claude-opus-5-5', 'Claude Opus 5.5', 1000000, 128000, 4.0, 20.0],
  ['claude-sonnet-5-6', 'Claude Sonnet 5.6', 1000000, 128000, 2.0, 10.0],
  ['claude-sonnet-5', 'Claude Sonnet 5', 1000000, 128000, 3.0, 15.0],
  ['claude-sonnet-5-5', 'Claude Sonnet 5.5', 1000000, 128000, 2.0, 10.0],
  ['claude-haiku-5-5', 'Claude Haiku 5.5', 1000000, 128000, 0.1, 0.5],
  ['claude-haiku-4-5', 'Claude Haiku 4.5', 200000, 32000, 1.0, 5.0],
  ['claude-sonnet-4-6', 'Claude Sonnet 4.6', 1000000, 128000, 3.0, 15.0]
] as const).map(([model_id, display_name, context_window, max_output_tokens, input_cost_per_mtok, output_cost_per_mtok]) => ({
  model_id, display_name, context_window, max_output_tokens, input_cost_per_mtok, output_cost_per_mtok,
  supports_tools: true, supports_streaming: true, supports_vision: true, supports_reasoning: true
}));

function executor(id: string, name: string, report: Report) {
  return {
    executor_id: id, name, executor_type: 'websocket', available: true, unavailable_reason: null, labels: { pool: 'models' },
    enabled_tools: [], enabled_tool_groups: [], config: { local_inference_enabled: true }, local_inference_enabled: true,
    ollama_management_enabled: false, ollama_port: 11434, ollama_endpoint: 'http://127.0.0.1:11434',
    local_inference_config_status: 'confirmed', status: 'active', runtime_state: 'active',
    desired_config_version: 1, applied_config_version: 1, runtime_metadata: { monitor_runtime_revision: 'first' },
    resource_snapshot: null, last_observed_at: '2026-01-05T10:00:00Z', is_default: false, shared: true, owner_email: null,
    created_at: null, updated_at: null,
    harnesses: [{ harness: 'claude_code', supported: true, version: null, code: null, can_retry: false, ...report }]
  };
}

function provider(shared: boolean, secretName = 'claude_code_token') {
  return {
    provider_id: 'claude-code', display_name: 'Claude Code', location: 'executor', backend: 'litellm', status: 'active',
    owner_email: shared ? null : 'owner@example.com', is_default: false, last_test: null, created_at: null, updated_at: null,
    models: [], config: {
      preset: 'claude_code', credential_kind: 'subscription_token', scope: shared ? 'system' : 'user',
      executor_labels: { pool: 'models' }, auth_config: { mode: 'secret', secret_name: secretName },
      default_model: 'claude-sonnet-5', models: [{
        model_id: 'claude-sonnet-5', display_name: 'Claude Sonnet 5', context_window: 200000, supports_tools: true,
        supports_streaming: true, supports_vision: true, supports_reasoning: true
      }]
    }
  };
}

async function open(page: Page, theme: 'light' | 'dark', options: { saved?: 'personal' | 'shared'; executors: ReturnType<typeof executor>[] }) {
  const state = { executors: options.executors, signIn: 'not_started', created: false as unknown };
  const errors: string[] = [];
  let socket: { send(data: string): void } | null = null;
  page.on('pageerror', (error) => errors.push(error.message));
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.theme = theme;
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    let json: unknown = [];
    if (path === '/api/auth/me') json = { email: 'owner@example.com', name: 'Owner', role: 'admin' };
    else if (path === '/api/auth/mfa') json = { enabled: false, policy: 'optional', recovery_codes_remaining: 0 };
    else if (path === '/api/health') json = { status: 'ok', services: {}, providers: {}, llm_available: true };
    else if (path === '/api/bootstrap-status') json = { has_users: true, needs_bootstrap: false };
    else if (path === '/api/v1/user-preferences') json = preferences;
    else if (path === '/api/v1/user-preferences/dock-open-items') json = { project_id: null, revision: 1, items: [] };
    else if (path === '/api/v1/dashboard/navigation-summary') json = {
      chat_groups: [], dashboard: { total: 0, critical: 0, warning: 0 }, schedules: 0, tasks: 0
    };
    else if (path.endsWith('/sidebar')) json = {
      agents: [], agent_direct_chats: [], context_types: ['web'],
      conversations: { items: [], next_cursor: null, has_more: false }, background_work: { items: [], truncated: false }
    };
    else if (path === '/api/v1/llm-providers' && route.request().method() === 'POST') {
      // The server names the credential of a subscription that signs in later.
      const body = route.request().postDataJSON();
      expect(body.config.auth_config.mode).toBe('secret');
      expect(body.config.auth_config.secret_name ?? '').toBe('');
      state.created = json = provider(false, 'claude_code_token_claude-code');
    }
    else if (path === '/api/v1/llm-providers') json = {
      items: options.saved ? [provider(options.saved === 'shared')] : state.created ? [state.created] : [], cursor: null, has_more: false
    };
    else if (path === '/api/v1/llm-providers/discover-models-preview') json = { models: CATALOG, default_model: 'claude-sonnet-5-6' };
    else if (path === '/api/v1/agents') json = { items: [], cursor: null, has_more: false };
    else if (path.startsWith('/api/v1/provider-monitor/')) json = {
      provider_id: 'claude-code', display_name: 'Claude Code', health_status: 'healthy',
      health_detail: 'An executor is ready; no request was made', health_checked_at: '2026-01-05T10:00:00Z',
      checked_at: '2026-01-05T10:00:00Z', next_refresh_at: null, error: null, alert_severity: null, stale: false,
      monitoring: { enabled: true, interval_minutes: 15, warning_percent: 20, critical_percent: 0 },
      usage: {
        provider_id: 'claude-code', ok: true, usage_url: null, source: 'anthropic_rate_limit_headers', fetched_at: '2026-01-05T10:00:00Z',
        plan_type: null, email: null, credits: null, spend_control: null, limit_reached: false, unavailable_reason: null,
        primary: { used_percent: 37, window_duration_mins: 300, resets_at: '2026-01-05T13:00:00Z', reset_after_seconds: null },
        secondary: { used_percent: 12, window_duration_mins: 10080, resets_at: '2026-01-11T10:00:00Z', reset_after_seconds: null }, additional_rate_limits: []
      }
    };
    else if (path === '/api/v1/provider-monitor') json = { items: [], cursor: null, has_more: false };
    else if (path === '/api/v1/executor/status') json = {
      executor_type: 'websocket', status: 'healthy', active_executors: 1, capabilities: {}, native_tools: [], available_executor_types: ['websocket']
    };
    else if (path === '/api/v1/executors') json = state.executors;
    else if (path.startsWith('/api/v1/llm-providers/claude-code/oauth/anthropic')) {
      if (path.endsWith('/start')) state.signIn = 'pending';
      if (path.endsWith('/complete')) state.signIn = 'authorized';
      json = {
        provider_id: 'claude-code', status: state.signIn, verification_url: null, redirect_uri: null, user_code: null,
        authorization_url: state.signIn === 'pending' ? `${new URL(route.request().url()).origin}/claude-sign-in` : null,
        interval: null, expires_at: null, token_expires_at: state.signIn === 'authorized' ? Date.UTC(2027, 2, 1, 12) / 1000 : null
      };
    }
    else if (path === '/api/v1/secrets') json = [
      { name: 'claude_code_token', scope: 'system', agent_id: null, description: null, revoked: false }
    ];
    await route.fulfill({ json });
  });
  await page.routeWebSocket('**/api/ws', (ws) => { socket = ws; ws.send(JSON.stringify({ type: 'authenticated' })); });
  await page.goto(`/settings?tab=providers${options.saved ? '&provider=claude-code' : ''}`);
  await expect(page.locator('html')).toHaveAttribute('data-resolved-theme', theme);
  await expect(page.getByText('Loading settings')).toHaveCount(0);
  if (options.saved) await expect(page.getByTestId('provider-usage-card')).toContainText('37% used');
  return {
    errors,
    report(id: string, report: Report) {
      state.executors = state.executors.map((item) => item.executor_id === id ? executor(id, item.name, report) : item);
      socket!.send(JSON.stringify({ type: 'executor_monitor_update', executor_id: id, applied_config_version: 1, details_revision: 'second' }));
    }
  };
}

async function capture(page: Page, name: string) {
  await expect(page.getByRole('heading', { name: 'LLM providers' })).toBeVisible();
  await page.evaluate(() => document.fonts.ready);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  // The page scrolls inside the app frame, so a full-page capture needs a viewport as tall as its content.
  const original = page.viewportSize()!;
  const hidden = await page.evaluate(() => Math.max(...[...document.querySelectorAll('main, main *')]
    .filter((element) => ['auto', 'scroll'].includes(getComputedStyle(element).overflowY))
    .map((element) => element.scrollHeight - element.clientHeight), 0));
  await page.setViewportSize({ width: original.width, height: original.height + hidden });
  await page.screenshot({ path: test.info().outputPath(`${name}-${test.info().project.name}.png`), scale: 'css', animations: 'disabled' });
  await page.setViewportSize(original);
}

for (const theme of ['light', 'dark'] as const) {
  test(`new Claude Code provider, ${theme}`, async ({ page }) => {
    const app = await open(page, theme, { executors: [executor('model-host', 'Model host', READY)] });
    await page.getByPlaceholder('My OpenAI').fill('Claude Code');
    await page.getByLabel('Provider type').selectOption('claude_code');
    await page.getByRole('combobox', { name: 'Executor', exact: true }).selectOption('model-host');
    await expect(page.getByTestId('harness-executor-model-host')).toContainText('Ready · 2.1.0');
    await expect(page.getByLabel('Default model')).toHaveValue('claude-sonnet-5-6');
    const models = page.getByTestId('provider-model-list');
    const remove = models.getByRole('button', { name: 'Remove' });
    await expect(models.getByText('14 models')).toBeVisible();
    await expect(remove.first()).toBeHidden();
    await capture(page, `new-provider-${theme}`);
    // By keyboard: the row follows the default model, and its controls follow the row.
    await page.getByLabel('Default model').focus();
    await page.keyboard.press('Tab');
    await expect(models.locator('summary').first()).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(remove).toHaveCount(14);
    await expect(remove.first()).toBeVisible();
    await expect(models.getByPlaceholder('Add model by ID...')).toBeVisible();
    await page.keyboard.press('Tab');
    await expect(models.getByRole('button', { name: 'Edit' }).first()).toBeFocused();
    await models.locator('summary').first().press('Space');
    await expect(remove.first()).toBeHidden();
    expect(app.errors).toEqual([]);
  });

  test(`installing, then ready without a reload, ${theme}`, async ({ page }) => {
    const app = await open(page, theme, { saved: 'personal', executors: [executor('model-host', 'Model host', INSTALLING)] });
    const row = page.getByTestId('harness-executor-model-host');
    await expect(row).toContainText('Installing');
    await capture(page, `installing-${theme}`);
    app.report('model-host', READY);
    await expect(row).toContainText('Ready · 2.1.0');
    await capture(page, `ready-${theme}`);
    expect(app.errors).toEqual([]);
  });

  test(`an executor that cannot be used, ${theme}`, async ({ page }) => {
    const app = await open(page, theme, {
      saved: 'personal', executors: [executor('model-host', 'Model host', READY), executor('workstation', 'Workstation', OFFLINE)]
    });
    await expect(page.getByTestId('harness-executor-workstation')).toContainText('The executor is not connected');
    await capture(page, `unusable-executor-${theme}`);
    expect(app.errors).toEqual([]);
  });

  test(`create a provider, then sign in with Claude, ${theme}`, async ({ page }) => {
    const app = await open(page, theme, { executors: [executor('model-host', 'Model host', READY)] });
    await page.getByPlaceholder('My OpenAI').fill('Claude Code');
    await page.getByLabel('Provider type').selectOption('claude_code');
    await page.getByRole('combobox', { name: 'Executor', exact: true }).selectOption('model-host');
    const signIn = page.getByTestId('claude-code-sign-in');
    await expect(signIn).toContainText('Save the provider, then sign in with Claude.');
    await page.getByRole('button', { name: 'Create provider' }).click();
    await signIn.getByRole('button', { name: 'Sign in with Claude' }).click();
    await signIn.getByLabel('Code from Claude').fill('synthetic-code#state');
    await signIn.getByRole('button', { name: 'Finish sign-in' }).click();
    await expect(signIn).toContainText(/Signed in with Claude\. The token works until .*2027/);
    expect(app.errors).toEqual([]);
  });

  test(`sign in with Claude, ${theme}`, async ({ page }) => {
    const app = await open(page, theme, { saved: 'personal', executors: [executor('model-host', 'Model host', READY)] });
    const signIn = page.getByTestId('claude-code-sign-in');
    await signIn.getByRole('button', { name: 'Sign in with Claude' }).click();
    await expect(signIn.getByRole('link', { name: 'Open Claude sign-in' })).toBeVisible();
    await capture(page, `sign-in-code-${theme}`);
    await signIn.getByLabel('Code from Claude').fill('synthetic-code#state');
    await signIn.getByRole('button', { name: 'Finish sign-in' }).click();
    await expect(signIn).toContainText(/Signed in with Claude\. The token works until .*2027/);
    await expect(signIn.getByRole('button', { name: 'Sign in again' })).toBeVisible();
    await capture(page, `signed-in-${theme}`);
    expect(app.errors).toEqual([]);
  });

  test(`shared subscription, ${theme}`, async ({ page }) => {
    const app = await open(page, theme, { saved: 'shared', executors: [executor('model-host', 'Model host', READY)] });
    await expect(page.getByTestId('harness-shared-note')).toContainText('Everyone on this instance');
    await capture(page, `shared-subscription-${theme}`);
    expect(app.errors).toEqual([]);
  });
}
