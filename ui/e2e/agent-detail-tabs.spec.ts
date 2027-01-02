import { expect, test, type Page } from '@playwright/test';

test.use({
  serviceWorkers: 'block',
  // Static preview lacks the controller's generated CSP hashes for bootstrap.
  // This suite exercises mocked editor behavior, not the deployment CSP.
  bypassCSP: process.env.COGNIS_E2E_STATIC_PREVIEW === '1',
});

async function editorFixture(page: Page, overrides: Record<string, unknown> = {}) {
  let agent: Record<string, unknown> = {
    agent_id: 'editor-agent', name: 'Editor agent', owner_email: 'owner@cognis.local',
    agent_type: 'primary', status: 'draft', personality_synced: true,
    is_system: false, is_readonly_for_caller: false, is_shared_with_me: false,
    tools: {}, permissions: {}, execution: {}, llm_config: {}, agent_profiles: {},
    avatar_url: '/agent-photo.svg',
    ...overrides,
  };
  let hookAssignments: Record<string, unknown>[] = [];
  await page.route('**/agent-photo.svg', route => route.fulfill({
    contentType: 'image/svg+xml',
    body: '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" rx="16" fill="#075985"/><text x="32" y="41" text-anchor="middle" fill="white" font-size="24">EA</text></svg>',
  }));
  const requests: string[] = [];
  const saves: Record<string, unknown>[] = [];
  const errors: string[] = [];
  page.on('pageerror', error => { errors.push(error.message); console.error(error.stack); });
  page.on('console', message => { if (message.type() === 'error') console.error(message.text()); });
  await page.route((url) => url.pathname.startsWith('/api/'), async route => {
    const path = new URL(route.request().url()).pathname;
    const method = route.request().method();
    requests.push(`${method} ${path}`);
    let body: unknown = [];
    if (path === '/api/auth/me') body = { email: 'owner@cognis.local', name: 'Owner', role: 'user' };
    else if (path === '/api/health') body = { status: 'ok', services: {}, llm_available: true };
    else if (path === '/api/bootstrap-status') body = { has_users: true, needs_bootstrap: false };
    else if (path === '/api/v1/dashboard/navigation-summary') body = {
      chat_groups: [], dashboard: { total: 0, critical: 0, warning: 0 }, schedules: 0, tasks: 0,
    };
    else if (path === '/api/v1/agents') body = { items: [agent], cursor: null, has_more: false };
    else if (path === '/api/v1/agents/editor-agent') {
      if (method === 'PUT') {
        const payload = route.request().postDataJSON();
        saves.push(payload);
        agent = { ...agent, ...payload };
      }
      body = agent;
    } else if (path === '/api/v1/agents/editor-agent/activate') {
      agent = { ...agent, status: 'active' };
      body = agent;
    } else if (path === '/api/v1/agents/editor-agent/projects') {
      body = [{ project_id: 'editor-project', project_name: 'Engineering', executor_scope: 'owner_executor' }];
    } else if (path === '/api/v1/hooks') body = { items: [{
      hook_id: 'system:recall-reminder', name: 'Recall relevant memories', bundled: true,
    }] };
    else if (path === '/api/v1/agents/editor-agent/hooks') {
      if (method === 'PUT') {
        body = route.request().postDataJSON();
        hookAssignments = [body as Record<string, unknown>];
      } else body = { items: hookAssignments };
    }
    else if (path.endsWith('/memory-backends')) body = { items: [{
      id: 'mnemory', display_name: 'Mnemory', description: 'Persistent personal and agent memory.',
      defaults: { mode: 'full_auto' }, merge_semantics: 'shallow_field_override',
      modes: [{ id: 'full_auto', label: 'Full auto', description: 'Automatic recall and remembering.',
        recommended_for: 'Personal assistants and long-lived general agents.', tooltip: '',
        behavior: { core_bootstrap: true, auto_recall: true, auto_remember: true, tools: true },
      }],
    }] };
    else if (path === '/api/v1/agents/effective-tools/preview') body = { configured_state: { tools: [
      { name: 'read', tool_id: 'read', category: 'filesystem', description: 'Read files', source: { type: 'builtin' } },
    ] } };
    else if (path === '/api/v1/inference-routes') body = { routes: [] };
    else if (path === '/api/v1/agents/context-window-preview') body = {
      provider_id: null, model: 'fixture-model', catalog_context_window: 200000, catalog_max_input_tokens: null,
      minimum_context_window_limit: 32000, slider_min_tokens: 32000, slider_step_tokens: 8000, anchors: [],
      no_effect_from_limit: null, options: [{
        context_window_limit: null, effective_context_window: 200000, available_prompt_tokens: 180000,
        trigger_tokens: 153000, cross_turn_target_tokens: 45000, within_turn_target_tokens: 63000,
      }],
    };
    else if (path === '/api/v1/user-preferences/dock-open-items') body = { project_id: null, revision: 0, items: [] };
    else if (path === '/api/v1/tts/voices') body = {
      provider_id: 'fixture-tts', model: 'fixture-speech', default_voice: '', voices: [],
    };
    else if (path.endsWith('/sidebar')) body = {
      agents: [agent], agent_direct_chats: [], context_types: ['web'],
      conversations: { items: [], next_cursor: null, has_more: false },
      background_work: { items: [], truncated: false },
    };
    else if (path === '/api/v1/workflows' || path === '/api/v1/llm-providers') body = { items: [], cursor: null, has_more: false };
    await route.fulfill({ json: body });
  });
  await page.routeWebSocket('**/api/ws', ws => ws.send(JSON.stringify({ type: 'authenticated' })));
  const change = (values: Record<string, unknown>) => { agent = { ...agent, ...values }; };
  return { requests, saves, errors, change };
}

