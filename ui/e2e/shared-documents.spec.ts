import { expect, test, type Browser, type BrowserContext, type Page } from '@playwright/test';

const control = `http://127.0.0.1:${process.env.COGNIS_SHARED_DOCUMENTS_PORT ?? '8291'}`;
interface State { a: string; b: string; k: string; bob: string; document: string; item: string; hostile: Record<string, string>; hostile_chat: string; password: string; tree: string; family: { bob: string; carol: string } }

async function ask<T>(path: string, method = 'GET'): Promise<T> {
  const response = await fetch(`${control}${path}`, { method });
  expect(response.ok, `${method} ${path}`).toBe(true);
  return response.json() as Promise<T>;
}
/**
 * A signed-in person's browser, and every address that it asked for. Chromium also reports what the
 * policy of a sandboxed frame stopped before it was sent; the listener proves that nothing arrived.
 */
async function signIn(browser: Browser, home: string, email: string, password: string): Promise<{ context: BrowserContext; page: Page; asked: string[] }> {
  const context = await browser.newContext({ ignoreHTTPSErrors: true, serviceWorkers: 'block' });
  const signedIn = await context.request.post(`${home}/api/auth/login`, { data: { email, password } });
  expect(signedIn.ok(), await signedIn.text()).toBe(true);
  const page = await context.newPage();
  const asked: string[] = [];
  context.on('requestfinished', request => asked.push(request.url()));
  context.on('requestfailed', request => { if (!/csp/i.test(request.failure()?.errorText ?? '')) asked.push(request.url()); });
  return { context, page, asked };
}

