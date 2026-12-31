import { expect, test } from '@playwright/test';
import { arrives, handle, origin, password, picture, python, refused, setting, signIn, sql, unique, type Person } from './stack';

// Trust changes what arrives, so it ends with this file.
test.afterAll(async ({ browser }) => {
  for (const instance of ['a', 'k'] as const) {
    const admin = await signIn(browser, 'admin', instance);
    await setting(admin, 'federation.trusted_instances', []);
    await admin.close();
  }
});
/** Let the administrators of a and k trust each other in the settings. */
async function trust(admins: Person[]): Promise<void> {
  for (const [admin, other] of [[admins[0], origin('k')], [admins[1], origin('a')]] as const) {
    await admin.goto('/settings/federation');
    const section = admin.page.getByRole('region', { name: 'Trusted instances' });
    await expect(section).toBeVisible();
    const trusted = section.getByRole('button', { name: `Remove ${other}` });
    if (await trusted.isVisible()) continue;
    await section.getByRole('textbox').fill(other);
    await section.getByRole('button', { name: 'Add trusted instance' }).click();
    await expect(trusted).toBeVisible();
  }
}

test('people find each other by handle, by short handle and in the directory of a trusted instance', async ({ browser }) => {
  const [alice, dora, bob, a, k] = await Promise.all([signIn(browser, 'alice'), signIn(browser, 'dora'), signIn(browser, 'bob'), signIn(browser, 'admin', 'a'), signIn(browser, 'admin', 'k')]);
  const find = async (query: string) => JSON.stringify(await bob.call('GET', `/federation/people?query=${encodeURIComponent(query)}`));
  // Her own domain names her. The address of the instance stays visible next to it.
  await alice.goto('/settings/account');
  await alice.page.getByLabel('Short handle').fill('@alice@family.example.test');
  const saveIt = alice.page.getByRole('button', { name: 'Save profile' });
  // The second browser finds it saved.
  if (await saveIt.isVisible()) await saveIt.click();
  await expect(alice.page.getByTestId('short-handle-status').getByRole('status')).toHaveClass(/text-success/);
  await picture(alice.page, '6-short-handle');
  expect(await find('@alice@family.example.test')).toContain(handle('alice'));
  // Dora hides herself, and says that trusted instances may list her.
  await dora.goto('/settings/account');
  await dora.page.getByRole('checkbox', { name: /People on other Cognis servers can find me/ }).setChecked(false);
  await dora.page.getByRole('checkbox', { name: /List me on servers that this one trusts/ }).setChecked(true);
  const save = dora.page.getByRole('button', { name: 'Save profile' });
  if (await save.isVisible()) await save.click();
  await expect.poll(async () => (await dora.api.get(`${dora.home}/api/auth/me`)).json()).toMatchObject({ federation_discoverable: false, federation_listed: true });
  expect(await find(handle('dora'))).not.toContain('Dora Example');
  await trust([a, k]);
  await picture(a.page, '6-trust');
  await Promise.all([alice, dora, bob, a, k].map(person => person.close()));
});

