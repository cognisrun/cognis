import { expect, test, type Page, type TestInfo } from '@playwright/test';

const EMPTY_CREDENTIAL = {
  metadata: {}, scope: 'user', agent_id: null, description: null, version: 1, status: 'active',
  last_verified_at: null, expires_at: null, revoked_at: null, created_at: null, updated_at: null
};
const LINKED = {
  ...EMPTY_CREDENTIAL, credential_id: 'weather-api-1a2b3c4d', kind: 'username_password', label: 'Weather API',
  field_names: ['fields.API key', 'otp', 'password', 'username'], source: 'vaultwarden', connection_id: 'home'
};
const BUILT_IN = {
  ...EMPTY_CREDENTIAL, credential_id: 'mail-token', kind: 'token', label: 'Mail token', field_names: ['token'],
  source: 'builtin', connection_id: null
};
const VAULT = {
  connection_id: 'home', name: 'Family vault', provider: 'vaultwarden', server: 'custom',
  base_url: 'https://vault.example.org', credential_id: 'vault_account', credential_label: 'Vault account',
  enabled: true, revision: 1, link_count: 0, last_ok_at: null, last_error_code: null, last_error_at: null,
  created_at: '2026-12-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z', replica_state: 'ready', operators: []
};
const ITEMS = [
  { item_id: 'item-1', name: 'Weather API', item_type: 'login', field_names: ['fields.API key', 'otp', 'password', 'username'], collection_ids: [], linked_credential_id: null },
  { item_id: 'item-2', name: 'Home router', item_type: 'login', field_names: ['password', 'username'], collection_ids: [], linked_credential_id: null }
];

function server(values: Record<string, unknown>) {
  return {
    server_id: 'mcp-1', name: 'Weather', transport: 'stdio', command: 'weather-mcp', args: [], env: {}, url: null,
    headers: {}, auth_config: { type: 'none' }, timeout_seconds: 30, description: null, shared: false,
    owner_email: 'owner@example.com', status: 'active', invalid_reason: null, value_issues: [],
    created_at: null, updated_at: null, ...values
  };
}