test('a hostile document of any kind contacts nobody and does nothing in this instance', async ({ browser }) => {
  const state = await ask<State>('/state');
  const { context, page, asked } = await signIn(browser, state.b, 'bob@example.com', state.password);
  const dialogs: string[] = [];
  page.on('dialog', dialog => { dialogs.push(dialog.message()); void dialog.dismiss(); });
  await ask('/contacts');
  for (const [kind, item] of Object.entries(state.hostile)) {
    await page.goto(`${state.b}/library/shared/${item}`);
    const reader = page.getByTestId('shared-document-reader');
    await expect(reader, kind).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId('shared-document-origin')).toContainText('@mallory@c.example.org');
    if (kind === 'rich') {
      // The parts that are harmless are really shown: this page is no error message.
      await expect(reader.getByRole('link', { name: 'An ordinary link' }).first()).toHaveAttribute('rel', /noreferrer/);
      await expect(reader.locator('.rich-mermaid svg').first()).toBeVisible({ timeout: 30_000 });
      await expect(reader.getByRole('heading', { name: 'A quoted heading' })).toBeVisible();
    } else if (kind === 'html') {
      await expect(page.frameLocator('[data-testid="foreign-html"]').getByRole('heading', { name: 'A page' })).toBeVisible();
    } else if (kind === 'picture') {
      await expect.poll(() => reader.locator('img').first().evaluate(image => (image as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
    } else await expect(reader).not.toBeEmpty();
    // Everything that is loaded or run late: each block is brought into view.
    const blocks = await reader.locator('[data-rich-block-type]').all();
    for (const block of blocks) {
      await block.scrollIntoViewIfNeeded();
      await page.waitForTimeout(150);
    }
    if (kind === 'rich') {
      expect(blocks.length).toBeGreaterThan(20);
      await expect(blocks[blocks.length - 1]).toBeInViewport();
      if (browser.browserType().name() === 'chromium') {
        // The code really ran, and tried all it could.
        const view = reader.getByTestId('rich-custom-frame').first();
        await view.scrollIntoViewIfNeeded();
        await expect(view.contentFrame().locator('iframe').contentFrame().getByText('The view tried everything')).toBeVisible();
        for (const block of await reader.locator('[data-rich-block-type="custom"]').all()) { await block.scrollIntoViewIfNeeded(); await page.waitForTimeout(700); }
        expect(await reader.getByText('The view tried to leave the document and was closed.').count()).toBeGreaterThan(0);
      } else {
        await expect(reader.getByTestId('custom-view-start')).toHaveCount(8);
        await expect(reader.getByTestId('rich-custom-frame')).toHaveCount(0);
      }
    }
    await page.waitForTimeout(1500);
    expect(await ask<string[]>('/contacts'), `${kind}: connections to somebody else`).toEqual([]);
    expect(asked.filter(url => !url.startsWith(`${state.b}/`) && !/^(?:data|blob|about):/.test(url)), kind).toEqual([]);
    expect(await page.evaluate(() => [(window as { pwned?: number }).pwned ?? null, location.pathname, document.title.includes('taken over')]), kind)
      .toEqual([null, `/library/shared/${item}`, false]);
    // No link runs code or leads into this instance or to the pages of the owner's.
    const links = await reader.locator('a[href]').evaluateAll(nodes => nodes.map(node => node.getAttribute('href') ?? ''));
    expect(links.filter(href => !/^(?:https?:\/\/(?!c\.example\.org)|mailto:|tel:|#|\/api\/v1\/federation\/items\/)/.test(href)), kind).toEqual([]);
  }
  expect(dialogs).toEqual([]);
  expect(context.pages()).toHaveLength(1);
  await context.close();
});

test('the messages of a hostile agent contact nobody and do nothing in this instance', async ({ browser }) => {
  const state = await ask<State>('/state');
  const { context, page, asked } = await signIn(browser, state.b, 'bob@example.com', state.password);
  await ask('/contacts');
  await page.goto(`${state.b}/contacts/${state.hostile_chat}`);
  const chat = page.getByTestId('app-contact-transcript');
  // What is harmless is really shown: this is no error message.
  await expect(chat.getByRole('link', { name: 'An ordinary link' })).toHaveAttribute('rel', /noreferrer/, { timeout: 30_000 });
  await expect(page.getByTestId('app-contact-remote')).toContainText('@mallory@c.example.org');
  await expect(chat.locator('.diagram-stage svg', { hasText: 'Diagram' })).toBeAttached({ timeout: 30_000 });
  for (const message of await chat.locator('article, [data-message-id], li').all()) {
    if (await message.isVisible()) await message.scrollIntoViewIfNeeded();
    await page.waitForTimeout(100);
  }
  await page.waitForTimeout(1500);
  expect(await ask<string[]>('/contacts')).toEqual([]);
  expect(asked.filter(url => !url.startsWith(`${state.b}/`) && !/^(?:data|blob|about):/.test(url))).toEqual([]);
  expect(await page.evaluate(() => [(window as { pwned?: number }).pwned ?? null, location.pathname])).toEqual([null, `/contacts/${state.hostile_chat}`]);
  const links = await chat.locator('a[href]').evaluateAll(nodes => nodes.map(node => node.getAttribute('href') ?? ''));
  expect(links.filter(href => !/^(?:https?:\/\/(?!c\.example\.org)|mailto:|tel:|#|\/api\/v1\/app-contacts\/fit_)/.test(href))).toEqual([]);

  // Nor does one of its files, when somebody opens the address.
  const file = `${state.b}/api/v1/app-contacts/${state.hostile_chat}/messages/files/files/page`;
  const answer = await context.request.get(file);
  expect([answer.status(), answer.headers()['content-type'], answer.headers()['content-disposition'].split(';')[0]]).toEqual([200, 'application/octet-stream', 'attachment']);
  expect(await ask<string[]>('/contacts')).toEqual([]);
  await context.close();
});

test('the address of a file never opens as a page of this instance', async ({ browser }) => {
  const state = await ask<State>('/state');
  const { context, page } = await signIn(browser, state.b, 'bob@example.com', state.password);
  await ask('/contacts');
  const address = `${state.b}/api/v1/federation/items/${state.hostile.picture}/document/source/bytes`;
  await page.goto(address);
  await page.waitForTimeout(1000);
  // Its origin is opaque, so it has no cookie and no session here.
  expect(await page.evaluate(() => [self.origin, document.contentType])).toEqual(['null', 'image/svg+xml']);
  expect(await ask<string[]>('/contacts')).toEqual([]);
  await context.close();
});

test('a person accepts, reads, comments and acts in their own Cognis until the owner stops sharing', async ({ browser }) => {
  const state = await ask<State>('/do/share-new', 'POST');
  const { context, page, asked } = await signIn(browser, state.b, 'bob@example.com', state.password);
  await page.goto(`${state.b}/library/shared/${state.item}`);
  const reader = page.getByTestId('shared-document-reader');
  await page.getByRole('button', { name: 'Accept' }).click();
  await expect(reader).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId('shared-document-origin')).toContainText('Alice Example');
  await expect(reader.getByText('Beans').first()).toBeVisible();
  await expect.poll(() => reader.locator('img').first().evaluate(image => (image as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);

  // Code of another instance starts by itself only where the browser keeps it from contacting anybody.
  const start = reader.getByTestId('custom-view-start').getByRole('button');
  const frame = reader.getByTestId('rich-custom-frame');
  await expect(start.or(frame)).toBeVisible();
  expect(await start.isVisible()).toBe(browser.browserType().name() !== 'chromium');
  if (await start.isVisible()) await start.click();
  await expect(frame.contentFrame().locator('iframe').contentFrame().getByText('A view')).toBeVisible();

  // An action with a file.
  await reader.locator('input[type=file]').first().setInputFiles({ name: 'beans.png', mimeType: 'image/png', buffer: Buffer.from(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64') });
  await reader.getByRole('button', { name: 'Record a harvest' }).last().click();
  const runs = () => context.request.get(`${state.b}/api/v1/federation/items/${state.item}/document/action-runs`)
    .then(async response => ((await response.json()) as { items: { inputs: { photo?: unknown[] } }[] }).items);
  await expect.poll(async () => (await runs()).length).toBeGreaterThan(0);
  expect((await runs())[0].inputs.photo).toHaveLength(1);

  // A comment, which its author sees as theirs.
  const body = `Is this kale? ${Date.now()}`;
  await page.getByRole('button', { name: /^(?:Comments|Show comments)/ }).first().click();
  await page.getByRole('button', { name: 'Comment on document' }).click();
  await page.getByRole('textbox', { name: 'Comment', exact: true }).fill(body);
  await page.getByRole('button', { name: 'Send', exact: true }).click();
  const authors = async () => {
    const comments = await context.request.get(`${state.b}/api/v1/federation/items/${state.item}/document/threads`);
    const { items } = await comments.json() as { items: { entries: { body: string; author: { is_self: boolean; label: string } }[] }[] };
    return items.flatMap(thread => thread.entries).filter(entry => entry.body === body).map(entry => [entry.author.is_self, entry.author.label]);
  };
  await expect.poll(authors).toEqual([[true, 'Bob Example']]);
  expect(asked.filter(url => !url.startsWith(`${state.b}/`) && !/^(?:data|blob|about):/.test(url))).toEqual([]);

  // Paused is not over.
  await ask('/do/pause', 'POST');
  await page.reload();
  await expect(page.getByRole('heading', { name: 'Not available right now' })).toBeVisible();
  await ask('/do/resume', 'POST');
  await page.getByRole('button', { name: 'Try again' }).click();
  await expect(reader).toBeVisible({ timeout: 30_000 });
  await ask('/do/stop-sharing', 'POST');
  await page.reload();
  await expect(page.getByRole('heading', { name: 'No longer shared' })).toBeVisible();
  await expect(reader).toHaveCount(0);
  await context.close();
});

test('a family on three instances uses one live app, and the owner removes somebody who has it open', async ({ browser }) => {
  const state = await ask<State>('/do/share-family', 'POST');
  // Alice and Dora have one instance, and Bob and Carol have one each.
  const [bob, carol, dora] = await Promise.all([
    signIn(browser, state.b, 'bob@example.com', state.password),
    signIn(browser, state.k, 'carol@example.com', state.password),
    signIn(browser, state.a, 'dora@example.com', state.password),
  ]);
  const phone = await bob.context.newPage();
  await phone.setViewportSize({ width: 390, height: 844 });
  const bobs = `${state.b}/library/shared/${state.family.bob}`;
  await Promise.all([
    bob.page.goto(bobs), phone.goto(bobs), carol.page.goto(`${state.k}/library/shared/${state.family.carol}`),
    dora.page.goto(`${state.a}/library/deliverable/${state.tree}`),
  ]);
  const everybody = [bob.page, phone, carol.page, dora.page];
  const table = (page: Page) => page.locator('[data-rich-block-type="data_table"]').first();
  const tree = (page: Page) => page.getByTestId('rich-custom-frame').contentFrame().locator('iframe').contentFrame();
  const seen = async (name: string, pages = everybody) => {
    for (const page of pages) await expect(table(page).getByText(name, { exact: true }).first(), `${name} on ${page.url()}`).toBeVisible({ timeout: 30_000 });
  };
  await seen('Agnes');

  // Who has to start the view does it once, for every window and device.
  const start = bob.page.getByTestId('custom-view-start').getByRole('button');
  await expect(start.or(bob.page.getByTestId('rich-custom-frame'))).toBeVisible();
  if (browser.browserType().name() !== 'chromium') {
    const stored = bob.page.waitForResponse(answer => answer.request().method() === 'PATCH');
    await start.click();
    await expect(tree(bob.page).getByText('Bruno')).toBeVisible();
    expect((await stored).status()).toBe(200);
    await bob.page.reload();
  }
  await expect(tree(bob.page).getByText('Bruno')).toBeVisible({ timeout: 30_000 });

  // Bob adds a person. Nobody reloads, and everybody sees her, also in the drawing.
  const form = bob.page.locator('[data-rich-block-type="action"]').first();
  await form.getByLabel(/name/i).fill('Clara');
  await form.getByLabel(/born/i).fill('1984');
  await form.getByRole('button', { name: 'Add a person' }).click();
  await seen('Clara');
  await expect(tree(bob.page).getByText('Clara')).toBeVisible();
  await ask('/do/add-dita', 'POST');
  await seen('Dita');

  // One discussion. From here on nobody loads a page again, and nobody closes the list.
  const people = [bob.page, carol.page, dora.page];
  const comments = (page: Page) => page.getByRole('button', { name: /^(?:Comments|Show comments)/ }).first();
  const heard = async (body: string) => {
    for (const page of people) await expect(page.getByText(body).first(), `${body} on ${page.url()}`).toBeVisible({ timeout: 30_000 });
  };
  const reply = async (page: Page, body: string) => {
    await page.getByRole('button', { name: 'Reply', exact: true }).click();
    await page.getByPlaceholder('Reply…').fill(body);
    await page.getByRole('button', { name: 'Reply', exact: true }).click();
    await expect(page.getByPlaceholder('Reply…')).toHaveCount(0);
  };
  await comments(bob.page).click();
  await bob.page.getByRole('button', { name: 'Comment on document' }).click();
  await bob.page.getByRole('textbox').last().fill('Is Clara the daughter of Bruno?');
  await bob.page.getByRole('button', { name: /^(?:Send|Save)/ }).last().click();
  await expect(bob.page.getByText('Is Clara the daughter of Bruno?').first()).toBeVisible();
  for (const page of [carol.page, dora.page]) await comments(page).click();
  await heard('Is Clara the daughter of Bruno?');
  await expect(carol.page.getByText('Bob Example').first()).toBeVisible();
  await reply(carol.page, 'Yes, the older one.');
  await heard('Yes, the older one.');
  await reply(dora.page, 'I have a picture of her.');
  await heard('I have a picture of her.');
  // The list is beside the document and leaves its toolbar free, on every instance alike.
  const columns = await Promise.all(people.map(async page => {
    const panel = (await page.getByTestId('document-sidebar').boundingBox())!, toolbar = (await page.getByTestId('document-toolbar').first().boundingBox())!;
    await expect(page.getByTestId('document-sidebar').getByText('I have a picture of her.')).toBeVisible();
    return { width: panel.width, beside: toolbar.x + toolbar.width <= panel.x };
  }));
  expect(columns).toEqual(people.map(() => ({ width: columns[2].width, beside: true })));
  // A return to the window leaves the list as it is.
  for (const page of people) await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await bob.page.waitForTimeout(3000);
  for (const body of ['Is Clara the daughter of Bruno?', 'Yes, the older one.', 'I have a picture of her.']) await heard(body);

  // The chat adds somebody too, and he is there for the others.
  await bob.page.reload();
  await bob.page.getByRole('button', { name: 'Chat about this document' }).first().click();
  const chat = bob.page.getByTestId('document-chat-panel');
  await chat.getByTestId('document-chat-message').fill('Please add Emil, born in 2020, below Clara.');
  await chat.getByRole('button', { name: 'Send message' }).click();
  await expect(chat.getByText('I added Emil below Clara. He was born in 2020.')).toBeVisible({ timeout: 60_000 });
  await expect(bob.page.getByTestId('document-sidebar').getByRole('tab', { name: 'Chat' })).toHaveAttribute('aria-selected', 'true');
  await bob.page.getByRole('button', { name: 'Hide chat' }).first().click();
  await seen('Emil');

  // Alice changes the app itself. Everybody has the new one, and the one before in the history.
  const note = 'The family meets in June.';
  await ask('/do/revise-tree', 'POST');
  for (const page of everybody) await expect(page.getByText(note).first(), `the new revision on ${page.url()}`).toBeVisible({ timeout: 30_000 });
  for (const [page, name] of [[bob.page, 'shared-revision'], [dora.page, 'deliverable-revision']] as const) {
    await page.locator('summary[aria-label="More document actions"]:visible').first().click();
    await page.getByTestId(`${name}-toggle`).first().click();
    await page.getByTestId(`${name}-option`).filter({ hasText: 'Revision 1' }).first().click();
    await expect(page.getByText(note)).toHaveCount(0, { timeout: 30_000 });
    // An older definition shows the data of today, and the comments that were made on it.
    await seen('Emil', [page]);
    if (!await page.getByText('Is Clara the daughter of Bruno?').first().isVisible()) await comments(page).click();
    await expect(page.getByText('Is Clara the daughter of Bruno?').first()).toBeVisible();
  }
  await expect(bob.page).toHaveURL(/\?revision=dlv_/);
  await bob.page.goto(bobs);
  await expect(bob.page.getByText(note).first()).toBeVisible({ timeout: 30_000 });

  // It has a place in the app.
  await bob.page.getByTestId('shared-document-star').click();
  await expect(bob.page.getByTestId('shared-document-star')).toHaveAttribute('aria-pressed', 'true');
  await bob.page.goto(`${state.b}/`);
  await bob.page.locator(`[data-testid="dashboard-starred-shared"][href$="${state.family.bob}"]`).click();
  await expect(bob.page.getByTestId('dashboard-shared-document').getByText('Agnes').first()).toBeVisible({ timeout: 30_000 });
  // The side panel of a window belongs to the window, which has room for it beside the document.
  const frame = bob.page.locator('[data-window-key]').filter({ has: bob.page.getByTestId('dashboard-shared-document') });
  const narrow = (await frame.boundingBox())!.width;
  await frame.getByRole('button', { name: 'Open document sidebar' }).click();
  await expect(frame.getByTestId('document-sidebar')).toBeVisible();
  await expect.poll(async () => Math.round((await frame.boundingBox())!.width - narrow)).toBe(Math.round((await frame.getByTestId('document-sidebar').boundingBox())!.width));

  // Carol has it open when the owner removes her.
  await ask('/do/remove-carol', 'POST');
  await expect(carol.page.getByRole('heading', { name: 'No longer shared' })).toBeVisible({ timeout: 30_000 });
  await expect(carol.page.getByText('Agnes')).toHaveCount(0);
  await expect(phone.getByText('Agnes').first()).toBeVisible();
  for (const [{ asked }, home] of [[bob, state.b], [carol, state.k]] as const) expect(asked.filter(url => !url.startsWith(`${home}/`) && !/^(?:data|blob|about):/.test(url))).toEqual([]);
  await Promise.all([bob, carol, dora].map(({ context }) => context.close()));
});
