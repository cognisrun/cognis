import { expect, test, type Page } from '@playwright/test';
import { accept, asked, compose, createAgent, handle, incoming, outsideToken, picture, refused, release, script, shareAgent, signIn, sql, start, startWith, tool, unique, type Person } from './stack';

const HOST = 'agent.example.test';
const answers = (page: Page) => page.locator(`[data-foreign-instance="${HOST}"]`);
const stop = (page: Page) => page.getByRole('button', { name: /^(?:Stop active|Cancel) turn$/ });
/** What the server of the agent got: messages, requests to stop, and requests without its token. */
interface Seen { event: 'message' | 'cancel' | 'refused'; text?: string; files?: string[]; task?: string }
const lines = <T>(text: string) => text.split('\n').filter(Boolean).map(line => JSON.parse(line) as T);
const seen = (event: Seen['event'], text = '') => lines<Seen>(compose('exec', '-T', 'outside-agent', 'cat', '/tmp/seen.jsonl')).filter(entry => entry.event === event && (entry.text ?? '').includes(text));
const open = (gate: string) => compose('exec', '-T', 'outside-agent', 'touch', `/tmp/${gate}`);
const word = (text: string) => text.replace(/\W/g, '');

/** Add the agent on the page, with a token that the person stores on the way. Returns its ID. */
async function addAgent(alice: Person, name: string, address = HOST): Promise<string> {
  const { agents } = await alice.call<{ agents: { external_agent_id: string }[] }>('GET', '/external-agents');
  for (const old of agents) await alice.call('DELETE', `/external-agents/${old.external_agent_id}`);
  await alice.goto('/agents');
  const section = alice.page.getByTestId('external-agents');
  await section.getByRole('button', { name: 'Add external agent' }).click();
  const dialog = alice.page.getByRole('dialog', { name: 'Add an external agent' });
  await dialog.getByLabel('Address of its Agent Card').fill(address);
  await dialog.getByRole('button', { name: 'Continue' }).click();
  await expect(dialog.getByText('Finds connections and seats.')).toBeVisible();
  await expect(dialog.getByText(`Sent to ${HOST} only.`)).toBeVisible();
  await expect(dialog.getByRole('button', { name: 'Add agent' })).toBeDisabled();
  await dialog.getByRole('button', { name: 'Choose the value of token' }).click();
  const values = alice.page.getByRole('dialog', { name: 'Choose a value for token' });
  await values.getByRole('button', { name: 'New value' }).click();
  await values.getByLabel('Name').fill(`Token of ${name}`);
  await values.getByLabel('Value').fill(outsideToken);
  await values.getByRole('button', { name: 'Save and use' }).click();
  await expect(dialog.getByTestId('stored-value')).toContainText(`Token of ${name}`);
  await dialog.getByLabel('Your name for it').fill(name);
  await picture(alice.page, '7-add-external-agent');
  await dialog.getByRole('button', { name: 'Add agent' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(section.locator('[data-external-agent]')).toContainText(HOST);
  return (await alice.call<{ agents: { external_agent_id: string }[] }>('GET', '/external-agents')).agents[0].external_agent_id;
}
async function startChat(alice: Person, name: string, text: string): Promise<string> {
  await alice.goto('/agents');
  await alice.page.getByRole('button', { name: `Start a chat with ${name}` }).click();
  await expect(alice.page.getByTestId('quick-chat-remote-agent')).toHaveText(`External agent on ${HOST}`);
  await alice.page.getByRole('textbox', { name: /message/i }).last().fill(text);
  await alice.page.getByRole('button', { name: /^(?:Send|Start conversation)$/ }).last().click();
  await alice.page.waitForURL(/\/chat\/conv_/);
  return alice.page.url().split('/').pop()!;
}
/** Delete the chat that is open, in its details. */
async function deleteChat(person: Person): Promise<void> {
  await person.page.getByRole('button', { name: 'Toggle session details' }).click();
  await person.page.getByRole('tablist', { name: 'Session inspector' }).getByRole('tab', { name: 'Session' }).click();
  await person.page.getByLabel('Conversation lifecycle actions').getByRole('button', { name: 'Delete' }).click();
  await person.page.getByRole('alertdialog').or(person.page.getByRole('dialog', { name: 'Delete conversation?' })).last().getByRole('button', { name: 'Delete conversation' }).click();
  await expect(person.page.getByText('Conversation deleted.')).toBeVisible();
}
const remoteStates = (chat: string, instance: 'a' | 'k' = 'a') => sql(instance, `select state from a2a_remote_tasks where local_conversation_id = '${chat}' order by created_at`);

test('a person adds an agent outside Cognis and works with it', async ({ browser }) => {
  const alice = await signIn(browser, 'alice');
  const { page } = alice;
  const name = unique('Timetable');
  const gate = word(`write ${name}`);
  await addAgent(alice, name);

  // The answer while it is written.
  await startChat(alice, name, `Please write down the trains, gate ${gate}`);
  await expect(answers(page)).toContainText('Trains leave every two hours.', { timeout: 60_000 });
  await expect(answers(page)).not.toContainText('08:12');
  await expect(stop(page)).toBeVisible();
  await expect(page.getByTestId('remote-agent-identity').first()).toContainText(HOST);
  await picture(page, '7-live-text');
  open(gate);
  await expect(answers(page)).toContainText('Trains leave every two hours. I would take the 08:12.');
  await expect(answers(page)).toHaveCount(1);

  // A question, and a file in each direction.
  await alice.send(`Get me a ticket, ${name}`);
  await expect(page.getByText('Which class do you want, and a seat by the window?').last()).toBeVisible({ timeout: 60_000 });
  await picture(page, '7-question');
  await page.getByRole('textbox', { name: /answer|response|which class/i }).first().fill(`Second class for ${name}`);
  await page.getByRole('button', { name: 'Send response' }).click();
  await expect(answers(page).last()).toContainText(`Your seat is booked: Second class for ${name}, car 4.`, { timeout: 60_000 });
  await page.locator('input[type=file]').last().setInputFiles({ name: 'dog.txt', mimeType: 'text/plain', buffer: Buffer.from(`${name} takes a dog.`) });
  await expect(page.getByText('dog.txt').last()).toBeVisible();
  await alice.send(`Read my notes, ${name}`);
  await expect(answers(page).last()).toContainText(`I read dog.txt: ${name} takes a dog.`, { timeout: 60_000 });
  await alice.send(`Give me the list, ${name}`);
  const files = page.getByTestId('remote-answer-files');
  await expect(files).toContainText('trains.csv', { timeout: 60_000 });
  await picture(page, '7-files');
  await files.getByRole('link', { name: /trains\.csv/ }).click();
  await expect(page.getByTestId('shared-document-reader')).toContainText('11:40');
  await page.goBack();
  await alice.loaded();

  // Stop ends the work there.
  const before = seen('cancel').length;
  await alice.send(`Search and never stop, ${name}`);
  await expect(answers(page).last()).toContainText('Trains leave every two hours.', { timeout: 60_000 });
  await stop(page).click();
  await expect(stop(page)).toHaveCount(0);
  await expect.poll(() => seen('cancel').length).toBe(before + 1);
  await picture(page, '7-stopped');
  expect(seen('message', name).map(({ text, files: got }) => [text?.replace(`, ${name}`, ''), got])).toEqual([
    ['Get me a ticket', []], [`Second class for ${name}`, []], ['Read my notes', ['dog.txt']], ['Give me the list', []], ['Search and never stop', []],
  ]);

  expect(seen('refused'), 'every request had the token').toEqual([]);
  expect(await asked(name, 'a'), 'no model of alice takes part').toEqual([]);
  expect(await refused(), 'the browser asked only its own instance').toEqual([]);
  console.log(alice.name, JSON.stringify(alice.problems));

  // Without the agent the conversation stays, and nothing more is sent.
  await alice.goto('/agents');
  await page.getByRole('button', { name: `Details of ${name}` }).click();
  await page.getByRole('dialog', { name }).getByRole('button', { name: 'Remove' }).click();
  await page.getByRole('alertdialog').or(page.getByRole('dialog', { name: `Remove ${name}?` })).last().getByRole('button', { name: 'Remove' }).click();
  await expect(page.locator('[data-external-agent]')).toHaveCount(0);
  await alice.close();
});

test('an own agent hands work to an agent outside Cognis', async ({ browser }) => {
  const alice = await signIn(browser, 'alice');
  const name = unique('Railway');
  // This card says JSON-RPC, the usual binding of the SDK.
  const id = await addAgent(alice, name, `https://${HOST}/jsonrpc/agent-card.json`);
  const question = `When does the first train leave for ${name}?`;
  await script(`Ask ${name}`, [tool('external_agents', { action: 'list' })],
    [{ call: 'agent_conversation_create', args: { agent_id: '{{result:0:agent_id}}', title: `Trains ${name}`, initial_message: question } }], [{ text: 'I asked for you.' }]);
  await alice.chatWith('alice-helper', `Ask ${name}`);
  await expect(alice.page.getByText('I asked for you.').last()).toBeVisible({ timeout: 90_000 });
  await expect.poll(async () => (await asked(question, 'a')).some(one => one.tools && JSON.stringify(one.messages).includes('The first train to the coast leaves at 08:12.')), { timeout: 90_000, message: 'the own agent reads the answer' }).toBe(true);
  expect(seen('message', question)).toHaveLength(1);
  expect(sql('a', `select state, count(*) from a2a_remote_tasks where external_agent_id = '${id}' group by state`)).toEqual(['completed|1']);
  await picture(alice.page, '7-own-agent');
  await alice.close();
});

test('a replica that dies while an agent outside Cognis works sends the message only once', async ({ browser }) => {
  const alice = await signIn(browser, 'alice');
  const name = unique('Ferry');
  const [gate, text] = [word(`ferry ${name}`), `Please write down the ferries of ${name}`];
  await addAgent(alice, name);
  const chat = await startChat(alice, name, `${text}, gate ${gate}`);
  await expect(answers(alice.page)).toContainText('Trains leave every two hours.', { timeout: 60_000 });
  const [owner] = sql('a', `select owner_controller_id from direct_turn_requests where conversation_id = '${chat}'`);
  expect(owner).toMatch(/^a[12]$/);
  compose('kill', owner);
  try {
    open(gate);
    await expect(answers(alice.page)).toContainText('I would take the 08:12.', { timeout: 180_000 });
    await expect(stop(alice.page)).toHaveCount(0);
  } finally { compose('up', '-d', '--no-deps', '--wait', owner); }
  await alice.loaded();
  await alice.page.reload();
  await expect(answers(alice.page)).toHaveCount(1);
  expect(seen('message', text)).toHaveLength(1);
  expect(remoteStates(chat)).toEqual(['completed']);
  await alice.close();
});

interface Event { task?: Task; statusUpdate?: { taskId: string; status: Status }; artifactUpdate?: { artifact: { parts: { text?: string }[] } }; error?: string; status?: number | Status; id?: string }
interface Status { state: string; message?: { parts: { text?: string }[] } }
interface Task { id: string; status: Status; artifacts?: { parts: { text?: string }[] }[] }
interface Push { token: string; body: { statusUpdate: { taskId: string; status: Status } } }

test('a program uses one agent with an access key until the key is revoked', async ({ browser }) => {
  const alice = await signIn(browser, 'alice');
  const { page } = alice;
  const [name, other] = [unique('Planner'), unique('Diary')];
  const [agentId, otherId] = [await createAgent(alice, name, `You are ${name}.`), await createAgent(alice, other, `You are ${other}.`)];

  // The key is shown once.
  await alice.goto(`/agents/${agentId}`);
  await page.getByRole('tab', { name: 'Collaboration' }).click();
  const section = page.getByTestId('access-keys');
  await section.getByRole('button', { name: 'New key' }).click();
  const form = page.getByRole('dialog', { name: 'New access key' });
  await form.getByLabel('Program that gets the key').fill('Trip planner');
  await form.getByLabel(/Address of the program/).fill('https://program.example.test');
  await form.getByRole('button', { name: 'Issue key' }).click();
  const shown = page.getByRole('dialog', { name: 'Key for Trip planner' });
  const key = (await shown.getByTestId('access-key-secret').textContent())!;
  const card = (await shown.getByTestId('access-key-card').textContent())!;
  expect([key.slice(0, 4), card]).toEqual(['cak_', `https://a.example.test/a2a/v1/agents/${agentId}/agent-card.json`]);
  await picture(page, '7-key-shown-once');
  await shown.getByRole('button', { name: 'Done' }).click();
  await alice.page.reload();
  await page.getByRole('tab', { name: 'Collaboration' }).click();
  const row = section.locator('[data-access-key]');
  await expect(row).toContainText('Trip planner');
  await expect(row.getByRole('button', { name: /Show/ })).toHaveCount(0);
  expect(await page.content()).not.toContain(key.slice(-43));

  const using = (...words: string[]) => start('outside-program', { A2A_CARD: card, A2A_KEY: key }, 'python', 'program.py', ...words);
  const program = async (...words: string[]) => lines<Event>(await using(...words).finished);
  const said = (event: Event) => JSON.stringify(event.task ?? event.statusUpdate ?? event.artifactUpdate ?? event);
  /** The text that a running program got so far. A stream may cut it anywhere, also inside a sentence. */
  const written = (run: { output: () => string }) => lines<Event>(run.output().replace(/[^\n]*$/, ''))
    .flatMap(event => event.artifactUpdate?.artifact.parts ?? event.task?.artifacts?.flatMap(artifact => artifact.parts) ?? []).map(part => part.text ?? '').join('');

  // A message with a file, and the answer.
  expect((await program('card'))[0]).toMatchObject({ name, capabilities: { streaming: true, pushNotifications: true } });
  const question = `What do we pack, ${name}?`;
  await script(question, [{ text: 'Pack an umbrella.' }]);
  const [answer] = await program('send', question, `The dog of ${name} comes too.`);
  expect(answer.task?.status.state).toBe('TASK_STATE_COMPLETED');
  expect(said(answer)).toContain('Pack an umbrella.');
  expect(JSON.stringify((await asked(question, 'a')).filter(one => one.tools).at(-1)?.messages)).toContain(`The dog of ${name} comes too.`);

  // Another agent of alice does not know this key.
  const wrong = start('outside-program', { A2A_CARD: card.replace(agentId, otherId), A2A_KEY: key }, 'python', 'program.py', 'send', question);
  expect(lines<Event>(await wrong.finished)).toMatchObject([{ status: 401 }]);

  // The answer while it is written.
  const story = `Write the plan of ${name}`;
  const opening = 'We leave in the morning, when the air is still cool, and follow the river up to the old mill, where there is shade and water for the dog. After lunch we take the path through the forest, which is longer than the road but has no cars, and reach the village before the shop closes. ';
  await script(story, [{ text: opening, pace: 40 }, { hold: `story ${name}` }, { text: 'We sleep at the inn.' }]);
  const reading = using('stream', story);
  await expect.poll(() => written(reading), { timeout: 60_000 }).toContain('before the shop closes');
  expect(written(reading)).not.toContain('at the inn');
  await release(`story ${name}`);
  const events = lines<Event>(await reading.finished);
  expect(said(events.at(-1)!)).toContain('TASK_STATE_COMPLETED');
  expect(written(reading)).toContain('We sleep at the inn.');

  // It does not wait, and hears that the work is done.
  const later = `Think about the weather, ${name}`;
  await script(later, [{ hold: `weather ${name}` }, { text: 'It will rain.' }]);
  const [sent] = await program('push', later);
  const task = sent.task!.id;
  expect(sent.task!.status.state).not.toBe('TASK_STATE_COMPLETED');
  await release(`weather ${name}`);
  const pushes = () => lines<Push>(compose('exec', '-T', 'outside-program', 'cat', '/tmp/pushes.jsonl')).filter(push => push.body.statusUpdate.taskId === task);
  await expect.poll(() => pushes().at(-1)?.body.statusUpdate.status.state, { timeout: 60_000 }).toBe('TASK_STATE_COMPLETED');
  expect(new Set(pushes().map(push => push.token))).toEqual(new Set(['synthetic-push-token']));
  expect(JSON.stringify(pushes()), 'a push says nothing of the content').not.toMatch(/rain|weather/);
  expect(said((await program('task', task))[0])).toContain('It will rain.');

  // The key is revoked while the program reads an answer.
  const last = `Tell me everything, ${name}`;
  await script(last, [{ text: opening, pace: 40 }, { hold: `last ${name}` }, { text: 'This must never arrive.' }]);
  const cut = using('stream', last);
  await expect.poll(() => written(cut), { timeout: 60_000 }).toContain('before the shop closes');
  await row.getByRole('button', { name: 'Revoke the key of Trip planner' }).click();
  await page.getByRole('alertdialog').or(page.getByRole('dialog', { name: /Revoke the key/ })).last().getByRole('button', { name: 'Revoke' }).click();
  await expect(section.getByText('No program has a key for this agent.')).toBeVisible();
  const revoked = Date.now();
  expect(await program('send', question)).toMatchObject([{ status: 401 }]);
  await cut.finished;
  console.log(`the stream ended ${Date.now() - revoked} ms after the page said that the key is gone`, cut.output().split('\n').filter(Boolean).at(-1));
  await expect.poll(() => sql('a', `select state, error_code from a2a_tasks where agent_id = '${agentId}' order by created_at desc limit 1`), { timeout: 30_000 }).toEqual(['rejected|access_ended']);
  await release(`last ${name}`);
  await page.waitForTimeout(2_000);
  expect(written(cut)).not.toContain('This must never arrive.');
  await picture(page, '7-key-revoked');

  // What the program did is alice's to read, and marked.
  await alice.goto('/chat');
  await page.getByRole('button', { name: 'Expand conversation filters' }).click();
  await page.locator('#conversation-channel-filter').click();
  await page.getByRole('option', { name: 'Remote person' }).click();
  await expect(page.getByText('External program').first()).toBeVisible();
  await picture(page, '7-program-in-chats');
  await page.locator('#conversation-channel-filter').click();
  await page.getByText('Trip planner', { exact: true }).first().click();
  await expect(page.getByText('This conversation is from External program.')).toBeVisible();
  await expect(page.getByText(last).last()).toBeVisible();
  await alice.close();
});

test('a chat that is deleted while its answer is on the way takes the work along', async ({ browser }) => {
  const [alice, bob] = await Promise.all([signIn(browser, 'alice'), signIn(browser, 'bob')]);
  const name = unique('Coast');

  // An agent outside Cognis.
  await addAgent(alice, name);
  const before = seen('cancel').length;
  const chat = await startChat(alice, name, `Search and never stop, ${name}`);
  await expect(answers(alice.page)).toContainText('Trains leave every two hours.', { timeout: 60_000 });
  await deleteChat(alice);
  await expect.poll(() => seen('cancel').length, { timeout: 30_000 }).toBe(before + 1);
  await expect.poll(() => remoteStates(chat)).toEqual(['canceled']);

  // An agent of another instance.
  const agentId = await createAgent(alice, name, `You are ${name}.`);
  await shareAgent(alice, agentId, handle('bob'));
  await accept(bob, name);
  const question = `What is at the coast, ${name}?`;
  await script(question, [{ hold: `coast ${name}` }, { text: 'This must never be shown.' }]);
  await startWith(bob, await incoming(bob, name), question);
  await expect.poll(() => sql('a', `select state from a2a_tasks where agent_id = '${agentId}'`), { timeout: 60_000 }).toEqual(['working']);
  const remote = bob.page.url().split('/').pop()!;
  await deleteChat(bob);
  await expect.poll(() => sql('a', `select state from a2a_tasks where agent_id = '${agentId}'`), { timeout: 30_000 }).toEqual(['canceled']);
  await expect.poll(() => remoteStates(remote, 'k')).toEqual(['canceled']);
  await release(`coast ${name}`);

  // Nothing comes back, and nobody tries again.
  await bob.page.waitForTimeout(15_000);
  for (const [person, gone, instance] of [[alice, chat, 'a'], [bob, remote, 'k']] as const) {
    expect(await person.status('GET', `/chat/v2/conversations/${gone}/snapshot`)).toBeGreaterThanOrEqual(404);
    expect(remoteStates(gone, instance)).toEqual(['canceled']);
    console.log(person.name, JSON.stringify(person.problems));
  }
  await Promise.all([alice, bob].map(person => person.close()));
});

test('a person sees for which site a password is before typing it', async ({ browser }) => {
  const alice = await signIn(browser, 'alice');
  const { page } = alice;
  const name = unique('Shop');
  const [said, secret] = [`Order seeds at ${name}`, `synthetic-${word(name)}`];
  // The first letter is Cyrillic. The end is for the second browser, because nobody is asked twice for one site.
  const domain = `\u0430pple-${word(name).toLowerCase()}.example`;
  await script(said, [{ call: 'request_credential', args: {
    credential_id: word(name).toLowerCase(), kind: 'username_password', label: name, description: 'I order with your login at apple.example.',
    metadata: { domain }, required_fields: ['username', 'password'],
  } }], [{ text: 'Thank you. I never saw the password.' }]);
  await alice.chatWith('alice-helper', said);
  const site = page.getByTestId('credential-site-notice');
  await expect(site).toContainText('What you enter is for this site', { timeout: 60_000 });
  await expect(site).toContainText(new URL(`https://${domain}`).hostname);
  await expect(site).toContainText('xn--');
  await picture(page, '7-credential-site');
  await page.getByLabel('username').fill('alice');
  await page.getByLabel('password').fill(secret);
  await page.getByRole('button', { name: 'Save and resume' }).click();
  await expect(page.getByText('Thank you. I never saw the password.').last()).toBeVisible({ timeout: 60_000 });
  await expect(site).toHaveCount(0);
  expect(await asked(secret), 'no model got it').toEqual([]);
  console.log(alice.name, JSON.stringify(alice.problems));
  await alice.close();
});
