import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchWithTimeout, installGetAnswerer } from './fetch';
import { ReadFlights } from './read-flights';
import { StartupReads, type StartupReadItem } from './startup-reads';

const OWNER = 'https://cognis.example.org\nalice@example.com';

describe('startup reads', () => {
  let identity: { owner: string | null; epoch: string } | null;
  let network: string[];
  let reads: StartupReads;
  let flights: ReadFlights;

  beforeEach(() => {
    vi.useFakeTimers();
    localStorage.clear();
    identity = { owner: OWNER, epoch: 'epoch-1' };
    network = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      network.push(url);
      return new Response(JSON.stringify({ from: 'network', url }), { headers: { 'content-type': 'application/json' } });
    }));
    reads = new StartupReads(() => identity, () => '');
    flights = new ReadFlights();
    flights.onChange(() => reads.seal());
    installGetAnswerer((url, method, signal) => reads.answer(url, method, signal));
  });

  afterEach(() => {
    installGetAnswerer(null);
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  const get = async (url: string) => (await fetchWithTimeout(url, {}, { timeoutMs: 0 })).json();

  async function firstStart(paths: string[]): Promise<void> {
    const load = vi.fn();
    reads.start(OWNER, 'epoch-1', load);
    for (const path of paths) await get(path);
    await vi.advanceTimersByTimeAsync(8_000);
    expect(load).not.toHaveBeenCalled();
    network = [];
  }

  function batch(items: StartupReadItem[]) {
    return vi.fn(async (paths: string[], onItem: (item: StartupReadItem) => void) => {
      expect(paths).toEqual(items.map((item) => item.path));
      for (const item of items) onItem(item);
    });
  }

  it('answers the reads the last start sent from one batch, and sends the rest itself', async () => {
    await firstStart(['/api/v1/agents', '/api/v1/conversations/conv_a/sessions?limit=5', '/api/v1/conversations/conv_b']);
    const load = batch([
      { path: '/api/v1/agents', status: 200, body: { items: ['batched'] } },
      { path: '/api/v1/conversations/conv_a/sessions?limit=5', status: 200, body: [] },
      { path: '/api/v1/conversations/conv_b', status: 404 },
    ]);

    reads.start(OWNER, 'epoch-1', load);

    expect(await get('/api/v1/agents')).toEqual({ items: ['batched'] });
    expect(await get('/api/v1/agents')).toEqual({ items: ['batched'] });
    expect(await get('/api/v1/conversations/conv_a/sessions?limit=5')).toEqual([]);
    expect(await get('/api/v1/conversations/conv_b')).toEqual({ from: 'network', url: '/api/v1/conversations/conv_b' });
    expect(await get('/api/v1/inbox')).toEqual({ from: 'network', url: '/api/v1/inbox' });
    expect(load).toHaveBeenCalledOnce();
    expect(network).toEqual(['/api/v1/conversations/conv_b', '/api/v1/inbox']);
  });

  it('sends every read itself after a write, a realtime hint or the serving window', async () => {
    for (const end of [() => flights.invalidate({ preserveEventOwned: true }), () => flights.seal(), () => vi.advanceTimersByTimeAsync(10_000)]) {
      reads.stop();
      localStorage.clear();
      await firstStart(['/api/v1/agents']);
      reads.start(OWNER, 'epoch-1', batch([{ path: '/api/v1/agents', status: 200, body: 'batched' }]));
      await end();

      expect(await get('/api/v1/agents')).toEqual({ from: 'network', url: '/api/v1/agents' });
    }
  });

  it('sends a read itself that was still waiting for the batch when a write went out', async () => {
    await firstStart(['/api/v1/conversations/conv_a']);
    let deliver!: () => void;
    reads.start(OWNER, 'epoch-1', (_paths, onItem) => new Promise<void>((done) => {
      deliver = () => { onItem({ path: '/api/v1/conversations/conv_a', status: 200, body: 'before the write' }); done(); };
    }));

    const waiting = get('/api/v1/conversations/conv_a');
    await fetchWithTimeout('/api/v1/conversations/conv_a/messages', { method: 'POST' }, { timeoutMs: 0 });
    deliver();

    expect(await waiting).toEqual({ from: 'network', url: '/api/v1/conversations/conv_a' });
  });

  it('never gives one login or account the answers read for another', async () => {
    await firstStart(['/api/v1/agents']);
    reads.start(OWNER, 'epoch-1', batch([{ path: '/api/v1/agents', status: 200, body: 'batched' }]));

    identity = { owner: OWNER, epoch: 'epoch-2' };
    expect(await get('/api/v1/agents')).toEqual({ from: 'network', url: '/api/v1/agents' });
    identity = { owner: 'https://cognis.example.org\nbob@example.com', epoch: 'epoch-1' };
    expect(await get('/api/v1/agents')).toEqual({ from: 'network', url: '/api/v1/agents' });
  });

  it('answers an item as soon as it arrives and sends what a stalled batch never answered itself', async () => {
    await firstStart(['/api/v1/agents', '/api/v1/inbox']);
    reads.start(OWNER, 'epoch-1', (_paths, onItem, signal) => {
      onItem({ path: '/api/v1/agents', status: 200, body: 'batched' });
      return new Promise((_resolve, reject) => signal.addEventListener('abort', () => reject(signal.reason)));
    });

    expect(await get('/api/v1/agents')).toBe('batched');
    const inbox = get('/api/v1/inbox');
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await inbox).toEqual({ from: 'network', url: '/api/v1/inbox' });
  });

  it('does not batch paths outside the startup read list', async () => {
    await firstStart(['/api/v1/users', '/api/auth/me', '/api/v1/agents']);
    const load = batch([{ path: '/api/v1/agents', status: 200, body: 'batched' }]);

    reads.start(OWNER, 'epoch-1', load);

    expect(await get('/api/v1/agents')).toBe('batched');
    expect(load).toHaveBeenCalledOnce();
  });
});
