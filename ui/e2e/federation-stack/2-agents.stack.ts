import { expect, test, type Browser, type Page } from '@playwright/test';
import { accept, asked, compose, createAgent, handle, incoming, memories, picture, refused, release, script, sessions, shareAgent, signIn, sql, startWith, tool, unique, type Asked, type Person } from './stack';

const foreign = (page: Page) => page.locator('[data-foreign-instance="a.example.test"]');
const stop = (page: Page) => page.getByRole('button', { name: /^(?:Stop active|Cancel) turn$/ });
// The first 240 characters of an answer are held back, because it could still turn into a call of a tool.
const INTRODUCTION = 'Prague is quiet in the first weeks of April, and most of the gardens are open by then. I would keep every day to one side of the river, so that you walk a lot and change trams only once or twice. Take a tram when it rains, because the old streets are slippery then. On the first day take Kampa. ';

/** Create an agent of alice, and share it with bob, who accepts it, and with dora. */
async function travelAgent(browser: Browser): Promise<{ alice: Person; dora: Person; bob: Person; name: string; agentId: string; item: string }> {
  const [alice, dora, bob] = await Promise.all((['alice', 'dora', 'bob'] as const).map(name => signIn(browser, name)));
  const name = unique('Travel');
  const agentId = await createAgent(alice, name, `You are ${name} and plan calm trips.`);
  for (const whom of [handle('bob'), 'dora@example.com']) await shareAgent(alice, agentId, whom);
  await picture(alice.page, '2-agent-shared');
  return { alice, dora, bob, name, agentId, item: await accept(bob, name) };
}
const start = async (bob: Person, name: string, text: string) => startWith(bob, await incoming(bob, name), text);
const tasks = (agentId: string) => sql('a', `select state from a2a_tasks where agent_id = '${agentId}' order by created_at`);

