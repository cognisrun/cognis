import { expect, test } from '@playwright/test';
import { accept, asked, createAgent, differences, handle, moreActions, pick, picture, refused, release, script, signIn, sql, tool, unique, type Name, type Person } from './stack';

// Here a tab says how many there are.
const tab = (person: Person, name: string) => person.page.getByRole('tab', { name: new RegExp(`^${name}(?: \\d+)?$`) });
const tabs = (person: Person) => person.page.getByRole('tab').evaluateAll(nodes => nodes.map(node => (node.textContent ?? '').replace(/\d+/g, '').trim()));

/** Something in a list. For a member here it is a button that opens a window. */
const entry = (person: Person, name: RegExp) => person.page.getByRole('tabpanel').getByRole('link', { name }).or(person.page.getByRole('tabpanel').getByRole('button', { name })).first();
/** Open the files of a project. For a member here a chat is still open in a window on it. */
async function openFiles(person: Person, id: string, here: boolean): Promise<void> {
  await person.goto(`/projects/${id}`);
  await expect(person.page.getByRole('tab', { name: 'Overview' })).toBeVisible();
  const windows = person.page.getByRole('button', { name: 'Close', exact: true });
  if (here) {
    // It comes back a moment after the page.
    await windows.first().click();
    await expect(windows).toHaveCount(0);
  }
  await tab(person, here ? 'Resources' : 'Documents').click();
  if (here) await person.page.getByRole('tab', { name: 'Files', exact: true }).click();
}
const PHOTO = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==';
/** Add somebody on the Sharing tab of the project that is open. */
async function invite(owner: Person, whom: string, role: 'viewer' | 'member'): Promise<void> {
  const form = owner.page.locator('form').filter({ has: owner.page.getByTestId('people-picker') });
  await pick(form, whom);
  await form.getByLabel('Role').selectOption(role);
  await form.getByRole('button', { name: 'Invite' }).click();
  await expect(owner.page.getByTestId('project-members')).toContainText(new RegExp(whom.replace(/^@/, '').split('@')[0], 'i'));
}

/** Create a project of alice with an agent for its members. */
async function garden(alice: Person): Promise<{ name: string; project: string; agentId: string }> {
  const name = unique('Garden');
  const agentId = await createAgent(alice, `Gardener of ${name}`, 'You know the garden.');
  const { project_id: project } = await alice.call<{ project_id: string }>('POST', '/projects', { name, description: 'Beds and beans.', instructions: `Water ${name} before the sun.` });
  await alice.call('PUT', `/projects/${project}/agents/${agentId}`, { is_default: true, shared_with_members: true, executor_scope: 'owner_executor' });
  return { name, project, agentId };
}
/** Start a chat of alice in a project, and let the agent answer. Returns its ID. */
async function projectChat(alice: Person, agentId: string, project: string, text: string, answer: string): Promise<string> {
  const chat = await alice.call<{ conversation_id: string }>('POST', '/conversations', { agent_id: agentId, project_id: project, visibility: 'project', title: text, context: { type: 'web', ref: null, platform_data: {}, memory_labels: {} } });
  await alice.goto(`/chat/${chat.conversation_id}`);
  await alice.send(text);
  await expect(alice.page.getByText(answer).last()).toBeVisible({ timeout: 60_000 });
  return chat.conversation_id;
}

