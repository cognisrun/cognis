import { readFileSync, writeFileSync } from 'node:fs';
import { expect, test } from '@playwright/test';
import { asked, compose, controls, directory, openSharing, origin, picture, script, signIn, sql, tool, unique, type Person } from './stack';

// An instance that was updated from a release without federation and never got a key.
interface State { name: string; chat: string; document: string; project: string; pages: Record<string, string[]> }
const file = `${directory}/no-key.json`;
const state = (): State => JSON.parse(readFileSync(file, 'utf8')) as State;
/** Send all requests of a person to one of the two controllers. */
const through = (person: Person, controller: 'n1' | 'n2') => person.context.addCookies([{ name: 'test_controller', value: controller, url: person.home }]);

/** What people can do on the pages that they use, without the names and times of single things. */
async function pages(nina: Person, olaf: Person, { chat, document, project }: Omit<State, 'pages'>, when: string): Promise<Record<string, string[]>> {
  const seen: Record<string, string[]> = {};
  for (const [person, path] of [
    [nina, '/'], [nina, `/chat/${chat}`], [nina, '/library'], [nina, '/library?lib_tab=shared'], [nina, `/library/deliverable/${document}`], [nina, `/projects/${project}`],
    [nina, `/projects/${project}?tab=sharing`], [nina, '/agents/nina-helper'], [nina, '/settings/account'], [nina, '/store'], [nina, '/notifications'],
    [olaf, '/'], [olaf, '/library?lib_tab=shared'], [olaf, `/library/deliverable/${document}`], [olaf, `/projects/${project}`],
  ] as const) {
    await person.goto(path);
    await person.page.waitForLoadState('networkidle').catch(() => undefined);
    await person.page.waitForTimeout(1500);
    const name = `${person.name} ${path.replace(chat, 'CHAT').replace(document, 'DOCUMENT').replace(project, 'PROJECT')}`;
    seen[name] = (await controls(person.page)).map(one => one.replace(/\d+/g, '#')).filter((one, index, all) => all.indexOf(one) === index);
    await picture(person.page, `7-${when}-${name.replace(/\W+/g, '-')}`);
  }
  for (const tab of ['Collaboration', 'Access & delegation']) {
    await nina.goto('/agents/nina-helper');
    await nina.page.getByRole('tab', { name: tab }).click();
    await nina.page.waitForTimeout(1500);
    seen[`nina agent, ${tab}`] = await controls(nina.page);
    await picture(nina.page, `7-${when}-nina-agent-${tab.slice(0, 6)}`);
  }
  await nina.goto(`/library/deliverable/${document}`);
  await openSharing(nina);
  await nina.page.getByRole('tab', { name: 'Share with people' }).click();
  await nina.page.waitForTimeout(1500);
  seen['nina share dialog'] = (await controls(nina.page)).map(one => one.replace(/\d+/g, '#')).filter((one, index, all) => all.indexOf(one) === index);
  await picture(nina.page, `7-${when}-nina-share-dialog`);
  return seen;
}

test('before the update', async ({ browser }) => {
  const [nina, olaf] = await Promise.all([signIn(browser, 'nina'), signIn(browser, 'olaf')]);
  const name = unique('Harvest');
  await script(`Write ${name}`, [{ call: 'bash', args: { command: 'echo works on $(hostname)', description: 'Say where' } }],
    [{ call: 'write_deliverable', args: { title: name, format: 'markdown', content: `# ${name}\n\nTen kilos of beans.` } }], [{ text: 'The report is ready.' }]);
  const chat = await nina.chatWith('nina-helper', `Write ${name}`);
  await expect(nina.page.getByText('The report is ready.')).toBeVisible({ timeout: 90_000 });
  const { items } = await nina.call<{ items: { id: string }[] }>('GET', `/library/items?q=${encodeURIComponent(name)}&kind=deliverable`);
  await nina.goto(`/library/deliverable/${items[0].id}`);
  await openSharing(nina);
  const dialog = nina.page.getByRole('dialog', { name: 'Share document', exact: true });
  await dialog.getByRole('tab', { name: 'Share with people' }).click();
  await dialog.getByLabel('Cognis user email').fill('olaf@example.com');
  await dialog.getByLabel('New recipient permission').selectOption('commenter');
  await dialog.getByRole('button', { name: 'Share with person' }).click();
  await expect(dialog.getByRole('button', { name: /Remove access for .*olaf/ })).toBeVisible();
  const project = (await nina.call<{ project_id: string }>('POST', '/projects', { name: `Garden of ${name}` })).project_id;
  await nina.call('POST', `/projects/${project}/grants`, { grantee_user_email: 'olaf@example.com', permission: 'member' });
  await nina.call('PUT', `/projects/${project}/agents/nina-helper`, { is_default: true, shared_with_members: true, executor_scope: 'owner_executor' });
  const now = { name, chat, document: items[0].id, project };
  writeFileSync(file, JSON.stringify({ ...now, pages: await pages(nina, olaf, now, 'before') }));
  await Promise.all([nina, olaf].map(person => person.close()));
});