test('a person uses an agent of another instance like a shared agent here', async ({ browser }) => {
  const { alice, dora, bob, name, agentId } = await travelAgent(browser);
  await alice.call('PATCH', `/agents/${agentId}/federation`, { returns_documents: true });
  const both = [bob, dora];

  // The answer while it is written.
  const question = `Where shall we walk with ${name}?`;
  await script(question, [{ text: INTRODUCTION, pace: 60 }, { hold: `walk ${name}` }, { text: 'On the second day take Stromovka.' }]);
  await start(bob, name, question);
  await dora.chatWith(agentId, question);
  for (const { page } of both) {
    await expect(page.getByText(/On the first day take Kampa/).last()).toBeVisible({ timeout: 60_000 });
    await expect(page.getByText(/Stromovka/)).toHaveCount(0);
    await expect(stop(page)).toBeVisible();
  }
  await picture(bob.page, '2-live-text-bob');
  await picture(dora.page, '2-live-text-dora');
  await release(`walk ${name}`);
  for (const { page } of both) {
    await expect(page.getByText(/take Stromovka/).last()).toBeVisible();
    await expect(stop(page)).toHaveCount(0);
  }
  await expect(foreign(bob.page)).toHaveCount(1);

  // A question of the agent.
  const choose = `Help me choose, ${name}`;
  const options = [{ id: 'calm', label: 'Up to 4 km' }, { id: 'more', label: '6 km and more' }];
  await script(choose, [{ call: 'request_user_input', args: { questions: [{ id: 'pace', question: 'How much do you want to walk on one day?', options }] } }],
    [{ text: 'Short walks it is.' }]);
  for (const person of both) {
    await person.send(choose);
    await person.page.getByText('Up to 4 km', { exact: true }).last().click({ timeout: 60_000 });
    await picture(person.page, `2-question-${person.name}`);
    await person.page.getByRole('button', { name: 'Send response' }).click();
    await expect(person.page.getByText('Short walks it is.').last()).toBeVisible({ timeout: 60_000 });
    // Only the turn has tools. The title of the chat is asked for right after it, with the same words.
    const heard = (await asked(choose, 'a')).filter(one => one.tools);
    expect(JSON.stringify(heard.at(-1)?.messages.slice(-1))).toContain('calm');
  }

  // A file to the agent, and a document from it.
  const plan = `Read my notes and plan it, ${name}`;
  await script(plan, [{ call: 'write_deliverable', args: { title: `Plan of ${name}`, format: 'markdown', content: '# Three days\n\nKampa, Letna and Stromovka.' } }], [{ text: 'I wrote it down for you.' }]);
  for (const person of both) {
    const note = `We are two people and a dog named ${person.name}-rex.`;
    await person.page.locator('input[type=file]').last().setInputFiles({ name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from(note) });
    await expect(person.page.getByText('notes.txt').last()).toBeVisible();
    await person.send(plan);
    await expect(person.page.getByText('I wrote it down for you.').last()).toBeVisible({ timeout: 60_000 });
    // An agent of the own instance opens the file with a tool. One that works for somebody elsewhere has none, so it gets the text.
    const heard = JSON.stringify((await asked(plan, 'a')).filter(one => one.tools).at(-1)?.messages);
    expect(heard).toContain(person === bob ? note : 'notes.txt (file, artifact_id=');
    // On one instance the chat shows the document itself. From elsewhere it is a link that opens it.
    await expect(person.page.getByText(person === bob ? `Plan of ${name}` : 'Kampa, Letna and Stromovka.').last()).toBeVisible();
    await picture(person.page, `2-document-${person.name}`);
  }
  await bob.page.getByRole('link', { name: new RegExp(`Plan of ${name}`) }).last().click();
  await expect(bob.page.getByTestId('shared-document-reader').getByText('Kampa, Letna and Stromovka.')).toBeVisible();
  await bob.page.goBack();

  // Stop ends the work on both sides.
  const think = `Think about the evenings, ${name}`;
  await script(think, [{ hold: `never ${name}` }, { text: 'This must never be shown.' }]);
  for (const person of both) {
    await person.send(think);
    await expect(stop(person.page)).toBeVisible();
    if (person === bob) await expect.poll(() => tasks(agentId).at(-1), { timeout: 60_000 }).toBe('working');
    await stop(person.page).click();
    await expect(stop(person.page)).toHaveCount(0);
  }
  await expect.poll(() => tasks(agentId), { timeout: 60_000 }).toEqual(['completed', 'completed', 'completed', 'canceled']);

  expect(await asked(name, 'k'), 'no model of bob takes part').toEqual([]);
  expect(await refused(), 'browsers asked only their own instance').toEqual([]);
  for (const person of both) console.log(person.name, JSON.stringify(person.problems));

  // The owner ends it.
  await alice.goto(`/agents/${agentId}`);
  await alice.page.getByRole('tab', { name: 'Collaboration' }).click();
  await alice.page.locator('div').filter({ hasText: handle('bob') }).filter({ has: alice.page.getByRole('button', { name: 'Revoke' }) }).last().getByRole('button', { name: 'Revoke' }).click();
  await alice.page.getByRole('dialog', { name: 'Revoke agent access?' }).getByRole('button', { name: 'Revoke', exact: true }).click();
  await expect(alice.page.getByText(handle('bob'))).toHaveCount(0);
  await script(`And in the rain, ${name}?`, [{ text: 'This must never be shown.' }]);
  await expect(async () => {
    await bob.send(`And in the rain, ${name}?`);
    await expect(bob.page.getByText(/no longer|not available|ended/i).last()).toBeVisible({ timeout: 15_000 });
  }).toPass({ timeout: 60_000 });
  await picture(bob.page, '2-after-revoke');
  await Promise.all([alice, dora, bob].map(person => person.close()));
});