test('an app that somebody offers on a trusted instance is a copy of one\'s own', async ({ browser }) => {
  const [alice, bob, a, k] = await Promise.all([signIn(browser, 'alice'), signIn(browser, 'bob'), signIn(browser, 'admin', 'a'), signIn(browser, 'admin', 'k')]);
  await trust([a, k]);
  const name = unique('Recipes');
  const id = `local.alice.${name.toLowerCase().replace(' ', '-')}`;
  const archive = python<string>('helpers', `import base64, pathlib, subprocess, tempfile
root = pathlib.Path(tempfile.mkdtemp())
for folder in ('media', 'locales'): (root / folder).mkdir()
write = lambda path, content: (root / path).write_text(content if isinstance(content, str) else json.dumps(content))
write('cognis-package.json', dict(schema_version=1, id='${id}', publisher='local.alice', name='${name}', version='1.0.0', summary='The recipes of the family', license='MIT',
  description_asset='README.md', changelog_asset='CHANGELOG.md', store=dict(tagline='Cook what grandmother cooked', category='family', icon='media/icon.svg'), default_language='en', skills=[],
  config_schema=dict(type='object', additionalProperties=False, required=['agent_id'], properties=dict(agent_id={'type': 'string', 'title': 'Agent', 'x-cognis': 'agent'})),
  resources=[dict(key='document.recipes', kind='rich_document', template='recipes.rich.json', execution_agent={'$eval': 'config.agent_id'})]))
write('README.md', '# Recipes\\n\\nThe recipes of the family.\\n')
write('CHANGELOG.md', '# Changelog\\n\\n## [1.0.0] - 2026-12-28\\n\\n- First version.\\n')
write('media/icon.svg', '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9" fill="#c60"/></svg>')
write('recipes.rich.json', dict(title='$' + '{t:title}', blocks=[dict(type='markdown', content='$' + '{t:text}')]))
write('locales/en.json', dict(title='${name}', text='Dumplings, says grandmother.'))
subprocess.run(['python', '-m', 'cognis.packages', 'pack', str(root), '-o', '/tmp/app.cognispkg'], check=True, capture_output=True)
print(json.dumps(base64.b64encode(open('/tmp/app.cognispkg', 'rb').read()).decode()))`);
  const uploaded = await alice.api.post(`${alice.home}/api/v1/artifacts/upload`, { multipart: { file: { name: 'recipes.cognispkg', mimeType: 'application/zip', buffer: Buffer.from(archive, 'base64') } } });
  expect(uploaded.ok(), await uploaded.text()).toBe(true);
  const { artifact_id } = await uploaded.json() as { artifact_id: string };
  await alice.call('POST', '/store/publish', { archive_artifact_id: artifact_id, visibility: 'everyone' });
  // The publisher offers it on its page in the Store.
  await alice.goto(`/store/${id}`);
  await alice.page.getByRole('switch', { name: 'Offer on trusted instances' }).click();
  await expect(alice.page.getByText('People on trusted instances can get this app now.')).toBeVisible();
  await picture(alice.page, '6-offer');

  await bob.goto('/store');
  const card = bob.page.getByRole('link', { name }).last();
  // The Store of k asks a again only when its copy is five minutes old.
  test.setTimeout(600_000);
  await arrives(bob, card, 360_000);
  await expect(bob.page.getByText('From other Cognis instances').first()).toBeVisible();
  await picture(bob.page, '6-store-bob');
  await card.click();
  await expect(bob.page.getByTestId('product-remote')).toContainText('Cognis Store has not reviewed it');
  await bob.page.getByRole('button', { name: 'Get', exact: true }).first().click();
  await expect(bob.page.getByTestId('get-remote')).toBeVisible();
  await picture(bob.page, '6-get');
  await bob.page.getByRole('dialog').getByRole('button', { name: /^Get/ }).click();
  await expect(bob.page.getByText(`You have ${name}.`)).toBeVisible({ timeout: 60_000 });
  expect(sql('k', `select count(*) from package_versions where package_id like 'fed.%' and version = '1.0.0' and remote_source::text like '%${id}%'`)).toEqual(['1']);
  await picture(bob.page, '6-got');
  expect(await refused(), 'browsers asked only their own instance').toEqual([]);
  await Promise.all([alice, bob, a, k].map(person => person.close()));
});

test('a person signs in with the home instance', async ({ browser }) => {
  const [a, k] = await Promise.all([signIn(browser, 'admin', 'a'), signIn(browser, 'admin', 'k')]);
  await trust([a, k]);
  // One person elsewhere is linked to one account here at most, so an earlier run has to let go.
  for (const email of sql('a', 'select user_email from federation_home_links')) await a.call('PATCH', `/admin/users/${email}`, { home_identity: null });
  const name = `bob-${unique('x').replace(' ', '').toLowerCase()}`;
  await a.call('POST', '/admin/users', { email: `${name}@example.com`, name: 'Bob elsewhere', password, role: 'user' });
  // The one flow in which the browser moves between the instances.
  const context = await browser.newContext({ ...test.info().project.use, ignoreHTTPSErrors: true, serviceWorkers: 'block', proxy: { server: 'http://127.0.0.1:19000' } });
  const page = await context.newPage();
  const login = await context.request.post(`${origin('a')}/api/auth/login`, { data: { email: `${name}@example.com`, password } });
  expect(login.ok()).toBe(true);
  await context.request.put(`${origin('a')}/api/v1/onboarding`, { data: { status: 'dismissed' } });
  await page.goto(`${origin('a')}/settings/account`);
  const section = page.getByRole('region', { name: 'Home Cognis' });
  await section.getByRole('button', { name: 'Link your home Cognis' }).click();
  await section.getByLabel('Your handle there').fill(handle('erik'));
  await section.getByLabel('Your current password here').fill(password);
  await section.getByRole('button', { name: 'Continue' }).click();
  await expect(page).toHaveURL(/k\.example\.test\/login/);
  await page.getByLabel('Email').fill('erik@example.com');
  await page.getByLabel('Password').fill(password);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'Sign in to a.example.test?' })).toBeVisible();
  await picture(page, '6-home-consent');
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(section.getByRole('button', { name: 'Unlink' })).toBeVisible();
  // Signed out on a, and in again with k.
  await context.request.post(`${origin('a')}/api/auth/logout`, { headers: { origin: origin('a') } });
  await page.goto(`${origin('a')}/login`);
  await page.getByRole('button', { name: 'Sign in with your home Cognis' }).click();
  await page.getByLabel('Your home Cognis').fill(handle('erik'));
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(page.getByRole('heading', { name: 'Sign in to a.example.test?' })).toBeVisible();
  await page.getByRole('button', { name: 'Continue' }).click();
  await expect(page).toHaveURL(url => url.origin === origin('a') && url.pathname !== '/login');
  expect(await (await context.request.get(`${origin('a')}/api/auth/me`)).json()).toMatchObject({ email: `${name}@example.com` });
  await picture(page, '6-signed-in');
  await context.close();
  await Promise.all([a, k].map(person => person.close()));
});