test('in the middle of the update', async ({ browser }) => {
  const { name, chat, document } = state();
  // Everything goes from the old controller to the new one and back.
  for (const [old, fresh] of [['n1', 'n2'], ['n2', 'n1']] as const) {
    const [nina, olaf] = await Promise.all([signIn(browser, 'nina'), signIn(browser, 'olaf')]);
    await Promise.all([through(nina, old), through(olaf, fresh)]);
    await nina.goto(`/chat/${chat}`);
    const again = `And the kale of ${name} through ${old}?`;
    await script(again, [{ call: 'bash', args: { command: 'echo works on $(hostname)', description: 'Say where' } }], [{ text: `Two kilos, ${old}.` }]);
    await nina.send(again);
    await expect(nina.page.getByText(`Two kilos, ${old}.`)).toBeVisible({ timeout: 90_000 });
    expect(JSON.stringify((await asked(again, 'n')).filter(one => one.tools).at(-1))).toContain('works on n-executor');
    // One comments through one controller, the other reads it through the other.
    await Promise.all([nina, olaf].map(person => person.goto(`/library/deliverable/${document}`)));
    const body = `Is that all, through ${fresh}?`;
    await olaf.page.getByRole('button', { name: /^(?:Comments|Show comments)/ }).first().click();
    await olaf.page.getByRole('button', { name: 'Comment on document' }).click();
    await olaf.page.getByRole('textbox', { name: 'Comment', exact: true }).fill(body);
    await olaf.page.getByRole('button', { name: 'Send', exact: true }).click();
    await expect(olaf.page.getByText(body).first()).toBeVisible();
    await nina.loaded();
    await nina.page.reload();
    if (!await nina.page.getByText(body).first().isVisible()) await nina.page.getByRole('button', { name: /^(?:Comments|Show comments)/ }).first().click();
    await expect(nina.page.getByText(body).first()).toBeVisible();
    // An agent writes to somebody here through one controller, and gets the answer through the other.
    const title = `Beans through ${old} ${name}`;
    await script(`Ask olaf through ${old} about ${name}`, [{ text: `Do you want beans, ${old}?` }]);
    await script(`Write to olaf through ${old}`, [tool('search_channel_targets', { query: 'olaf@example.com', limit: 100 })],
      [{ call: 'agent_conversation_create_channel', args: { target_ref: '{{result:0:target_ref:nina-helper}}', agent_id: 'nina-helper', title, objective: 'Ask about beans.', initial_message: `Ask olaf through ${old} about ${name}.`, allowed_tools: ['bash'], expires_at: new Date(Date.now() + 86_400_000).toISOString() } }],
      [{ text: `Sent through ${old}.` }]);
    await nina.chatWith('nina-helper', `Write to olaf through ${old}`);
    await expect(nina.page.getByText(`Sent through ${old}.`)).toBeVisible({ timeout: 60_000 });
    // The model says so in any case, so look at what the tools answered.
    const answers = (await asked(`Write to olaf through ${old}`, 'n')).filter(one => one.tools).at(-1)?.messages.filter(message => message.role === 'tool');
    expect(JSON.stringify(answers)).not.toMatch(/status\\*": \\*"error/);
    // Olaf has no agent of his own, so he finds it on his dashboard.
    await olaf.goto('/');
    await olaf.page.getByRole('button', { name: new RegExp(title) }).first().click();
    await expect(olaf.page.getByText(`Do you want beans, ${old}?`).first()).toBeVisible();
    const answer = `Yes please, through ${fresh}, ${name}.`;
    await script(answer, [{ text: `Then they are yours, ${old}.` }]);
    await olaf.page.getByTestId('app-contact-message').fill(answer);
    await olaf.page.getByRole('button', { name: /^Send/ }).last().click();
    await expect(olaf.page.getByText(`Then they are yours, ${old}.`).first()).toBeVisible({ timeout: 90_000 });
    await Promise.all([nina, olaf].map(person => person.close()));
  }
});

