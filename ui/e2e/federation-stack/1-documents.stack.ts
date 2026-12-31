import { readFile } from 'node:fs/promises';
import { expect, test, type FrameLocator, type Page } from '@playwright/test';
import { accept, asked, differences, handle, moreActions, openSharing, origin, picture, refused, removal, script, shareDocument, signIn, tool, unique, type Name, type Person } from './stack';

const FAMILY = [{ name: 'Agnes', born: 1931, parent: '' }, { name: 'Bruno', born: 1958, parent: 'Agnes' }];
/** A custom view that draws everybody below their parent. */
const TREE = `<style>ul{display:flex;gap:12px;justify-content:center;padding:14px 0 0;margin:0}li{display:flex;flex-direction:column;align-items:center;list-style:none}
b{padding:8px 14px;border:1px solid GrayText;border-radius:12px}</style><div id="tree"></div><script>
const draw=data=>{const people=data.people||[],names=people.map(p=>p.name);const below=parent=>{const list=document.createElement('ul');
for(const p of people.filter(o=>(names.includes(o.parent)?o.parent:'')===parent)){const item=document.createElement('li'),card=document.createElement('b');
card.textContent=p.name;item.append(card,below(p.name));list.append(item)}return list.children.length?list:''};document.getElementById('tree').replaceChildren(below(''))};
draw(cognis.data);cognis.on('data',draw)</script>`;

function family(title: string, note: string): Record<string, unknown> {
  const person = { name: '{{ inputs.name }}', born: '{{ inputs.born }}', parent: '{{ inputs.parent }}' };
  return {
    title,
    data_sources: { people: { artifact: '{{result:0:artifact_id}}' } },
    actions: {
      add_person: {
        label: 'Add a person',
        inputs: {
          name: { type: 'text', max_length: 80 },
          born: { type: 'number', min: 1800, max: 2100, default: 2000, integer: true },
          parent: { type: 'text', max_length: 80, default: 'Bruno' },
        },
        workflow: { steps: [{ name: 'add', type: 'tool_call', tool_call: {
          tool: 'artifact_write', allow_side_effects: true,
          args: { supersedes: '{{ sources.people }}', patch: [{ op: 'add', path: '/-', value: person }] },
        } }] },
      },
    },
    blocks: [
      { type: 'markdown', content: note },
      { type: 'custom', title: 'The tree', source: TREE, height: 260, fallback: 'The tree of the family.',
        data: { people: { query: 'select name, born, parent from people order by born' } } },
      { type: 'data_table', title: 'People', row_key: 'name', columns: [{ key: 'name', label: 'Name' }, { key: 'born', label: 'Born' }],
        rows: { query: 'select name, born from people order by born' } },
      { type: 'action', title: 'A new person', run: 'add_person' },
    ],
    chat: { greeting: 'Ask me about the family.', suggestions: ['Who is the oldest?'], instructions: 'Never mention the inheritance.' },
  };
}
const table = (page: Page) => page.locator('[data-rich-block-type="data_table"]').first();
const tree = (page: Page): FrameLocator => page.getByTestId('rich-custom-frame').contentFrame().locator('iframe').contentFrame();
async function shows(people: Person[], text: string): Promise<void> {
  for (const { page } of people) await expect(table(page).getByText(text, { exact: true }).first(), `${text} on ${page.url()}`).toBeVisible();
}
async function hear(people: Person[], body: string): Promise<void> {
  for (const { page } of people) await expect(page.getByText(body).first(), `${body} on ${page.url()}`).toBeVisible();
}
const comments = (page: Page) => page.getByRole('button', { name: /^(?:Comments|Show comments)/ }).first();
async function reply(page: Page, body: string): Promise<void> {
  await page.getByRole('button', { name: 'Reply', exact: true }).click();
  await page.getByPlaceholder('Reply…').fill(body);
  await page.getByRole('button', { name: 'Reply', exact: true }).click();
  await expect(page.getByPlaceholder('Reply…')).toHaveCount(0);
}
async function addPerson(page: Page, name: string, born: string): Promise<void> {
  const form = page.locator('[data-rich-block-type="action"]').first();
  await form.getByLabel(/name/i).fill(name);
  await form.getByLabel(/born/i).fill(born);
  await form.getByRole('button', { name: 'Add a person' }).click();
}
/** Let alice's agent write a document in a chat, and return its ID. */
async function written(alice: Person, title: string): Promise<string> {
  await expect.poll(async () => (await alice.call<{ items: { title: string }[] }>('GET', `/library/items?q=${encodeURIComponent(title)}&kind=deliverable`)).items.length, { timeout: 60_000 }).toBeGreaterThan(0);
  const { items } = await alice.call<{ items: { id: string }[] }>('GET', `/library/items?q=${encodeURIComponent(title)}&kind=deliverable`);
  return items[0].id;
}