test('an own agent hands work to an agent of another instance', async ({ browser }) => {
  const { alice, dora, bob, name, agentId, item } = await travelAgent(browser);
  const question = `Which tram goes to the park, ${name}?`;
  await script(question, [{ text: 'Tram 22, every ten minutes.' }]);
  // It finds the agent among what was shared with bob.
  await script(`Ask ${name}`, [tool('incoming_shares', { action: 'list', query: name })],
    [{ call: 'agent_conversation_create', args: { agent_id: 'fed_{{result:0:item_id}}', title: `Trams ${name}`, initial_message: question } }], [{ text: 'I asked for you.' }]);
  await bob.chatWith('bob-helper', `Ask ${name}`);
  await expect(bob.page.getByText('I asked for you.').last()).toBeVisible({ timeout: 90_000 });
  await expect.poll(() => tasks(agentId), { timeout: 60_000 }).toEqual(['completed']);
  await expect.poll(async () => (await asked(question, 'k')).some(one => one.tools && JSON.stringify(one.messages).includes('Tram 22, every ten minutes.')), { timeout: 90_000, message: 'the own agent reads the answer' }).toBe(true);
  expect(JSON.stringify(await asked(`Ask ${name}`, 'k'))).toContain(item);
  await picture(bob.page, '2-agent-to-agent');
  await Promise.all([alice, dora, bob].map(person => person.close()));
});

test('an agent remembers a person elsewhere apart from its owner, and the work is the owner\'s', async ({ browser }) => {
  const { alice, dora, bob, name, agentId } = await travelAgent(browser);
  const facts = { alice: `Please remember that the spare key of ${name} is under the blue pot.`, bob: `Please remember that my dog ${name} is afraid of trams.` };
  for (const text of Object.values(facts)) await script(text, [{ text: 'I will.' }]);
  await alice.chatWith(agentId, facts.alice);
  await expect(alice.page.getByText('I will.').last()).toBeVisible({ timeout: 60_000 });
  await start(bob, name, facts.bob);
  await expect(foreign(bob.page)).toContainText('I will.', { timeout: 60_000 });
  const about = () => memories('a').filter(memory => memory.data.includes(name)).map(({ user_id, owner_id, agent_id, role, data }) => ({ user_id, owner_id, agent_id, role, data }));
  await expect.poll(() => about().filter(memory => memory.data.includes('remember')).length, { timeout: 90_000 }).toBeGreaterThanOrEqual(2);
  console.log(JSON.stringify(about(), null, 1));
  const [{ principal_id: principal }] = sql('a', `select principal_id from federated_principals where username = 'bob'`).map(principal_id => ({ principal_id }));
  expect(about().filter(memory => memory.data.includes('afraid of trams')).map(memory => [memory.user_id, memory.owner_id])).toEqual([[`${principal}@federated.invalid`, 'alice@example.com']]);
  expect(about().filter(memory => memory.data.includes('blue pot')).map(memory => memory.user_id)).toEqual(['alice@example.com']);

  // A new conversation: the agent knows what bob said, and nothing of alice.
  const again = `Shall we take the tram, ${name}?`;
  await script(again, [{ text: 'Better not, because of the dog.' }]);
  await start(bob, name, again).catch(async () => { await bob.goto('/library?lib_tab=shared'); await start(bob, name, again); });
  await expect(foreign(bob.page)).toContainText('Better not', { timeout: 60_000 });
  await alice.chatWith(agentId, again);
  await expect(alice.page.getByText('Better not').last()).toBeVisible({ timeout: 60_000 });
  const [forBob, forAlice] = (await asked(again, 'a')).filter(one => one.tools).map(one => JSON.stringify(one.messages));
  expect([forBob.includes('afraid of trams'), forBob.includes('blue pot'), forBob.includes('alice@example.com')]).toEqual([true, false, false]);
  expect([forAlice.includes('afraid of trams'), forAlice.includes('blue pot')]).toEqual([false, true]);
  // Alice did not allow it to give out documents, so it cannot write any for bob.
  const tools = (one: Asked) => one.tools?.map(({ function: { name: tool } }) => tool) ?? [];
  const [toBob, toAlice] = (await asked(again, 'a')).filter(one => one.tools);
  expect(tools(toBob).filter(tool => ['write_deliverable', 'attach_artifact'].includes(tool))).toEqual([]);
  expect(tools(toAlice)).toContain('write_deliverable');
  expect(memories('k').filter(memory => memory.data.includes(name))).toEqual([]);

  // In Intaris, the session on A is alice's with her agent. Bob keeps his own record at home.
  await expect.poll(() => sessions('a', facts.bob), { timeout: 60_000 }).toEqual([{ user_id: 'alice@example.com', agent_id: agentId }]);
  await expect.poll(() => sessions('k', facts.bob), { timeout: 60_000 }).toEqual([{ user_id: 'bob@example.com', agent_id: 'system:remote' }]);
  await Promise.all([alice, dora, bob].map(person => person.close()));
});