test('a project has members and viewers here and elsewhere', async ({ browser }) => {
  const [alice, dora, bob, erik] = await Promise.all((['alice', 'dora', 'bob', 'erik'] as Name[]).map(name => signIn(browser, name)));
  const { name, project, agentId } = await garden(alice);
  // What is in it: a document and a chat for everybody, and a private chat.
  const make = `Write down the plan of ${name}`;
  await script(make, [tool('artifact_write', { filename: 'beds.md', mime_type: 'text/markdown', content: `# Beds of ${name}\n\nBeans in the north.` })], [{ text: `The beans go north in ${name}.` }]);
  const secret = `This is PRIVATE about ${name}`;
  await script(secret, [{ text: 'PRIVATE answer.' }]);
  for (const [text, visibility] of [[make, 'project'], [secret, 'private']] as const) {
    const chat = await alice.call<{ conversation_id: string }>('POST', '/conversations', { agent_id: agentId, project_id: project, visibility, title: text, context: { type: 'web', ref: null, platform_data: {}, memory_labels: {} } });
    await alice.goto(`/chat/${chat.conversation_id}`);
    if (visibility === 'project') {
      await alice.page.locator('input[type=file]').last().setInputFiles({ name: 'photo.png', mimeType: 'image/png', buffer: Buffer.from(PHOTO, 'base64') });
      await expect(alice.page.getByText('photo.png').or(alice.page.getByRole('img', { name: /photo\.png/ })).last()).toBeVisible();
    }
    await alice.send(text);
    await expect(alice.page.getByText(visibility === 'project' ? `The beans go north in ${name}.` : 'PRIVATE answer.').last()).toBeVisible({ timeout: 60_000 });
  }

  await alice.goto(`/projects/${project}?tab=sharing`);
  await invite(alice, 'dora@example.com', 'member');
  await invite(alice, handle('bob'), 'member');
  await invite(alice, handle('erik'), 'viewer');
  await picture(alice.page, '5-sharing');
  const [bobs, eriks] = await Promise.all([accept(bob, name), accept(erik, name)]);
  await Promise.all([dora.goto(`/projects/${project}`), bob.goto(`/projects/${bobs}`), erik.goto(`/projects/${eriks}`)]);
  for (const person of [dora, bob, erik]) await expect(person.page.getByRole('heading', { name }).first()).toBeVisible();
  await expect(bob.page.getByTestId('project-role')).toHaveText('Member');
  await expect(erik.page.getByTestId('project-role')).toHaveText('Viewer');
  console.log('tabs', JSON.stringify({ dora: await tabs(dora), bob: await tabs(bob), erik: await tabs(erik) }));
  console.log('project page', JSON.stringify(await differences(dora, bob)));
  await picture(dora.page, '5-project-dora');
  await picture(bob.page, '5-project-bob');
  await expect(erik.page.getByRole('button', { name: 'New chat in project' })).toHaveCount(0);

  // Everybody reads the shared chat and the document, and nobody the private one.
  for (const person of [dora, bob, erik]) {
    await tab(person, 'Conversations').click();
    const shared = entry(person, new RegExp(`plan of ${name}`));
    await expect(shared).toBeVisible();
    await expect(person.page.locator('body')).not.toContainText('PRIVATE');
    await shared.click();
    await expect(person.page.getByText(`The beans go north in ${name}.`).last()).toBeVisible();
    await picture(person.page, `5-shared-chat-${person.name}`);
  }
  console.log('shared chat', JSON.stringify(await differences(dora, bob)));
  for (const [person, id] of [[dora, project], [bob, bobs], [erik, eriks]] as const) {
    await openFiles(person, id, person === dora);
    await entry(person, /beds\.md/).click();
    await expect(person.page.getByText('Beans in the north.').last()).toBeVisible();
    // What somebody attached in the chat is there too.
    await openFiles(person, id, person === dora);
    await expect(entry(person, /photo\.png/)).toBeVisible();
  }

  // A member chats with the agent of the project. The project's instructions reach it.
  const water = `Shall I water ${name}?`;
  await script(water, [{ text: `Yes, ${name} before the sun.` }]);
  for (const [person, id] of [[dora, project], [bob, bobs]] as const) {
    await person.goto(`/projects/${id}`);
    await person.page.getByRole('button', { name: 'New chat in project' }).first().click();
    await expect(person.page.getByRole('textbox', { name: /message/i }).last()).toBeEditable();
    await person.page.getByRole('textbox', { name: /message/i }).last().fill(`${water} asks ${person.name}`);
    await person.page.getByRole('button', { name: /^(?:Send|Start conversation)$/ }).last().click();
    await expect(person.page.getByText(`Yes, ${name} before the sun.`).last()).toBeVisible({ timeout: 60_000 });
    await picture(person.page, `5-own-chat-${person.name}`);
  }
  // Bob's chat is there for dora, until he makes it private.
  await dora.goto(`/projects/${project}?tab=conversations`);
  const bobsChat = entry(dora, /asks bob/);
  await expect(bobsChat).toBeVisible();
  await bob.page.waitForURL(/\/chat\/conv_/);
  await bob.page.getByTestId('chat-header-info').click();
  await bob.page.getByTestId('conversation-visibility-project').click();
  await expect(bob.page.getByTestId('conversation-visibility-private')).toBeVisible();
  await expect(async () => { await dora.loaded(); await dora.page.reload(); await expect(dora.page.getByText(water).first()).toBeVisible({ timeout: 10_000 }); await expect(bobsChat).toHaveCount(0, { timeout: 2_000 }); }).toPass({ timeout: 60_000 });

  // The owner removes him while he has it open.
  await bob.goto(`/projects/${bobs}`);
  await expect(bob.page.getByTestId('project-role')).toHaveText('Member');
  await alice.goto(`/projects/${project}?tab=sharing`);
  await alice.page.getByTestId('remote-member').filter({ hasText: 'Bob' }).getByRole('button', { name: 'Remove' }).click();
  const sure = alice.page.getByRole('dialog').getByRole('button', { name: /Remove|Revoke/ });
  if (await sure.isVisible({ timeout: 2_000 }).catch(() => false)) await sure.click();
  await expect(bob.page.getByTestId('shared-project-problem')).toContainText('No longer shared', { timeout: 60_000 });
  await erik.goto(`/projects/${eriks}`);
  await expect(erik.page.getByTestId('project-role')).toHaveText('Viewer');
  expect(await refused(), 'browsers asked only their own instance').toEqual([]);
  for (const person of [dora, bob, erik]) console.log(person.name, JSON.stringify(person.problems));
  await Promise.all([alice, dora, bob, erik].map(person => person.close()));
});

