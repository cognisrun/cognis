import { beforeEach, describe, expect, it } from 'vitest';
import { ApiError } from '$lib/api/client';
import { migrateLegacyConversationPins } from './legacy-conversation-pins';

const email = 'Alice@Example.com';
const oldKey = 'cognis.conversation-workspace.v1:alice%40example.com';
const currentKey = 'cognis.conversation-workspace.v2:alice%40example.com';

const oldEntries = [
  { window: { key: 'conversation:conv_a', kind: 'conversation', entityId: 'conv_a' }, projectId: null, layouts: {} },
  { window: { key: 'agent:agent_x', kind: 'agent', entityId: 'agent_x', resolvedConversationId: 'conv_b' }, projectId: null, layouts: {} },
  { window: { key: 'conversation:conv_gone', kind: 'conversation', entityId: 'conv_gone' }, projectId: null, layouts: {} },
];

function oldStore(): string {
  return JSON.stringify({
    version: 1,
    entries: oldEntries,
    agents: [{ agentId: 'agent_x', homeConversationId: 'conv_home' }, { agentId: 'agent_y' }],
    tucked: true,
    position: 0.5,
  });
}

/**
 * The server side: a chat someone else owns or that was deleted reads as not found, and the dock pin API
 * holds a list with a size limit (a full dock refuses a readable chat with 422).
 */
function server(readable: string[], options: { failOnce?: string; limit?: number } = {}) {
  const pins: string[] = [];
  let failed = false;
  return {
    pins,
    read: async (id: string) => {
      if (!readable.includes(id)) throw new ApiError('Conversation not found', { status: 404 });
    },
    pin: async (item: string) => {
      if (item === options.failOnce && !failed) {
        failed = true;
        throw new ApiError('Service unavailable', { status: 503 });
      }
      if (pins.includes(item)) return;
      if (pins.length >= (options.limit ?? 48)) throw new ApiError('The dock is full', { status: 422 });
      pins.push(item);
    },
  };
}

const run = (api: ReturnType<typeof server>, pins: readonly string[] = [...api.pins]) =>
  migrateLegacyConversationPins({ email, storage: localStorage, pins, read: api.read, pin: api.pin });

describe('moving the old per-device conversation pins into the dock', () => {
  beforeEach(() => localStorage.clear());

  it('pins every old chat the person can still read, in order, and clears the old key', async () => {
    localStorage.setItem(oldKey, oldStore());
    const api = server(['conv_a', 'conv_b', 'conv_home']);
    expect(await run(api)).toBe('migrated');
    expect(api.pins).toEqual(['conversation:conv_a', 'conversation:conv_b', 'conversation:conv_home']);
    expect(localStorage.getItem(oldKey)).toBeNull();
  });

  it('keeps the old windows under the current key', async () => {
    localStorage.setItem(oldKey, oldStore());
    await run(server(['conv_a', 'conv_b', 'conv_home']));
    expect(JSON.parse(localStorage.getItem(currentKey)!).entries).toEqual(oldEntries);
  });

  it('never replaces windows the current key already has', async () => {
    localStorage.setItem(oldKey, oldStore());
    localStorage.setItem(currentKey, JSON.stringify({ version: 2, entries: [] }));
    await run(server(['conv_a', 'conv_b', 'conv_home']));
    expect(JSON.parse(localStorage.getItem(currentKey)!).entries).toEqual([]);
  });

  it('runs once: a second load finds nothing to move', async () => {
    localStorage.setItem(oldKey, oldStore());
    const api = server(['conv_a', 'conv_b', 'conv_home']);
    await run(api);
    expect(await run(api)).toBe('none');
    expect(api.pins).toHaveLength(3);
  });

  it('keeps the old key after a failure and finishes without duplicates on the next load', async () => {
    localStorage.setItem(oldKey, oldStore());
    const api = server(['conv_a', 'conv_b', 'conv_home'], { failOnce: 'conversation:conv_b' });
    expect(await run(api)).toBe('retry');
    expect(localStorage.getItem(oldKey)).not.toBeNull();
    expect(api.pins).toEqual(['conversation:conv_a']);
    expect(await run(api)).toBe('migrated');
    expect(api.pins).toEqual(['conversation:conv_a', 'conversation:conv_b', 'conversation:conv_home']);
    expect(localStorage.getItem(oldKey)).toBeNull();
  });

  it('does not pin again a chat the person removed from the dock between two attempts', async () => {
    localStorage.setItem(oldKey, oldStore());
    const api = server(['conv_a', 'conv_b', 'conv_home'], { failOnce: 'conversation:conv_b' });
    await run(api);
    api.pins.splice(api.pins.indexOf('conversation:conv_a'), 1);
    expect(await run(api)).toBe('migrated');
    expect(api.pins).toEqual(['conversation:conv_b', 'conversation:conv_home']);
  });

  it('keeps a readable chat for later when the dock is full', async () => {
    localStorage.setItem(oldKey, oldStore());
    const api = server(['conv_a', 'conv_b', 'conv_home'], { limit: 1 });
    expect(await run(api)).toBe('retry');
    expect(api.pins).toEqual(['conversation:conv_a']);
    // A freed slot lets the next load continue.
    const roomier = server(['conv_a', 'conv_b', 'conv_home']);
    expect(await run(roomier)).toBe('migrated');
    expect(roomier.pins).toEqual(['conversation:conv_b', 'conversation:conv_home']);
  });

  it('leaves chats the dock already keeps where they are', async () => {
    localStorage.setItem(oldKey, oldStore());
    const calls: string[] = [];
    const api = server(['conv_a', 'conv_b', 'conv_home']);
    await migrateLegacyConversationPins({
      email, storage: localStorage, pins: ['conversation:conv_b'], read: api.read,
      pin: (item) => { calls.push(item); return api.pin(item); },
    });
    // conv_gone is not readable any more, so it is never pinned.
    expect(calls).toEqual(['conversation:conv_a', 'conversation:conv_home']);
  });

  it('only reads the signed-in account\'s old pins', async () => {
    localStorage.setItem('cognis.conversation-workspace.v1:bob%40example.com', oldStore());
    const api = server(['conv_a']);
    expect(await run(api)).toBe('none');
    expect(api.pins).toEqual([]);
  });
});