test('a replica that dies in the middle of an answer leaves one task and one answer', async ({ browser }) => {
  const { alice, dora, bob, name, agentId } = await travelAgent(browser);
  const question = `Where do we eat, ${name}?`;
  await script(question, [{ text: INTRODUCTION, pace: 40 }, { hold: `eat ${name}` }, { text: 'In the evening go to Letna.' }]);
  await start(bob, name, question);
  await expect(foreign(bob.page)).toContainText('take Kampa', { timeout: 60_000 });
  const [owner] = sql('a', `select r.owner_controller_id from direct_turn_requests r join a2a_tasks t on t.direct_turn_request_id = r.request_id where t.agent_id = '${agentId}'`);
  expect(owner).toMatch(/^a[12]$/);
  compose('kill', owner);
  try {
    await release(`eat ${name}`);
    await expect(foreign(bob.page)).toContainText('go to Letna', { timeout: 180_000 });
    await expect(stop(bob.page)).toHaveCount(0);
  } finally { compose('up', '-d', '--no-deps', '--wait', owner); }
  await picture(bob.page, '2-after-killed-replica');
  expect(sql('a', `select state, count(*) from a2a_tasks where agent_id = '${agentId}' group by state`)).toEqual(['completed|1']);
  expect(sql('k', `select state, count(*) from a2a_remote_tasks t join conversations c on c.conversation_id = t.local_conversation_id where c.conversation_id = '${bob.page.url().split('/').pop()}' group by state`)).toEqual(['completed|1']);
  await bob.loaded();
  await bob.page.reload();
  await expect(foreign(bob.page)).toHaveCount(1);
  await expect(foreign(bob.page)).toContainText('go to Letna');
  await Promise.all([alice, dora, bob].map(person => person.close()));
});

test('the own instance that dies while it waits asks nothing twice', async ({ browser }) => {
  const { alice, dora, bob, name, agentId } = await travelAgent(browser);
  const question = `What shall we pack, ${name}?`;
  await script(question, [{ text: INTRODUCTION, pace: 40 }, { hold: `pack ${name}` }, { text: 'Pack an umbrella.' }]);
  await start(bob, name, question);
  await expect(foreign(bob.page)).toContainText('take Kampa', { timeout: 60_000 });
  compose('kill', 'k1');
  try { await release(`pack ${name}`); } finally { compose('up', '-d', '--no-deps', '--wait', 'k1'); }
  await bob.loaded();
  await bob.page.reload();
  await expect(foreign(bob.page)).toContainText('Pack an umbrella.', { timeout: 180_000 });
  await expect(foreign(bob.page)).toHaveCount(1);
  expect(tasks(agentId)).toEqual(['completed']);
  expect((await asked(question, 'a')).filter(one => one.tools)).toHaveLength(1);
  await Promise.all([alice, dora, bob].map(person => person.close()));
});