const SHOWN = `SELECT i.id AS id, i.title AS title,
  (SELECT CAST(to_json(list({'id': n.id, 'text': n.text, 'author': regexp_replace(n.author, '^user:', ''), 'at': CAST(n.created_at AS VARCHAR),
     'edited': false, 'internal': n.author} ORDER BY n.created_at)) AS VARCHAR) FROM w.notes n WHERE n.item_id = i.id) AS notes
  FROM w.items i`;
/** A list whose items have private notes, as the Work board has them. */
const board = (title: string, ledger: string, note: string) => ({
  title,
  data_sources: { w: { artifact: ledger } },
  actions: { note: { label: 'Note', inputs: { text: { type: 'text', max_length: 200 } }, workflow: { steps: [{ name: 'save', type: 'tool_call', tool_call: {
    tool: 'data_sql', allow_side_effects: true, args: { sources: { w: '{{ sources.w }}' }, params: { text: '{{ inputs.text }}' }, commit: 'note',
      sql: ["INSERT INTO w.notes SELECT 'note:' || CAST(epoch_us(now()) AS VARCHAR), 'roof', $text, current_actor(), now()"] },
  } }] } } },
  blocks: [{ type: 'markdown', content: note }, {
    type: 'data_table', layout: 'items', row_key: 'id', columns: ['id', 'title', 'notes'].map(key => ({ key, label: key })), rows: { query: SHOWN },
    item: { title_column: 'title', detail: { notes: { list_column: 'notes', add: { run: 'note', text_input: 'text' } } } },
  }],
});

test('a document of a project has its notes, its discussion and its history here and elsewhere', async ({ browser }) => {
  const [alice, dora, bob] = await Promise.all((['alice', 'dora', 'bob'] as Name[]).map(name => signIn(browser, name)));
  const { name, project, agentId } = await garden(alice);
  const title = `Work in ${name}`;
  await script(`List the work of ${name}`,
    [tool('data_sql', { save_as: { format: 'duckdb' }, sql: ['CREATE TABLE items (id TEXT, title TEXT)', "INSERT INTO items VALUES ('roof', 'Mend the roof')",
      'CREATE TABLE notes (id TEXT, item_id TEXT, text TEXT, author TEXT, created_at TIMESTAMPTZ)'] })],
    [{ call: 'write_deliverable', args: { action: 'rich', payload: board(title, '{{result:0:artifact_id}}', 'Everything that waits.') } }], [{ text: 'It is a list now.' }]);
  const chat = await projectChat(alice, agentId, project, `List the work of ${name}`, 'It is a list now.');
  const first = (await alice.call<{ items: { id: string }[] }>('GET', `/library/items?q=${encodeURIComponent(title)}&kind=deliverable`)).items[0].id;
  await alice.goto(`/projects/${project}?tab=sharing`);
  for (const whom of ['dora@example.com', handle('bob')]) await invite(alice, whom, 'member');
  await dora.goto(`/library/deliverable/${first}`);
  await bob.goto(`/library/shared/${await accept(bob, name)}-${first}`);

  // Private notes, with the name of whoever wrote them.
  const notes = (person: Person) => person.page.getByTestId('item-notes');
  for (const { page } of [dora, bob]) await page.getByText('Mend the roof').first().click();
  for (const person of [dora, bob]) {
    await notes(person).getByRole('textbox', { name: 'Write a private note' }).fill(`${person.name} has a ladder`);
    await notes(person).getByRole('button', { name: 'Save' }).click();
    for (const reader of [dora, bob]) await expect(notes(reader)).toContainText(`${person.name} has a ladder`, { timeout: 60_000 });
  }
  await expect(notes(bob)).toContainText('Dora Example');
  await expect(notes(dora)).toContainText('Bob Example');
  await expect(notes(bob)).not.toContainText('@example.com');
  for (const person of [dora, bob]) await picture(person.page, `5-notes-${person.name}`);
  console.log('notes', JSON.stringify(await differences(dora, bob)));
  for (const { page } of [dora, bob]) await page.keyboard.press('Escape');

  // One discussion.
  const question = `Who pays for the tiles in ${name}?`;
  for (const { page } of [dora, bob]) await page.getByRole('button', { name: /^(?:Comments|Show comments)/ }).first().click();
  await bob.page.getByRole('button', { name: 'Comment on document' }).click();
  await bob.page.getByRole('textbox', { name: 'Comment', exact: true }).fill(question);
  await bob.page.getByRole('button', { name: 'Send', exact: true }).click();
  for (const { page } of [dora, bob]) await expect(page.getByText(question).first()).toBeVisible();

  // A new revision arrives, and the one before is in the history.
  const added = `The roof of ${name} comes first.`;
  const { rich_payload: { data_sources: { w: { artifact: ledger } } } } = await alice.call<{ rich_payload: { data_sources: { w: { artifact: string } } } }>('GET', `/deliverables/${first}`);
  await script(`Revise the work of ${name}`, [{ call: 'write_deliverable', args: { action: 'rich', supersedes: first, payload: board(title, ledger, added) } }], [{ text: 'It says so now.' }]);
  await alice.goto(`/chat/${chat}`);
  await alice.send(`Revise the work of ${name}`);
  await expect(alice.page.getByText('It says so now.')).toBeVisible({ timeout: 60_000 });
  for (const person of [dora, bob]) {
    await expect(person.page.getByText(added).first()).toBeVisible({ timeout: 60_000 });
    await moreActions(person);
    await person.page.locator('[data-testid$="revision-toggle"]:visible').first().click();
    await person.page.locator('[data-testid$="revision-option"]:visible').filter({ hasText: /Revision 1\b/ }).first().click();
    await expect(person.page.getByText('Everything that waits.')).toBeVisible();
    await expect(person.page.getByText(added)).toHaveCount(0);
    await picture(person.page, `5-older-revision-${person.name}`);
  }
  console.log('an older revision', JSON.stringify(await differences(dora, bob)));
  expect(await refused(), 'browsers asked only their own instance').toEqual([]);
  for (const person of [dora, bob]) console.log(person.name, JSON.stringify(person.problems));
  await Promise.all([alice, dora, bob].map(person => person.close()));
});