for (const width of [1440, 390]) {
  test(`guardrails None hides provider options and preserves analytics at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 1000 });
    const fixture = await editorFixture(page, {
      capabilities: {
        guardrails_backend: 'intaris', analytics_enabled: true,
        intaris_evaluation: 'strict', approval_mode: 'unattended',
        minimum_outcome: 'escalate', maximum_outcome: 'escalate',
        escalation_timeout_seconds: 120
      },
      permissions: { tool_permissions: { read: 'deny' } }
    });
    await page.goto('/agents/editor-agent');
    await page.getByRole('tab', { name: 'Providers & models', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Refresh speech voices', exact: true })).toBeVisible();
    const card = page.getByRole('heading', { name: 'Guardrails', exact: true }).locator('..');
    const backend = card.getByRole('combobox', { name: /^Guardrails backend/ });
    const analytics = card.getByRole('checkbox', { name: /Session analytics/ });
    const evaluation = card.getByRole('combobox', { name: /^Intaris evaluation/ });
    const approvals = card.getByRole('combobox', { name: /^Approvals/ });
    const timeout = card.getByRole('spinbutton', { name: /^Escalation timeout/ });
    await expect(evaluation).toHaveValue('strict');
    await expect(approvals).toHaveValue('unattended');
    await expect(timeout).toHaveValue('120');
    // Keep the expanded card clear of sticky chrome in the narrow capture.
    if (width === 390) await page.setViewportSize({ width, height: 1400 });
    await card.evaluate((element) => element.scrollIntoView({ block: 'center' }));
    await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
    const cardBox = await card.boundingBox();
    const tabsBox = await page.getByRole('tab', { name: 'Providers & models', exact: true }).boundingBox();
    const saveBox = await page.getByRole('button', { name: 'Save changes', exact: true }).boundingBox();
    expect(cardBox!.y).toBeGreaterThanOrEqual(tabsBox!.y + tabsBox!.height);
    expect(cardBox!.y + cardBox!.height).toBeLessThanOrEqual(saveBox!.y);
    await card.screenshot({ path: testInfo.outputPath(`guardrails-intaris-${width}.png`) });
    if (width === 390) await page.setViewportSize({ width, height: 1000 });
    await backend.selectOption('none');
    await expect(evaluation).toHaveCount(0);
    await expect(approvals).toHaveCount(0);
    await expect(card.getByText('Advanced evaluation controls')).toHaveCount(0);
    await expect(timeout).toHaveCount(0);
    await expect(card.getByRole('combobox')).toHaveCount(1);
    await expect(analytics).toBeEnabled();
    await backend.selectOption('intaris');
    await expect(evaluation).toHaveValue('strict');
    await expect(approvals).toHaveValue('unattended');
    await expect(timeout).toHaveValue('120');
    await timeout.fill('0');
    await backend.selectOption('none');
    await analytics.uncheck();
    await card.evaluate((element) => element.scrollIntoView({ block: 'center' }));
    await card.screenshot({ path: testInfo.outputPath(`guardrails-none-${width}.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.getByRole('button', { name: 'Save changes', exact: true }).click();
    await expect.poll(() => fixture.saves.length).toBe(1);
    expect(fixture.saves[0].capabilities).toMatchObject({
      guardrails_backend: 'none', analytics_enabled: false
    });
    for (const key of ['minimum_outcome', 'maximum_outcome', 'escalation_timeout_seconds']) {
      expect(fixture.saves[0].capabilities).not.toHaveProperty(key);
    }
    expect(fixture.saves[0].permissions).toMatchObject({ tool_permissions: { read: 'deny' } });
    await page.reload();
    await page.getByRole('tab', { name: 'Providers & models', exact: true }).click();
    await expect(backend).toHaveValue('none');
    await expect(analytics).not.toBeChecked();
    await expect(evaluation).toHaveCount(0);
    await backend.selectOption('intaris');
    await expect(evaluation).toHaveValue('strict');
    await expect(approvals).toHaveValue('ask');
    await card.getByText('Advanced evaluation controls').click();
    await expect(card.getByRole('combobox', { name: /^Minimum evaluation outcome/ })).toHaveValue('');
    await expect(card.getByRole('combobox', { name: /^Maximum evaluation outcome/ })).toHaveValue('');
    await expect(timeout).toHaveValue('');
    expect(fixture.errors).toEqual([]);
  });

  test(`analytics is independent of guardrails and survives reload at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 1000 });
    const fixture = await editorFixture(page);
    await page.goto('/agents/editor-agent');
    await page.getByRole('tab', { name: 'Providers & models', exact: true }).click();
    const analytics = page.getByRole('checkbox', { name: /Session analytics/ });
    await expect(analytics).toBeChecked();
    const backend = page.getByRole('combobox', { name: /^Guardrails backend/ });
    await backend.selectOption('none');
    await expect(analytics).toBeEnabled();
    await analytics.uncheck();
    await page.getByRole('button', { name: 'Save changes', exact: true }).click();
    await expect.poll(() => fixture.saves.length).toBe(1);
    expect(fixture.saves[0].capabilities).toMatchObject({
      analytics_enabled: false, guardrails_backend: 'none',
    });
    await page.reload();
    await page.getByRole('tab', { name: 'Providers & models', exact: true }).click();
    await expect(analytics).not.toBeChecked();
    await expect(backend).toHaveValue('none');
    await expect(page.getByRole('button', { name: 'Refresh speech voices', exact: true })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    expect(fixture.errors).toEqual([]);
    await page.screenshot({ path: testInfo.outputPath('analytics-mocked.png'), fullPage: true });
  });

  test(`startup Auto settings save and reload at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 1000 });
    const fixture = await editorFixture(page);
    await page.goto('/agents/editor-agent');
    await page.getByRole('tab', { name: /^Profiles/ }).click();
    const enabled = page.getByRole('checkbox', { name: /Automatically select a startup profile/ });
    const confidence = page.getByRole('spinbutton', { name: /Auto selection minimum confidence/ });
    await expect(enabled).toBeChecked();
    await expect(confidence).toHaveValue('0.55');
    await enabled.uncheck();
    await confidence.fill('0.95');
    await page.getByRole('button', { name: 'Save changes', exact: true }).click();
    await expect.poll(() => fixture.saves.length).toBe(1);
    expect((fixture.saves[0].execution as Record<string, unknown>).auto_profile_selection).toEqual({
      enabled: false, min_confidence: 0.95,
    });
    await page.reload();
    await page.getByRole('tab', { name: /^Profiles/ }).click();
    await expect(enabled).not.toBeChecked();
    await expect(confidence).toHaveValue('0.95');
    expect(fixture.errors).toEqual([]);
  });

  test(`Rules evaluation offers a preset and saves it at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 1000 });
    const fixture = await editorFixture(page, {
      capabilities: { guardrails_backend: 'intaris', intaris_evaluation: 'balanced', approval_mode: 'unattended' },
    });
    await page.goto('/agents/editor-agent');
    await page.getByRole('tab', { name: 'Providers & models', exact: true }).click();
    const card = page.getByRole('heading', { name: 'Guardrails', exact: true }).locator('..');
    const preset = card.getByRole('combobox', { name: /^Preset/ });
    await expect(preset).toHaveCount(0);
    await card.getByRole('combobox', { name: /^Intaris evaluation/ }).selectOption('rules');
    await expect(preset).toHaveValue('balanced');
    await preset.selectOption('cautious');
    await expect(card.getByText(/commands, installs and the network ask first/)).toBeVisible();
    if (width === 390) await page.setViewportSize({ width, height: 1400 });
    for (const colorScheme of ['light', 'dark'] as const) {
      await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
      await card.evaluate((element) => element.scrollIntoView({ block: 'center' }));
      await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
      await card.screenshot({ path: testInfo.outputPath(`guardrails-rules-${width}-${colorScheme}.png`) });
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.getByRole('button', { name: 'Save changes', exact: true }).click();
    await expect.poll(() => fixture.saves.length).toBe(1);
    expect(fixture.saves[0].capabilities).toMatchObject({ intaris_evaluation: 'rules', guardrails_preset: 'cautious' });
    await page.reload();
    await page.getByRole('tab', { name: 'Providers & models', exact: true }).click();
    await expect(preset).toHaveValue('cautious');
    expect(fixture.errors).toEqual([]);
  });
}

test('new chat distinguishes Auto, Default and explicit manual profiles', async ({ page }) => {
  await editorFixture(page, {
    status: 'active',
    agent_profiles: {
      routine: { description: 'Routine work.', enabled: true, agent_switchable: true },
      manual: { description: 'Manual only.', enabled: true, agent_switchable: false },
    },
    default_agent_profile_id: 'routine',
  });
  const requests: Record<string, unknown>[] = [];
  await page.route('**/api/v1/conversations', async (route) => {
    if (route.request().method() === 'POST') {
      requests.push(route.request().postDataJSON());
      // Keep this mocked form on screen while verifying each creation policy.
      await route.fulfill({ status: 409, json: { detail: 'Creation captured by browser fixture.' } });
    } else {
      await route.fulfill({ json: [] });
    }
  });
  await page.goto('/chat/new?agent=editor-agent');
  const profile = page.getByRole('combobox', { name: /Agent profile/ });
  const create = page.getByRole('button', { name: 'Create conversation', exact: true });
  await expect(profile).toHaveValue('mode:auto');
  await create.click();
  await expect.poll(() => requests.length).toBe(1);
  expect(requests[0].agent_profile_id).toBeNull();
  expect(requests[0].agent_profile_mode).toBeNull();
  await profile.selectOption('mode:default');
  await create.click();
  await expect.poll(() => requests.length).toBe(2);
  expect(requests[1].agent_profile_mode).toBe('default');
  await profile.selectOption('profile:manual');
  await create.click();
  await expect.poll(() => requests.length).toBe(3);
  expect(requests[2].agent_profile_id).toBe('manual');
  expect(requests[2].agent_profile_mode).toBeNull();
});

test('agent execution settings no longer expose automatic workflow selection', async ({ page }) => {
  const fixture = await editorFixture(page);
  await page.goto('/agents/editor-agent');
  await page.getByRole('tab', { name: 'Workflows', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Execution settings', exact: true })).toBeVisible();
  await expect(page.getByRole('combobox', { name: 'Default workflow', exact: true })).toHaveCount(0);
  await expect(page.getByRole('combobox', { name: 'Selection mode', exact: true })).toHaveCount(0);
  await expect(page.getByRole('heading', { name: 'Available workflows', exact: true })).toHaveCount(0);
  await page.getByRole('tab', { name: 'Identity', exact: true }).click();
  await page.getByPlaceholder('Research Assistant').fill('Explicit workflow agent');
  await page.getByRole('button', { name: 'Save changes', exact: true }).click();
  await expect.poll(() => fixture.saves.length).toBe(1);
  const execution = fixture.saves[0].execution as Record<string, unknown>;
  for (const key of ['available_workflow_ids', 'default_workflow_id', 'workflow_selection_mode']) {
    expect(execution).not.toHaveProperty(key);
  }
  expect(fixture.errors).toEqual([]);
});

for (const width of [390, 1440]) for (const colorScheme of ['light', 'dark'] as const) {
  test(`the owner chooses where the agent works for others at ${width}px in ${colorScheme}`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 1000 });
    await page.emulateMedia({ colorScheme });
    const byAgent = {
      when: { audience: ['contacts'] }, executor_id: 'exec-isolated',
      additional_executors: [{ executor_id: 'exec-browser' }],
    };
    const fixture = await editorFixture(page, {
      execution: { executor_id: 'exec-home', executor_rules: [byAgent] },
    });
    await page.route('**/api/v1/executors', route => route.fulfill({ json: [
      { executor_id: 'exec-home', name: 'Home server', labels: { zone: 'home' }, available: true },
      { executor_id: 'exec-isolated', name: 'Isolated', labels: { zone: 'isolated' }, available: true },
      { executor_id: 'exec-browser', name: 'Browser', labels: { zone: 'browser' }, available: false },
    ].map(executor => ({ executor_type: 'websocket', ...executor })) }));
    await page.goto('/agents/editor-agent');
    await page.getByRole('tab', { name: 'Access & delegation', exact: true }).click();
    const section = page.getByRole('region', { name: 'When working for others' });
    const shared = section.getByRole('combobox', { name: 'Executor for people it is shared with' });
    const federated = section.getByRole('combobox', { name: 'Executor for people and programs elsewhere' });
    const contacts = section.getByRole('combobox', { name: 'Executor for contacts' });
    await expect(shared).toHaveValue('');
    await expect(contacts.locator('option:checked')).toHaveText('Isolated + 1 more');
    await expect(section.getByText('Set up by an agent. It can also use Browser.')).toBeVisible();
    await federated.selectOption({ label: 'Label zone=isolated' });
    await section.evaluate((element) => element.scrollIntoView({ block: 'center' }));
    await page.screenshot({ path: testInfo.outputPath(`for-others-page-${width}-${colorScheme}.png`) });
    await section.screenshot({ path: testInfo.outputPath(`for-others-${width}-${colorScheme}.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    // An agent changes its rule while the page is open. Saving keeps that change.
    const changedByAgent = { ...byAgent, executor_id: 'exec-browser', additional_executors: [] };
    fixture.change({ execution: { executor_id: 'exec-home', executor_rules: [changedByAgent] } });
    await page.getByRole('button', { name: 'Save changes', exact: true }).click();
    await expect.poll(() => fixture.saves.length).toBe(1);
    expect((fixture.saves[0].execution as Record<string, unknown>).executor_rules).toEqual([
      changedByAgent, { when: { audience: ['federated'] }, executor_selector: { zone: 'isolated' } },
    ]);
    await shared.selectOption({ label: 'Browser' });
    // The agent's change shows too: its rule names the same executor, which is offline.
    await expect(section.getByText('Not available now.')).toHaveCount(2);
    expect(fixture.errors).toEqual([]);
  });
}