test('a family on three instances uses one live app like people on the same instance', async ({ browser, browserName }) => {
  const [alice, dora, bob, carol] = await Promise.all((['alice', 'dora', 'bob', 'carol'] as Name[]).map(name => signIn(browser, name)));
  const everybody = [dora, bob, carol];
  const title = unique('Family tree');
  await script(`Write ${title}`,
    [tool('artifact_write', { filename: 'people.json', mime_type: 'application/json', content: JSON.stringify(FAMILY) })],
    [{ call: 'write_deliverable', args: { action: 'rich', payload: family(title, 'Everybody we know of.') } }],
    [{ text: 'The family tree is ready.' }]);
  const chat = await alice.chatWith('alice-helper', `Write ${title}`);
  await expect(alice.page.getByText('The family tree is ready.')).toBeVisible({ timeout: 90_000 });
  const document = await written(alice, title);

  // One dialog for people here and elsewhere.
  await alice.goto(`/library/deliverable/${document}`);
  for (const whom of ['dora@example.com', handle('bob'), handle('carol')]) await shareDocument(alice, whom);
  await picture(alice.page, '1-share-dialog');
  const [bobs, carols] = await Promise.all([accept(bob, title), accept(carol, title)]);
  await Promise.all([dora.goto(`/library/deliverable/${document}`), bob.goto(`/library/shared/${bobs}`), carol.goto(`/library/shared/${carols}`)]);
  await shows(everybody, 'Agnes');
  if (browserName !== 'chromium') {
    // Code of another instance starts by itself only in Chromium (10.4).
    for (const { page } of [bob, carol]) await page.getByTestId('custom-view-start').getByRole('button').click();
  }
  for (const { page } of everybody) await expect(tree(page).getByText('Bruno')).toBeVisible();
  console.log('the app', JSON.stringify(await differences(dora, bob)));
  await picture(dora.page, '1-app-dora-same-instance');
  await picture(bob.page, '1-app-bob-other-instance');

  // Everybody adds somebody, and nobody loads the page again.
  for (const [person, name, born] of [[bob, 'Clara', '1984'], [dora, 'Dita', '1990'], [carol, 'Emil', '2011']] as const) {
    await addPerson(person.page, name, born);
    await shows(everybody, name);
    for (const { page } of everybody) await expect(tree(page).getByText(name)).toBeVisible();
  }

  // One discussion.
  const question = `Is Clara the daughter of Bruno in ${title}?`;
  for (const { page } of everybody) await comments(page).click();
  await bob.page.getByRole('button', { name: 'Comment on document' }).click();
  await bob.page.getByRole('textbox', { name: 'Comment', exact: true }).fill(question);
  await bob.page.getByRole('button', { name: 'Send', exact: true }).click();
  await hear(everybody, question);
  await reply(carol.page, 'Yes, the older one.');
  await hear(everybody, 'Yes, the older one.');
  await reply(dora.page, 'I have a picture of her.');
  await hear(everybody, 'I have a picture of her.');
  await expect(dora.page.getByText('Bob Example').first()).toBeVisible();
  await expect(carol.page.getByText('Dora Example').first()).toBeVisible();
  for (const { page } of [bob, carol]) await expect(page.locator('body')).not.toContainText('@example.com');
  await picture(carol.page, '1-comments-carol');

  // The chat of the document. Each person has their own, and the agent of the owner answers.
  for (const person of [bob, dora]) {
    const text = `Who is the oldest in ${title} for ${person.name}?`;
    await script(text, [{ text: `Agnes, dear ${person.name}. She was born in 1931.` }]);
    await person.page.getByRole('button', { name: 'Chat about this document' }).first().click();
    const panel = person.page.getByTestId('document-chat-panel');
    await expect(panel.getByText('Ask me about the family.')).toBeVisible();
    await panel.getByTestId('document-chat-message').fill(text);
    await panel.getByRole('button', { name: 'Send message' }).click();
    await expect(panel.getByText(`Agnes, dear ${person.name}.`)).toBeVisible({ timeout: 60_000 });
    await picture(person.page, `1-document-chat-${person.name}`);
  }
  await expect(bob.page.getByText('dear dora')).toHaveCount(0);

  // Alice changes the app itself. Everybody has the new one, and the one before in the history.
  const note = `The family meets in June, says ${title}.`;
  await script(`Revise ${title}`,
    [{ call: 'write_deliverable', args: { action: 'rich', supersedes: document, payload: { ...family(title, note), data_sources: { people: { artifact: await peopleOf(alice, title) } } } } }],
    [{ text: 'It has the date now.' }]);
  await alice.goto(`/chat/${chat}`);
  await alice.send(`Revise ${title}`);
  await expect(alice.page.getByText('It has the date now.')).toBeVisible({ timeout: 60_000 });
  await hear(everybody, note);
  for (const person of [dora, bob]) {
    await moreActions(person);
    await person.page.locator('[data-testid$="revision-toggle"]:visible').first().click();
    await person.page.locator('[data-testid$="revision-option"]:visible').filter({ hasText: /Revision 1\b/ }).first().click();
    await expect(person.page.getByText('Everybody we know of.')).toBeVisible();
    await expect(person.page.getByText(note)).toHaveCount(0);
    await shows([person], 'Emil');
    if (browserName === 'chromium' || person === dora) await expect(tree(person.page).getByText('Emil')).toBeVisible();
    await picture(person.page, `1-older-revision-${person.name}`);
  }
  console.log('an older revision', JSON.stringify(await differences(dora, bob)));
  // An older revision can be commented on too, and both see it.
  const about = `This is the old one of ${title}.`;
  for (const { page } of [dora, bob]) {
    // The panel is open, on the tab that each of them used last.
    await page.getByRole('tab', { name: /^Comments/ }).click();
    await expect(page.getByRole('button', { name: 'Comment on document' })).toBeVisible();
  }
  await bob.page.getByRole('button', { name: 'Comment on document' }).click();
  await bob.page.getByRole('textbox', { name: 'Comment', exact: true }).fill(about);
  await bob.page.getByRole('button', { name: 'Send', exact: true }).click();
  await hear([dora, bob], about);

  // The owner removes somebody who has it open, here and elsewhere.
  await alice.goto(`/library/deliverable/${await written(alice, title)}`);
  await openSharing(alice);
  await alice.page.getByRole('dialog', { name: 'Share document', exact: true }).getByRole('tab', { name: 'Share with people' }).click();
  await removal(alice, handle('carol')).click();
  await expect(carol.page.getByRole('heading', { name: 'No longer shared' })).toBeVisible();
  await expect(carol.page.getByText('Agnes')).toHaveCount(0);
  await bob.goto(`/library/shared/${bobs}`);
  await shows([bob], 'Agnes');

  expect(await asked(title, 'k'), 'no model of bob takes part').toEqual([]);
  expect(await refused(), 'browsers asked only their own instance').toEqual([]);
  for (const person of everybody) console.log(person.name, JSON.stringify(person.problems));
  await Promise.all([alice, ...everybody].map(person => person.close()));
});

