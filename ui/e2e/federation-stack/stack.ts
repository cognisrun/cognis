import { execFileSync, spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { expect, test, type APIRequestContext, type Browser, type BrowserContext, type Locator, type Page, type Request } from '@playwright/test';

/** The stack of tests/qualification/federation: complete instances, each with its own services. */
const script_ = fileURLToPath(new URL('../../../tests/qualification/federation/stack.sh', import.meta.url));
const settings = Object.fromEntries(
  readFileSync(`${process.env.FED_STATE ?? fileURLToPath(new URL('../../../.local/federation-stack', import.meta.url))}/env`, 'utf8')
    .split('\n').filter(Boolean).map(line => [line.slice(0, line.indexOf('=')), line.slice(line.indexOf('=') + 1)]),
) as Record<string, string>;
export const password = settings.FED_PASSWORD;
export const directory = settings.FED_STATE;
/** The token that the agent outside Cognis wants. */
export const outsideToken = settings.FED_OUTSIDE_TOKEN;
const helpers = `http://127.0.0.1:${process.env.FED_MODEL_PORT ?? '18090'}`;
const pictures = process.env.FED_PICTURES ?? '';

export type Instance = 'a' | 'k' | 'c' | 'n';
const homes = { alice: 'a', dora: 'a', bob: 'k', erik: 'k', carol: 'c', nina: 'n', olaf: 'n' } as const;
export type Name = keyof typeof homes;
export const origin = (instance: Instance): string => `https://${instance}.example.test`;
export const handle = (name: Name): string => `@${name}@${homes[name]}.example.test`;
const exits = { all: 19000, a: 19001, k: 19002, c: 19003, n: 19004 };

/** Run a docker compose command for the stack and return what it printed. */
export function compose(...args: string[]): string {
  return execFileSync(script_, ['compose', ...args], { encoding: 'utf8', maxBuffer: 256 * 1024 * 1024 });
}
/** Start a command in a container, and read what it prints while it runs. */
export function start(service: string, environment: Record<string, string>, ...command: string[]): { output: () => string; finished: Promise<string> } {
  const given = Object.entries(environment).flatMap(([name, value]) => ['-e', `${name}=${value}`]);
  const child = spawn(script_, ['compose', 'exec', '-T', ...given, service, ...command], { stdio: ['ignore', 'pipe', 'inherit'] });
  let printed = '';
  child.stdout.setEncoding('utf8').on('data', (text: string) => { printed += text; });
  return { output: () => printed, finished: new Promise(resolve => child.on('close', () => resolve(printed))) };
}
/** Ask the database of an instance. Columns are separated by "|". */
export function sql(instance: 'a' | 'k' | 'n', query: string): string[] {
  return compose('exec', '-T', 'postgres', 'psql', '-U', 'postgres', '-d', instance, '-tAc', query).split('\n').filter(Boolean);
}
/** Run Python in a container and return what it printed as JSON. */
export function python<T>(service: string, code: string): T {
  return JSON.parse(compose('exec', '-T', service, 'python', '-c', `import json, sqlite3\n${code}`)) as T;
}
export interface Memory { user_id: string; owner_id: string; agent_id: string; role: string; data: string }
/** Everything that Mnemory of an instance holds, read from its own storage. */
export function memories(instance: 'a' | 'k'): Memory[] {
  return python(`${instance}-mnemory`, `import pickle
rows = sqlite3.connect('file:/data/qdrant/collection/mnemory/storage.sqlite?mode=ro', uri=True).execute('select point from points')
print(json.dumps([pickle.loads(row[0]).payload for row in rows], default=str))`);
}
/** The sessions in which somebody said this, read from the storage of Intaris itself. */
export function sessions(instance: 'a' | 'k', text: string): { user_id: string; agent_id: string }[] {
  return python(`${instance}-intaris`, `import pathlib, zstandard
read = lambda file: zstandard.ZstdDecompressor().stream_reader(file.open('rb')).read() if file.suffix == '.zst' else file.read_bytes()
found = {part for folder in ('events', 'events-spool') for file in pathlib.Path('/data', folder).rglob('*') if file.is_file() and ${JSON.stringify(text)}.encode() in read(file) for part in file.parts}
rows = sqlite3.connect('file:/data/intaris.db?mode=ro', uri=True).execute('select user_id, agent_id, session_id from sessions')
print(json.dumps([dict(user_id=user, agent_id=agent) for user, agent, session in rows if session in found]))`);
}

// --- The scripted model ---

export type Step = { text: string; pace?: number } | { call: string; args: Record<string, unknown> } | { hold: string };
/** Say how the model answers the next message with these words: one list of steps for each question to it. */
export async function script(when: string, ...replies: Step[][]): Promise<void> {
  const answer = await fetch(`${helpers}/script`, { method: 'POST', body: JSON.stringify({ when, replies }) });
  expect(answer.ok).toBe(true);
}
export async function release(gate: string): Promise<void> {
  expect((await fetch(`${helpers}/release/${encodeURIComponent(gate)}`, { method: 'POST' })).ok).toBe(true);
}
export interface Asked { key: string; at: number; model: string; messages: { role: string; content: unknown }[]; tools?: { function: { name: string } }[] }
/** What the model was asked, by one instance or service and with some text. */
export async function asked(contains: string, key = ''): Promise<Asked[]> {
  const query = new URLSearchParams({ contains, ...(key ? { key } : {}) });
  return (await fetch(`${helpers}/requests?${query}`)).json() as Promise<Asked[]>;
}
/** Addresses that a browser wanted besides those of the person's own instance. */
export async function refused(): Promise<{ exit: string; to: string }[]> {
  return (await fetch(`${helpers}/refused`)).json() as Promise<{ exit: string; to: string }[]>;
}

// --- People ---

export class Person {
  readonly home: string;
  /** Answers of the own instance that say no, and errors of the pages. */
  readonly problems: string[] = [];
  /** Parts of the app that the browser is loading. */
  readonly parts = new Set<Request>();

  constructor(readonly name: string, instance: Instance, readonly context: BrowserContext, readonly page: Page) {
    this.home = origin(instance);
  }
  get api(): APIRequestContext { return this.context.request; }

  /** Call the own instance as its pages do. */
  async call<T = Record<string, never>>(method: string, path: string, data?: unknown): Promise<T> {
    const answer = await this.api.fetch(`${this.home}/api/v1${path}`, { method, data, timeout: 60_000 });
    expect(answer.ok(), `${this.name}: ${method} ${path}: ${answer.status()} ${(await answer.text()).slice(0, 400)}`).toBe(true);
    return (answer.status() === 204 ? {} : await answer.json()) as T;
  }
  async status(method: string, path: string, data?: unknown): Promise<number> {
    return (await this.api.fetch(`${this.home}/api/v1${path}`, { method, data })).status();
  }
  /**
   * Wait until no part of the app is on its way. In WebKit, leaving a page before that makes the app
   * repair itself: it goes back, or covers the page. See "startup recovery" in ui/src/app.html.
   */
  async loaded(): Promise<void> {
    await expect.poll(async () => {
      if (this.parts.size) return this.parts.size;
      await this.page.waitForTimeout(500);
      return this.parts.size;
    }).toBe(0);
  }
  async goto(path: string, page = this.page): Promise<void> {
    await this.loaded();
    await page.goto(`${this.home}${path}`).catch((error: Error) => {
      if (!error.message.includes('interrupted by another navigation')) throw error;
      return page.goto(`${this.home}${path}`);
    });
  }

  /** Start a chat with an agent here and send the first message from its page. */
  async chatWith(agent: string, text: string): Promise<string> {
    const chat = await this.call<{ conversation_id: string }>('POST', '/conversations', { agent_id: agent, context: { type: 'web', ref: null, platform_data: {}, memory_labels: {} } });
    await this.goto(`/chat/${chat.conversation_id}`);
    await this.send(text);
    return chat.conversation_id;
  }
  async send(text: string, page = this.page): Promise<void> {
    await page.getByRole('textbox', { name: /message/i }).last().fill(text);
    await page.getByRole('button', { name: /^(?:Send|Queue message|Start conversation)$/ }).last().click();
    await expect(page.getByText(text, { exact: true }).last()).toBeVisible();
  }
  async close(): Promise<void> { await this.context.close(); }
}

/** A signed-in person whose browser can reach nothing but their own instance. */
export async function signIn(browser: Browser, name: Name | 'admin', instance: Instance = homes[name as Name], everywhere = false): Promise<Person> {
  const context = await browser.newContext({
    ...test.info().project.use, ignoreHTTPSErrors: true, serviceWorkers: 'block',
    proxy: { server: `http://127.0.0.1:${exits[everywhere ? 'all' : instance]}` },
  });
  // The prompt for browser notifications would cover a part of every picture.
  await context.addInitScript(() => { if (window === window.top) localStorage.setItem('cognis_web_push_prompt_dismissed', 'true'); });
  const page = await context.newPage();
  const person = new Person(name, instance, context, page);
  const answer = await person.api.post(`${person.home}/api/auth/login`, { data: { email: `${name}@example.com`, password } });
  expect(answer.ok(), await answer.text()).toBe(true);
  context.on('response', response => {
    if (response.status() >= 400 && response.url().includes('/api/')) person.problems.push(`${response.status()} ${response.request().method()} ${new URL(response.url()).pathname}`);
  });
  context.on('request', request => { if (request.url().includes('/_app/')) person.parts.add(request); });
  context.on('requestfinished', request => { person.parts.delete(request); });
  context.on('requestfailed', request => { person.parts.delete(request); });
  // Leaving a page in WebKit can still end on that screen on a slow machine. It goes away by itself, or
  // a person presses its button.
  await page.addLocatorHandler(page.locator('#cognis-startup-recovery'), async screen => {
    person.problems.push('the screen "Reload Cognis"');
    await screen.getByRole('button', { name: 'Reload app' }).click({ timeout: 5_000 }).catch(() => expect(screen).toHaveCount(0));
  });
  context.on('weberror', error => person.problems.push(`error: ${error.error().message}`));
  return person;
}

// --- What people do on more than one page ---

/** A call of a tool that the model finds through search. */
export const tool = (name: string, args: Record<string, unknown>): Step => ({ call: 'call_tool', args: { tool: name, arguments: args } });

/** Open the menu with the rest of the actions of a document. */
export async function moreActions(person: Person): Promise<void> {
  const menu = person.page.locator('summary:is([aria-label="More document actions"], [aria-label="More actions"]):visible').last();
  if (await menu.evaluate(node => !(node.parentElement as HTMLDetailsElement).open)) await menu.click();
}
/** Type a person into the picker of a dialog or form, and choose who is found. */
export async function pick(where: Locator, whom: string): Promise<void> {
  const picker = where.getByTestId('people-picker');
  await picker.getByRole('combobox').fill(whom);
  await picker.getByRole('listbox').getByRole('option').first().click();
  await expect(picker.getByRole('button', { name: 'Choose someone else' })).toBeVisible();
}
/** Share the document that is open, in its share dialog, with somebody whom the person types in. */
export async function shareDocument(owner: Person, whom: string, may: { comment?: boolean; act?: boolean } = { comment: true, act: true }): Promise<void> {
  const dialog = owner.page.getByRole('dialog', { name: 'Share document', exact: true });
  if (!await dialog.isVisible()) await openSharing(owner);
  await dialog.getByRole('tab', { name: 'Share with people' }).click();
  await pick(dialog, whom);
  await dialog.getByLabel('New recipient permission').selectOption(may.comment ? 'commenter' : 'viewer');
  await dialog.locator('form').getByRole('checkbox', { name: 'Allow actions' }).setChecked(may.act ?? false);
  await dialog.getByRole('button', { name: 'Share with person' }).click();
  await expect(removal(owner, whom)).toBeVisible();
}
export async function openSharing(owner: Person): Promise<void> {
  const button = owner.page.getByRole('button', { name: 'Share link', exact: true }).last();
  await expect(owner.page.getByRole('toolbar', { name: 'Document toolbar' }).last()).toBeVisible();
  if (!await button.isVisible()) await moreActions(owner);
  await button.click();
}
export const removal = (owner: Person, whom: string) =>
  owner.page.getByRole('dialog', { name: 'Share document', exact: true }).getByRole('button', { name: new RegExp(`Remove access for @?${whom.replace(/^@/, '').split('@')[0]}@`) });

/** The entry of something that another instance shared, on the Library's page for that. */
export async function incoming(person: Person, title: string) {
  if (!person.page.url().includes('lib_tab=shared')) await person.goto('/library?lib_tab=shared');
  return person.page.getByTestId('incoming-shares').locator('li[data-item]').filter({ hasText: title });
}
/** Wait for something that comes from elsewhere, and load the page again now and then. */
export async function arrives(person: Person, what: Locator, timeout = 90_000): Promise<void> {
  await expect(async () => {
    await person.loaded();
    if (!await what.isVisible()) {
      await person.page.reload();
      await person.loaded();
    }
    await expect(what).toBeVisible({ timeout: 5_000 });
  }).toPass({ timeout });
}
/** Accept what somebody shared, and return the ID that it has here. */
export async function accept(person: Person, title: string): Promise<string> {
  const entry = await incoming(person, title);
  await arrives(person, entry);
  await entry.getByRole('button', { name: 'Accept' }).click();
  await expect(entry.getByRole('button', { name: 'Remove' })).toBeVisible();
  return (await entry.getAttribute('data-item'))!;
}
/** Start a chat with the agent of another instance from its entry in the Library. */
export async function startWith(person: Person, entry: Locator, text: string): Promise<void> {
  await entry.getByRole('button', { name: 'Start a chat' }).click();
  await expect(person.page.getByTestId('quick-chat-remote-agent')).toContainText('a.example.test');
  await person.page.getByRole('textbox', { name: /message/i }).last().fill(text);
  await person.page.getByRole('button', { name: /^(?:Send|Start conversation)$/ }).last().click();
  await person.page.waitForURL(/\/chat\/conv_/);
}
/** Create an agent that works on alice's own executor. Guardrails are not what this stack tests. */
export async function createAgent(owner: Person, name: string, prompt: string): Promise<string> {
  const agentId = name.toLowerCase().replace(/\W+/g, '-');
  await owner.call('POST', '/agents', {
    agent_id: agentId, name, description: `Knows about ${name}.`, system_prompt: prompt, status: 'active',
    execution: { executor_id: 'a-main' }, capabilities: { guardrails_backend: 'none' },
  });
  return agentId;
}
/** Share an agent in its Collaboration tab. */
export async function shareAgent(owner: Person, agentId: string, whom: string): Promise<void> {
  await owner.goto(`/agents/${agentId}`);
  await owner.page.getByRole('tab', { name: 'Collaboration' }).click();
  await owner.page.getByLabel('Email or username').fill(whom);
  await owner.page.getByRole('button', { name: 'Share agent' }).click();
  await expect(owner.page.getByLabel('Email or username')).toHaveValue('');
}

/** The names of everything that a person can use on a page, to compare two of them. */
export async function controls(page: Page): Promise<string[]> {
  const names = await page.locator('button, a[href], summary, select, input:not([type=hidden]), textarea, [role=tab], [role=menuitem], [role=switch]').evaluateAll(nodes => nodes
    .filter(node => (node as HTMLElement).checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }))
    .map(node => `${node.getAttribute('role') ?? node.tagName.toLowerCase()}: ${(node.getAttribute('aria-label') ?? node.getAttribute('title') ?? node.textContent ?? (node as HTMLInputElement).placeholder).trim().replace(/\\s+/g, ' ').slice(0, 60)}`));
  return [...new Set(names)].sort();
}
/** What only one of two people has on their page. */
export async function differences(here: Person, elsewhere: Person): Promise<{ here: string[]; elsewhere: string[] }> {
  const [one, other] = await Promise.all([controls(here.page), controls(elsewhere.page)]);
  return { here: one.filter(name => !other.includes(name)), elsewhere: other.filter(name => !one.includes(name)) };
}
/** Change a setting as the administrator of an instance. */
export async function setting(admin: Person, key: string, value: unknown): Promise<void> {
  await admin.call('PUT', `/settings/${key}`, { value });
}
/** Requests that reached the proxy of an instance, from its log. */
export function arrived(to: string, path: string): number {
  return compose('logs', '--no-log-prefix', 'nginx').split('\\n').filter(line => line.includes(`"to":"${to}"`) && line.includes(`"path":"${path}`)).length;
}

/** Keep a picture of a page when the run wants them. */
export async function picture(page: Page, name: string): Promise<void> {
  if (!pictures) return;
  await page.waitForTimeout(400);
  await page.screenshot({ path: `${pictures}/${name}-${test.info().project.name}.png` });
}
/** A name that no other run or browser uses. */
export const unique = (word: string): string => `${word} ${test.info().project.name === 'webkit' ? 'W' : 'C'}${Date.now().toString(36).slice(-4)}`;