async function openTools(page: Page, servers: ReturnType<typeof server>[] = [], vaultOnline = () => true) {
  const writes: { method: string; path: string; body: Record<string, unknown> }[] = [];
  const errors: string[] = [];
  const credentials: Record<string, unknown>[] = [BUILT_IN];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.route('**/api/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = decodeURIComponent(url.pathname);
    const method = request.method();
    const body = request.postData() ? JSON.parse(request.postData()!) : null;
    if (method !== 'GET') writes.push({ method, path, body });
    let json: unknown = [];
    if (path === '/api/auth/me') json = { email: 'owner@example.com', name: 'Owner', role: 'admin' };
    else if (path === '/api/auth/mfa') json = { enabled: false, policy: 'optional', recovery_codes_remaining: 0 };
    else if (path === '/api/health') json = { status: 'ok', services: {}, providers: {}, llm_available: true };
    else if (path === '/api/bootstrap-status') json = { has_users: true, needs_bootstrap: false };
    else if (path === '/api/v1/dashboard/navigation-summary') json = {
      chat_groups: [], dashboard: { total: 0, critical: 0, warning: 0 }, schedules: 0, tasks: 0
    };
    else if (path.endsWith('/sidebar')) json = {
      agents: [], agent_direct_chats: [], context_types: ['web'],
      conversations: { items: [], next_cursor: null, has_more: false },
      background_work: { items: [], truncated: false }
    };
    else if (path === '/api/v1/agents') json = {
      items: [{ agent_id: 'agent-1', name: 'Atlas', permissions: { allowed_credentials: ['mail-token'] } }],
      cursor: null, has_more: false
    };
    else if (path === '/api/v1/llm-providers') json = { items: [], cursor: null, has_more: false };
    else if (path === '/api/v1/user-preferences/dock-open-items') json = { project_id: null, revision: 0, items: [] };
    else if (path === '/api/v1/secrets') json = method === 'GET'
      ? [{ name: 'legacy-key', scope: 'user', agent_id: null, description: null }] : { ok: true };
    else if (path === '/api/v1/credentials/link') { credentials.push(LINKED); json = LINKED; }
    else if (path === '/api/v1/credentials' && method === 'POST') {
      const saved = { ...EMPTY_CREDENTIAL, credential_id: body.credential_id, kind: body.kind, label: body.label,
        field_names: Object.keys(body.payload), source: 'builtin', connection_id: null };
      credentials.push(saved);
      json = saved;
    } else if (path === '/api/v1/credentials') json = credentials;
    else if (path === '/api/v1/credential-stores') json = [VAULT];
    else if (path === '/api/v1/credential-stores/home/items') {
      const query = (url.searchParams.get('query') ?? '').toLowerCase();
      json = vaultOnline()
        ? { state: 'ok', items: ITEMS.filter((item) => item.name.toLowerCase().includes(query)), collections: [], truncated: false }
        : { state: 'source_unavailable', items: [], collections: [], truncated: false };
    } else if (path.startsWith('/api/v1/mcp-servers')) {
      if (method === 'GET') json = servers;
      else {
        const saved = server({ ...(servers[0] ?? {}), ...body });
        servers.splice(0, 1, saved);
        json = saved;
      }
    }
    await route.fulfill({ json });
  });
  await page.routeWebSocket('**/api/ws', (ws) => ws.send(JSON.stringify({ type: 'authenticated' })));
  await page.goto('/settings?tab=tools');
  await expect(page.getByRole('heading', { name: 'MCP Servers' })).toBeVisible();
  const saves = () => writes.filter((write) => write.path.startsWith('/api/v1/mcp-servers')).map((write) => write.body);
  return { writes, errors, saves };
}

async function capture(page: Page, info: TestInfo, name: string) {
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: info.outputPath(`${name}-${info.project.name}.png`) });
}

async function addStoredEntry(page: Page, button: string, key: string) {
  await page.getByRole('button', { name: button }).click();
  await page.getByLabel('Key').last().fill(key);
  await page.getByLabel('Source').last().selectOption('stored');
}

test('a vault item becomes the value of a variable', async ({ page }, info) => {
  const fixture = await openTools(page);
  await page.getByRole('button', { name: 'New MCP server' }).click();
  await page.getByLabel('Name', { exact: true }).fill('Weather');
  await page.getByLabel('Command', { exact: false }).first().fill('weather-mcp');
  await addStoredEntry(page, 'Add variable', 'API_KEY');
  // Nothing is saved without the value.
  await expect(page.getByRole('button', { name: 'Create' })).toBeDisabled();
  await expect(page.getByText('Choose the stored value of every variable.')).toBeVisible();

  await page.getByRole('button', { name: 'Choose the value of API_KEY' }).click();
  const picker = page.getByRole('dialog', { name: 'Choose a value for API_KEY' });
  await expect(picker.getByRole('radio', { name: /Mail token/ })).toBeVisible();
  await picker.getByText('Family vault').click();
  await expect(picker.getByRole('radio', { name: /Home router/ })).toBeVisible();
  await picker.getByRole('searchbox').fill('weather');
  await expect(picker.getByRole('radio', { name: /Home router/ })).toHaveCount(0);
  await picker.getByRole('radio', { name: /Weather API/ }).check();
  await expect(picker.getByLabel('Field')).toHaveValue('password');
  // A one-time code would be useless a minute later.
  await expect(picker.getByLabel('Field').locator('option')).toHaveText(['API key', 'Password', 'Username']);
  await picker.getByLabel('Field').selectOption('fields.API key');
  await capture(page, info, 'picker-vault');
  await picker.getByRole('button', { name: 'Use', exact: true }).click();

  await expect(picker).toHaveCount(0);
  await expect(page.getByTestId('stored-value')).toContainText('Weather API · API key');
  await expect(page.getByTestId('stored-value')).toContainText('Family vault');
  await capture(page, info, 'form-variable');
  await page.getByRole('button', { name: 'Create' }).click();
  await expect.poll(() => fixture.saves().length).toBe(1);

  expect(fixture.saves()[0].env).toEqual({ API_KEY: '$credential:weather-api-1a2b3c4d.fields.API key' });
  expect(fixture.writes.find((write) => write.path === '/api/v1/credentials/link')?.body)
    .toEqual({ connection_id: 'home', item_id: 'item-1' });
  expect(fixture.errors).toEqual([]);
});