test('a file is read, commented and downloaded here and elsewhere', async ({ browser }) => {
  const [alice, dora, bob] = await Promise.all((['alice', 'dora', 'bob'] as Name[]).map(name => signIn(browser, name)));
  const name = unique('Recipe').replace(' ', '-');
  const text = `# Dumplings of ${name}\n\nFlour, eggs and a lot of patience.\n`;
  const uploaded = await alice.api.post(`${alice.home}/api/v1/artifacts/upload`, { multipart: { file: { name: `${name}.md`, mimeType: 'text/markdown', buffer: Buffer.from(text) } } });
  expect(uploaded.ok(), await uploaded.text()).toBe(true);
  const file = (await uploaded.json() as { artifact_id: string }).artifact_id;
  await alice.goto(`/library/artifact/${file}`);
  for (const whom of ['dora@example.com', handle('bob')]) await shareDocument(alice, whom, { comment: true });
  await picture(alice.page, '1-file-share-dialog');
  await dora.goto(`/library/artifact/${file}`);
  await bob.goto(`/library/shared/${await accept(bob, name)}`);
  for (const { page } of [dora, bob]) await expect(page.getByText('a lot of patience').first()).toBeVisible();
  console.log('a file', JSON.stringify(await differences(dora, bob)));
  await picture(dora.page, '1-file-dora');
  await picture(bob.page, '1-file-bob');
  const question = `How many eggs in ${name}?`;
  for (const { page } of [dora, bob]) await comments(page).click();
  await bob.page.getByRole('button', { name: 'Comment on document' }).click();
  await bob.page.getByRole('textbox', { name: 'Comment', exact: true }).fill(question);
  await bob.page.getByRole('button', { name: 'Send', exact: true }).click();
  await hear([bob], question);
  // Uploads have no live discussion, not on one instance either.
  await dora.loaded();
  await dora.page.reload();
  await expect(comments(dora.page)).toBeVisible();
  if (!await dora.page.getByText(question).first().isVisible()) await comments(dora.page).click();
  await hear([bob, dora], question);
  for (const person of [dora, bob]) {
    const button = person.page.getByRole('link', { name: /^Download/ }).or(person.page.getByRole('button', { name: /^Download/ }));
    if (!await button.first().isVisible()) await moreActions(person);
    const [download] = await Promise.all([person.page.waitForEvent('download'), button.first().click()]);
    expect(await readFile(await download.path(), 'utf8'), `the file that ${person.name} downloads`).toBe(text);
  }

  // Scripts in a file of another instance never run, and what it loads from elsewhere is not asked for.
  const active = `<h1>Menu of ${name}</h1><p id="says">Soup</p><img src="${origin('a')}/seen.png"><script>document.getElementById('says').textContent = 'A script ran in ' + origin; fetch('${origin('a')}/seen')</script>`;
  const page = await alice.api.post(`${alice.home}/api/v1/artifacts/upload`, { multipart: { file: { name: `${name}.html`, mimeType: 'text/html', buffer: Buffer.from(active) } } });
  await alice.goto(`/library/artifact/${(await page.json() as { artifact_id: string }).artifact_id}`);
  await shareDocument(alice, handle('bob'), { comment: true });
  await bob.goto(`/library/shared/${await accept(bob, `${name}.html`)}`);
  const foreign = bob.page.getByTestId('foreign-html').contentFrame();
  await expect(foreign.getByRole('heading', { name: `Menu of ${name}` })).toBeVisible();
  await expect(foreign.locator('#says')).toHaveText('Soup');
  await picture(bob.page, '1-foreign-html');
  expect(await refused(), 'browsers asked only their own instance').toEqual([]);
  for (const person of [dora, bob]) console.log(person.name, JSON.stringify(person.problems));
  await Promise.all([alice, dora, bob].map(person => person.close()));
});

/** The file with the people of a family tree, by its newest revision. */
async function peopleOf(alice: Person, title: string): Promise<string> {
  const { items } = await alice.call<{ items: { id: string }[] }>('GET', `/library/items?q=${encodeURIComponent(title)}&kind=deliverable`);
  const shown = await alice.call<{ rich_payload: { data_sources: { people: { artifact: string } } } }>('GET', `/deliverables/${items[0].id}`);
  return shown.rich_payload.data_sources.people.artifact;
}