test('an agent that leaves a project stops its work for people elsewhere', async ({ browser }) => {
  const [alice, dora, bob] = await Promise.all((['alice', 'dora', 'bob'] as Name[]).map(name => signIn(browser, name)));
  const { name, project, agentId } = await garden(alice);
  await alice.goto(`/projects/${project}?tab=sharing`);
  for (const whom of ['dora@example.com', handle('bob')]) await invite(alice, whom, 'member');
  const bobs = await accept(bob, name);
  const long = `Think long about ${name}`;
  await script(long, [{ hold: `never ${name}` }, { text: 'This must never be shown.' }]);
  for (const [person, id] of [[dora, project], [bob, bobs]] as const) {
    await person.goto(`/projects/${id}`);
    await person.page.getByRole('button', { name: 'New chat in project' }).first().click();
    await person.page.getByRole('textbox', { name: /message/i }).last().fill(`${long}, asks ${person.name}`);
    await person.page.getByRole('button', { name: /^(?:Send|Start conversation)$/ }).last().click();
  }
  const task = () => sql('a', `select state, coalesce(error_code, '') from a2a_tasks where agent_id = '${agentId}'`);
  await expect.poll(task, { timeout: 60_000 }).toEqual(['working|']);
  await expect.poll(async () => (await asked(long, 'a')).filter(one => one.tools).length, { timeout: 60_000 }).toBe(2);

  // Alice takes the agent back on the project's page.
  await alice.goto(`/projects/${project}?tab=agents`);
  const ended = Date.now();
  await alice.call('PUT', `/projects/${project}/agents/${agentId}`, { is_default: true, shared_with_members: false, executor_scope: 'owner_executor' });
  await expect.poll(task, { timeout: 40_000 }).toEqual(['rejected|access_ended']);
  await expect(bob.page.getByRole('button', { name: /^(?:Stop active|Cancel) turn$/ })).toHaveCount(0, { timeout: 60_000 });
  console.log('stopped after', Date.now() - ended, 'ms; dora still waits:', await dora.page.getByRole('button', { name: /^(?:Stop active|Cancel) turn$/ }).count());
  await expect(bob.page.getByText('This must never be shown.')).toHaveCount(0);
  await picture(bob.page, '5-agent-left-bob');
  await picture(dora.page, '5-agent-left-dora');
  await release(`never ${name}`);
  await Promise.all([alice, dora, bob].map(person => person.close()));
});