test('an authorization header, a client secret and a new value use the same picker', async ({ page }, info) => {
  const fixture = await openTools(page);
  await page.getByRole('button', { name: 'New MCP server' }).click();
  await page.getByLabel('Name', { exact: true }).fill('Weather');
  await page.getByLabel('Transport').selectOption('streamable_http');
  await page.getByLabel('URL', { exact: true }).fill('https://mcp.example.org/mcp');
  await addStoredEntry(page, 'Add header', 'Authorization');
  await page.getByRole('button', { name: 'Choose the value of Authorization' }).click();
  await page.getByRole('radio', { name: /Mail token/ }).check();
  await page.getByRole('button', { name: 'Use', exact: true }).click();
  await expect(page.getByLabel('Text before the value')).toHaveValue('Bearer');

  await page.getByLabel('Authentication').selectOption('oauth2');
  await page.getByText('Advanced OAuth settings').click();
  await page.getByRole('button', { name: 'Choose the value of Client secret' }).click();
  const picker = page.getByRole('dialog', { name: 'Choose a value for Client secret' });
  await picker.getByRole('button', { name: 'New value' }).click();
  await expect(picker.getByLabel('Name')).toHaveValue('Weather client secret');
  await picker.getByLabel('Value').fill('synthetic-client-secret');
  await capture(page, info, 'picker-new');
  await picker.getByRole('button', { name: 'Save and use' }).click();
  await expect(page.getByTestId('stored-value').last()).toContainText('Weather client secret · Token');
  await page.getByTestId('stored-value').last().scrollIntoViewIfNeeded();
  await capture(page, info, 'form-oauth');
  await page.getByRole('button', { name: 'Create' }).click();
  await expect.poll(() => fixture.saves().length).toBe(1);

  const [saved] = fixture.saves();
  expect(saved.headers).toEqual({ Authorization: 'Bearer $credential:mail-token.token' });
  expect((saved.auth_config as Record<string, unknown>).client_secret_ref).toBe('$credential:weather-client-secret.token');
  expect(JSON.stringify(saved)).not.toContain('synthetic-client-secret');
  expect(fixture.errors).toEqual([]);
});

test('a bearer token of one agent keeps its binding through an edit', async ({ page }, info) => {
  const auth = { type: 'credential_bearer', credential_ref: '$credential:mail-token.token', credential_agent_id: 'agent-1' };
  const fixture = await openTools(page, [server({
    transport: 'streamable_http', command: null, url: 'https://mcp.example.org/mcp', auth_config: auth
  })]);
  await page.getByRole('button', { name: 'Edit Weather' }).click();
  await page.getByLabel('Description', { exact: true }).fill('Forecast');
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect.poll(() => fixture.saves().length).toBe(1);
  expect(fixture.saves()[0].auth_config).toEqual(auth);

  await page.getByRole('button', { name: 'Edit Weather' }).click();
  await page.getByRole('button', { name: 'Change the value of Token' }).click();
  await page.getByRole('dialog', { name: 'Choose a value for Token' }).getByText('Family vault').click();
  await page.getByRole('radio', { name: /Weather API/ }).check();
  await page.getByRole('button', { name: 'Use', exact: true }).click();
  await expect(page.getByText('This agent has no access to the token yet.')).toBeVisible();
  await capture(page, info, 'form-bearer');
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect.poll(() => fixture.saves().length).toBe(2);
  expect(fixture.saves()[1].auth_config).toEqual({ ...auth, credential_ref: '$credential:weather-api-1a2b3c4d.password' });
  expect(fixture.errors).toEqual([]);
});