for (const width of [390, 1440]) {
  test(`agent settings stay under one tab bar and preserve drafts at ${width}px`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width, height: 1000 });
    const fixture = await editorFixture(page);
    await page.goto('/agents/editor-agent');
    const name = page.getByPlaceholder('Research Assistant');
    await expect(name).toBeVisible();
    const headerAvatar = page.locator('main header').getByRole('img', { name: 'Editor agent' });
    await expect(headerAvatar).toBeVisible();
    await expect(headerAvatar).toHaveJSProperty('naturalWidth', 64);
    await page.screenshot({ path: testInfo.outputPath(`header-${width}.png`) });
    await page.getByRole('tab', { name: 'Providers & models', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Memory', exact: true })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Guardrails', exact: true })).toBeVisible();
    await expect(page.getByRole('combobox', { name: /^Minimum evaluation outcome/ })).not.toBeVisible();
    await page.screenshot({ path: testInfo.outputPath(`providers-${width}.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.getByRole('tab', { name: 'Identity', exact: true }).click();
    const save = page.getByRole('button', { name: 'Save changes', exact: true });
    await expect(save).toBeDisabled();
    expect(fixture.requests.some(request => /\/hooks$|\/projects$|\/shares$|effective-tools/.test(request))).toBe(false);
    await expect(page.getByRole('tablist', { name: 'Agent configuration' })).toHaveCount(1);
    await name.fill('Draft identity');
    await expect(save).toBeEnabled();
    await page.getByRole('button', { name: 'Activate', exact: true }).click();
    await expect(page.getByRole('button', { name: 'Suspend', exact: true })).toBeVisible();
    await expect(name).toHaveValue('Draft identity');
    const identityTab = page.getByRole('tab', { name: 'Identity', exact: true });
    await identityTab.focus();
    await page.keyboard.press('End');
    const collaboration = page.getByRole('tab', { name: 'Collaboration', exact: true });
    await expect(collaboration).toHaveAttribute('aria-selected', 'true');
    await expect(collaboration).toBeFocused();
    await expect(page.getByRole('heading', { name: 'Project assignments' })).toBeVisible();
    await expect(page.getByRole('link', { name: /Engineering/ })).toHaveAttribute('href', '/projects/editor-project?tab=agents');
    await expect(page.getByRole('heading', { name: 'Agent status' })).not.toBeVisible();
    expect(await page.locator('form form').count()).toBe(0);
    await page.getByRole('tab', { name: 'Hooks', exact: true }).click();
    await expect(page.getByRole('heading', { name: 'Hooks', exact: true })).toBeVisible();
    await expect(page.getByText(/Applies immediately/)).toHaveCount(0);
    await page.getByRole('combobox', { name: 'Hook to assign' }).selectOption('system:recall-reminder');
    await page.getByRole('button', { name: 'Enable hook', exact: true }).click();
    await expect(page.getByRole('checkbox', { name: 'Enabled', exact: true })).toBeChecked();
    await expect(page.getByText('Hook enabled.', { exact: true })).toBeVisible();
    await page.getByRole('checkbox', { name: 'Enabled', exact: true }).click();
    await expect(page.getByText('Hook disabled.', { exact: true })).toBeVisible();
    await expect(page.getByRole('checkbox', { name: 'Enabled', exact: true })).not.toBeChecked();
    await save.click();
    await expect(save).toBeDisabled();
    expect(fixture.saves).toHaveLength(1);
    expect(fixture.saves[0].name).toBe('Draft identity');
    await expect(page.getByRole('tab', { name: 'Hooks', exact: true })).toHaveAttribute('aria-selected', 'true');
    expect(fixture.requests.filter(request => request === 'GET /api/v1/hooks')).toHaveLength(1);
    await page.screenshot({ path: testInfo.outputPath(`hooks-${width}.png`) });
    await page.getByRole('tab', { name: /^Tools/ }).click();
    await expect(page.getByRole('searchbox')).toBeVisible();
    await expect(save).toBeDisabled();
    await page.getByRole('searchbox').fill('read');
    const permission = page.getByRole('combobox', { name: 'Permission for read' });
    await permission.selectOption('deny');
    await expect(save).toBeEnabled();
    await permission.selectOption('');
    await expect(save).toBeDisabled();
    await identityTab.click();
    await expect(name).toHaveValue('Draft identity');
    await page.screenshot({ path: testInfo.outputPath(`identity-${width}.png`) });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    expect(fixture.errors).toEqual([]);
  });
}
