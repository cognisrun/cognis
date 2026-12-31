import { expect, test, type Page } from '@playwright/test';
import { accept, arrives, asked, createAgent, handle, incoming, picture, refused, script, shareAgent, signIn, startWith, tool, unique, type Person } from './stack';

const transcript = (page: Page) => page.getByTestId('app-contact-transcript');
const HOST = { call: 'bash', args: { command: 'echo works on $(hostname)', description: 'Say where this runs' } };
/** The results of tools that the model of alice's instance got in a conversation with these words. */
async function results(text: string): Promise<string> {
  const newest = (await asked(text, 'a')).filter(one => one.tools).at(-1);
  return JSON.stringify(newest?.messages.filter(message => message.role === 'tool') ?? []);
}

test('an agent talks with a person here and one elsewhere, and works for both where the owner chose', async ({ browser }) => {
  const [alice, dora, bob] = await Promise.all((['alice', 'dora', 'bob'] as const).map(name => signIn(browser, name)));
  const name = unique('Presents');
  const agentId = await createAgent(alice, name, `You are ${name}.`);
  // For the owner it works on her executor.
  const own = `Where do you work for me, ${name}?`;
  await script(own, [HOST], [{ text: 'At home.' }]);
  await alice.chatWith(agentId, own);
  await expect(alice.page.getByText('At home.').last()).toBeVisible({ timeout: 60_000 });
  expect(await results(own)).toContain('works on a-executor');

  // She chooses another one for others, on the page of the agent.
  await alice.goto(`/agents/${agentId}`);
  await alice.page.getByRole('tab', { name: 'Access & delegation' }).click();
  for (const audience of ['people and programs elsewhere', 'contacts']) {
    await alice.page.getByRole('combobox', { name: `Executor for ${audience}` }).selectOption({ label: 'Isolated' });
  }
  await picture(alice.page, '3-executor-rules');
  await alice.page.getByRole('button', { name: 'Save changes' }).click();
  await expect.poll(async () => JSON.stringify((await alice.call<{ execution: unknown }>('GET', `/agents/${agentId}`)).execution)).toContain('a-isolated');

  // It writes to both.
  const chats: Record<string, { person: Person; title: string }> = {};
  for (const [person, whom] of [[dora, 'dora@example.com'], [bob, handle('bob')]] as const) {
    const title = `${name} for ${person.name}`;
    chats[person.name] = { person, title };
    // The first message to the person is what the agent in the new chat makes of its brief.
    await script(`Ask ${person.name} about ${name}`, [{ text: `Hello ${person.name}, I look for a present. What do you like?` }]);
    await script(`Write to ${person.name}, ${name}`,
      [tool('search_channel_targets', { query: whom, limit: 100 })],
      [{ call: 'agent_conversation_create_channel', args: {
        target_ref: `{{result:0:target_ref:${agentId}}}`, agent_id: agentId, title, objective: `Find out what ${person.name} likes.`,
        initial_message: `Ask ${person.name} about ${name}.`,
        allowed_tools: ['bash'], expires_at: new Date(Date.now() + 86_400_000).toISOString(),
      } }],
      [{ text: `I wrote to ${person.name}.` }]);
    await alice.chatWith(agentId, `Write to ${person.name}, ${name}`);
    await expect(alice.page.getByText(`I wrote to ${person.name}.`).last()).toBeVisible({ timeout: 60_000 });
  }
  await picture(alice.page, '3-alice-sent');

  // Dora has it in her chat list at once. Bob is asked first, and sees no message before he accepts.
  await dora.goto('/chat');
  await dora.page.getByRole('link', { name: new RegExp(chats.dora.title) }).first().click();
  const invitation = await incoming(bob, chats.bob.title);
  await arrives(bob, invitation);
  await expect(bob.page.getByText('I look for a present')).toHaveCount(0);
  await picture(bob.page, '3-invitation-bob');
  const item = await accept(bob, chats.bob.title);
  await bob.goto(`/contacts/${item}`);
  for (const { person } of Object.values(chats)) {
    await expect(transcript(person.page).getByText(`Hello ${person.name}, I look for a present.`, { exact: false })).toBeVisible();
    const answer = `I like tea, ${name}, says ${person.name}.`;
    await script(answer, [HOST], [{ text: `Then it is tea for ${person.name}.` }]);
    await person.page.getByTestId('app-contact-message').fill(answer);
    await person.page.getByRole('button', { name: /^Send/ }).last().click();
    await expect(transcript(person.page).getByText(`Then it is tea for ${person.name}.`)).toBeVisible({ timeout: 90_000 });
    expect(await results(answer), `the work for ${person.name}`).toContain('works on a-isolated');
    await picture(person.page, `3-contact-${person.name}`);
  }
  await expect(bob.page.locator('body')).not.toContainText('@example.com');

  // Bob ends it. Dora ends hers in the same way.
  for (const { person } of Object.values(chats)) {
    await person.page.getByRole('button', { name: /^More / }).last().click();
    await person.page.getByRole('menuitem', { name: 'End conversation' }).click();
    await person.page.getByRole('dialog').getByRole('button', { name: 'End conversation' }).click();
    await expect(person.page.getByRole('textbox', { name: 'Message' })).toHaveCount(0);
    await picture(person.page, `3-ended-${person.name}`);
  }

  // The same agent for a person who comes to it from elsewhere, with a profile that allows a shell.
  const admin = await signIn(browser, 'admin', 'a');
  const profile = `shell-${agentId}`;
  await admin.call('POST', '/settings/step-profiles', { profile_id: profile, name: `Shell ${name}`, mode: 'hard', config: { matrix: {}, tool_overrides: { include: ['builtin:bash'], exclude: [] }, allow_tool_search: false } });
  await alice.call('PATCH', `/agents/${agentId}/federation`, { step_profile_id: profile });
  await shareAgent(alice, agentId, handle('bob'));
  await bob.goto('/library?lib_tab=shared');
  const shared = bob.page.getByTestId('incoming-shares').locator('li[data-item]').filter({ hasText: name }).filter({ hasText: /agent/i }).filter({ has: bob.page.getByRole('button', { name: 'Accept' }) });
  await arrives(bob, shared);
  const agentItem = await shared.getAttribute('data-item');
  await shared.getByRole('button', { name: 'Accept' }).click();
  const federated = `Where do you work for people elsewhere, ${name}?`;
  await script(federated, [HOST], [{ text: 'Where alice wants it.' }]);
  await startWith(bob, bob.page.locator(`li[data-item="${agentItem}"]`), federated);
  await expect(bob.page.getByText('Where alice wants it.').last()).toBeVisible({ timeout: 90_000 });
  expect(await results(federated)).toContain('works on a-isolated');

  // A profile that is no longer hard is no boundary, so nothing answers.
  await admin.call('PUT', `/settings/step-profiles/${profile}`, { name: `Shell ${name}`, mode: 'soft', config: { matrix: {}, tool_overrides: { include: ['builtin:bash'], exclude: [] }, allow_tool_search: false } });
  const unbounded = `And without a boundary, ${name}?`;
  await script(unbounded, [HOST], [{ text: 'This must never be shown.' }]);
  await bob.send(unbounded);
  await expect(bob.page.getByText('The agent could not do this.', { exact: true }).last()).toBeVisible({ timeout: 60_000 });
  expect((await asked(unbounded, 'a')).filter(one => one.tools), 'no model was asked').toEqual([]);
  await picture(bob.page, '3-no-boundary');

  expect(await refused(), 'browsers asked only their own instance').toEqual([]);
  for (const person of [dora, bob]) console.log(person.name, JSON.stringify(person.problems));
  await Promise.all([alice, dora, bob, admin].map(person => person.close()));
});