test('an older saved secret survives an edit untouched', async ({ page }) => {
  const env = { API_KEY: '$secret:legacy-key', UNITS: 'metric', OTHER_TOKEN: '***' };
  const fixture = await openTools(page, [server({ env })]);
  await page.getByRole('button', { name: 'Edit Weather' }).click();
  await expect(page.getByTestId('stored-value')).toContainText('legacy-key');
  await page.getByLabel('Timeout (seconds)').fill('60');
  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect.poll(() => fixture.saves().length).toBe(1);

  expect(fixture.saves()[0].env).toEqual(env);
});

test('a server that lacks a value says which one and why', async ({ page }, info) => {
  await openTools(page, [server({
    env: { API_KEY: '$credential:weather.password' },
    value_issues: [
      { field: 'env.API_KEY', executor_id: 'exec-1', executor_name: 'Workstation', severity: 'error',
        code: 'value_item_missing', message: 'The vault item of credential weather no longer exists.' },
      { field: 'values', executor_id: 'exec-2', executor_name: 'Laptop', severity: 'warning',
        code: 'mcp_rotation_needs_executor_update', message: 'A stored value of this server changed, but its executor is too old to restart the server safely. Update the executor to apply it.' }
    ]
  })]);

  const issues = page.getByRole('list', { name: 'Problems with stored values' });
  await expect(issues).toContainText('Not running on Workstation · API_KEY');
  await expect(issues).toContainText('The vault item of credential weather no longer exists.');
  await expect(issues).toContainText('Running with an older value on Laptop');
  await issues.scrollIntoViewIfNeeded();
  await capture(page, info, 'issues');
});

test('an unreachable vault is reported and can be tried again', async ({ page }, info) => {
  let online = false;
  await openTools(page, [], () => online);
  await page.getByRole('button', { name: 'New MCP server' }).click();
  await addStoredEntry(page, 'Add variable', 'API_KEY');
  await page.getByRole('button', { name: 'Choose the value of API_KEY' }).click();
  const picker = page.getByRole('dialog', { name: 'Choose a value for API_KEY' });
  await picker.getByText('Family vault').click();
  await expect(picker.getByRole('alert')).toContainText('not reachable');
  await capture(page, info, 'picker-unreachable');

  online = true;
  await picker.getByRole('button', { name: 'Retry' }).click();
  await expect(picker.getByRole('radio', { name: /Weather API/ })).toBeVisible();
});

test('a shared server is offered no personal credential and no vault', async ({ page }) => {
  const fixture = await openTools(page);
  await page.getByRole('button', { name: 'New MCP server' }).click();
  await page.getByLabel('Shared MCP server available to all users').check();
  await addStoredEntry(page, 'Add variable', 'API_KEY');
  await page.getByRole('button', { name: 'Choose the value of API_KEY' }).click();
  const picker = page.getByRole('dialog', { name: 'Choose a value for API_KEY' });
  await expect(picker.getByRole('radio')).toHaveCount(1);
  await expect(picker.getByRole('radio', { name: /legacy-key/ })).toBeVisible();

  await picker.getByRole('button', { name: 'New value' }).click();
  await picker.getByLabel('Name').fill('weather-key');
  await picker.getByLabel('Value').fill('synthetic-value');
  await picker.getByRole('button', { name: 'Save and use' }).click();
  await expect(picker).toHaveCount(0);
  expect(fixture.writes[0]).toEqual({
    method: 'POST', path: '/api/v1/secrets',
    body: { name: 'weather-key', value: 'synthetic-value', scope: 'system', agent_id: null, description: null }
  });
});