test('after the update', async ({ browser }) => {
  const [nina, olaf, admin] = await Promise.all([signIn(browser, 'nina'), signIn(browser, 'olaf'), signIn(browser, 'admin', 'n')]);
  const { pages: before, ...now } = state();
  const after = await pages(nina, olaf, now, 'after');
  const different = Object.entries(before).flatMap(([page, had]) => [...had.filter(one => !after[page].includes(one)).map(one => `${page}: - ${one}`), ...after[page].filter(one => !had.includes(one)).map(one => `${page}: + ${one}`)]);
  console.log('different controls', JSON.stringify(different, null, 1));

  const health = async () => (await nina.api.get(`${nina.home}/api/health`)).json() as Promise<{ status: string; federation: { active: boolean } }>;
  await expect.poll(async () => (await health()).status, { timeout: 90_000 }).toBe('healthy');
  expect((await health()).federation.active).toBe(false);
  const status = await admin.call<object>('GET', '/system/federation');
  expect(JSON.stringify(status)).toContain('federation_key_missing');
  await admin.goto('/settings/federation');
  await picture(admin.page, '7-after-settings-federation');
  for (const [method, path] of [['GET', '/.well-known/cognis-federation'], ['GET', '/.well-known/webfinger?resource=acct:nina@n.example.test'], ['POST', '/federation/v1/events'], ['GET', '/federation/v1/profiles/nina'], ['GET', '/federation/v1/directory'],
    ['GET', '/federation/v1/packages'], ['GET', '/federation/v1/resources/grant/x'], ['GET', '/federation/v1/documents/x/definition'], ['GET', '/federation/v1/projects/x'], ['GET', '/federation/v1/channels/x'], ['POST', '/federation/v1/login/token'],
    ['GET', '/a2a/v1/agents/nina-helper/agent-card.json'], ['POST', '/a2a/v1/agents/nina-helper/message:send'], ['GET', '/api/auth/home-login/authorize']] as const) {
    expect((await admin.api.fetch(`${origin('n')}${path}`, { method, headers: { authorization: 'Bearer x' } })).status(), `${method} ${path}`).toBe(404);
  }

  // The agents are not offered what is of use only with other instances. The profile is another matter.
  const look = `Look for tools, ${now.name}`;
  await script(look, [{ call: 'search_tools', args: { query: 'incoming shares from people on other Cognis instances', limit: 20 } }, { call: 'search_tools', args: { query: 'block a person on another Cognis instance', limit: 20 } }, { call: 'search_tools', args: { query: 'my profile username', limit: 20 } }], [{ text: 'I looked.' }]);
  await nina.chatWith('nina-helper', look);
  await expect(nina.page.getByText('I looked.').last()).toBeVisible({ timeout: 90_000 });
  const found = JSON.stringify((await asked(look, 'n')).filter(one => one.tools).at(-1)?.messages.filter(message => message.role === 'tool'));
  console.log('tools', JSON.stringify([...new Set(found.match(/builtin:\w+/g))]));
  expect(found).toContain('my_profile');
  for (const name of ['incoming_shares', 'federation_blocks']) expect(found).not.toContain(name);

  // A person here tries what would need another instance.
  const looked = await nina.api.get(`${nina.home}/api/v1/federation/people?query=${encodeURIComponent('@alice@a.example.test')}`);
  const shared = await nina.api.put(`${nina.home}/api/v1/library/items/deliverable/${now.document}/people`, { data: { principal_email: '@alice@a.example.test', expected_version: 0, allow_comments: true, allow_actions: false, revoked: false } });
  console.log('tries', looked.status(), (await looked.text()).slice(0, 200), shared.status(), (await shared.text()).slice(0, 200));
  expect(shared.ok()).toBe(false);
  expect(sql('n', 'select (select count(*) from federation_instances) + (select count(*) from federation_outbox) + (select count(*) from federation_grants) + (select count(*) from federated_principals)')).toEqual(['0']);

  // No loop of the federation runs: it would have taken a lease.
  const leases = sql('n', 'select resource_key from coordination_leases order by 1');
  console.log('leases', JSON.stringify(leases));
  expect(leases.length).toBeGreaterThan(3);
  // The random ID of a conversation can contain "a2a".
  expect(leases.map(lease => lease.replace(/conv_[0-9a-f]+/, '')).filter(lease => /federat|a2a|remote|directory|instance/i.test(lease))).toEqual([]);
  // Its controllers looked up and called nothing but their own services since they started.
  const watched = compose('logs', '--no-log-prefix', 'n1-watch', 'n2-watch').split('\n').filter(Boolean);
  const names = [...new Set(watched.filter(line => line.startsWith('lookup ')).map(line => line.slice(7)))].sort();
  console.log('names', JSON.stringify(names), 'connections', JSON.stringify([...new Set(watched.filter(line => line.startsWith('connect ')))].sort()));
  expect(names.length).toBeGreaterThan(3);
  // The Cognis Store is older than federation. Its name does not resolve here.
  expect(names.filter(host => !/^(postgres|redis|minio|qdrant|helpers|n-intaris|n-mnemory|n1|n2|store\.cognis\.run)$/.test(host))).toEqual([]);
  await Promise.all([nina, olaf, admin].map(person => person.close()));
});
