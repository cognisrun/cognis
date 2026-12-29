import { describe, expect, it, vi } from 'vitest';
import { MetadataReadInvalidatedError, ReadFlights } from './read-flights';

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

describe('metadata read flights', () => {
  it('coalesces only equivalent scopes, without retaining settled values or shared mutable objects', async () => {
    const flights = new ReadFlights();
    const pending = deferred<{ items: number[] }>();
    const load = vi.fn(() => pending.promise);
    const first = flights.run('owner-a:epoch-1:sidebar:active', load);
    const second = flights.run('owner-a:epoch-1:sidebar:active', load);
    const other = flights.run('owner-b:epoch-1:sidebar:active', load);
    const filtered = flights.run('owner-a:epoch-1:sidebar:archived', load);
    await Promise.resolve();
    expect(load).toHaveBeenCalledTimes(3);
    pending.resolve({ items: [1] });
    const [a, b] = await Promise.all([first, second, other, filtered]);
    a.items.push(2);
    expect(b.items).toEqual([1]);
    await flights.run('owner-a:epoch-1:sidebar:active', load);
    expect(load).toHaveBeenCalledTimes(4);
  });

  it('preserves independent cancellation and aborts the transport only after the last consumer leaves', async () => {
    const flights = new ReadFlights();
    const pending = deferred<string>();
    let transport!: AbortSignal;
    const load = vi.fn((signal: AbortSignal) => { transport = signal; return pending.promise; });
    const a = new AbortController();
    const b = new AbortController();
    const first = flights.run('same', load, a.signal);
    const second = flights.run('same', load, b.signal);
    await Promise.resolve();
    a.abort();
    await expect(first).rejects.toHaveProperty('name', 'AbortError');
    expect(transport.aborted).toBe(false);
    pending.resolve('fresh');
    await expect(second).resolves.toBe('fresh');
  });

  it('fences late invalidated results for every waiting consumer and lets them share one new read', async () => {
    const flights = new ReadFlights();
    const old = deferred<string>();
    const fresh = deferred<string>();
    const first = flights.run('same', () => old.promise);
    flights.invalidate();
    const second = flights.run('same', () => { throw new Error('duplicate'); });
    old.resolve('stale');
    await expect(first).rejects.toBeInstanceOf(MetadataReadInvalidatedError);
    await expect(second).rejects.toBeInstanceOf(MetadataReadInvalidatedError);
    const third = flights.run('same', () => fresh.promise);
    const fourth = flights.run('same', () => { throw new Error('duplicate'); });
    fresh.resolve('fresh');
    await expect(third).resolves.toBe('fresh');
    await expect(fourth).resolves.toBe('fresh');
  });

  it('turns a burst of invalidations during one request into one trailing read, never a restart', async () => {
    const flights = new ReadFlights();
    const old = deferred<string>();
    let transport!: AbortSignal;
    const load = vi.fn((signal: AbortSignal) => { transport = signal; return old.promise; });
    const consumers = [flights.run('same', load), flights.run('same', load)];
    await Promise.resolve();
    for (let i = 0; i < 50; i++) {
      flights.invalidate({ preserveRefreshOwned: true });
      consumers.push(flights.run('same', load));
    }
    expect(transport.aborted).toBe(false);
    expect(load).toHaveBeenCalledTimes(1);
    old.resolve('before the burst');
    const outcomes = await Promise.allSettled(consumers);
    expect(outcomes.every((outcome) => (
      outcome.status === 'rejected' && outcome.reason instanceof MetadataReadInvalidatedError
    ))).toBe(true);
    const fresh = vi.fn(async () => 'after the burst');
    await expect(Promise.all(consumers.map(() => flights.run('same', fresh))))
      .resolves.toEqual(consumers.map(() => 'after the burst'));
    expect(fresh).toHaveBeenCalledTimes(1);
  });

  it('lets a sealed read finish while later reads read again after it', async () => {
    const flights = new ReadFlights();
    const old = deferred<string>();
    const first = flights.run('same', () => old.promise);
    flights.seal();
    const second = flights.run('same', () => { throw new Error('parallel duplicate'); });
    old.resolve('before hint');
    await expect(first).resolves.toBe('before hint');
    await expect(second).rejects.toBeInstanceOf(MetadataReadInvalidatedError);
    await expect(flights.run('same', async () => 'after hint')).resolves.toBe('after hint');
  });

  it('keeps event-owned reads through mutations but not through other invalidation', async () => {
    const flights = new ReadFlights();
    const event = deferred<string>();
    const transport = deferred<string>();
    const kept = flights.run('event', () => event.promise, null, 'event');
    const dropped = flights.run('transport', () => transport.promise);
    flights.invalidate({ preserveEventOwned: true });
    transport.resolve('stale');
    await expect(dropped).rejects.toBeInstanceOf(MetadataReadInvalidatedError);
    event.resolve('answer');
    await expect(kept).resolves.toBe('answer');

    const pendingLater = deferred<string>();
    const later = flights.run('event', () => pendingLater.promise, null, 'event');
    const rejected = expect(later).rejects.toBeInstanceOf(MetadataReadInvalidatedError);
    await Promise.resolve();
    flights.invalidate();
    pendingLater.resolve('overtaken');
    await rejected;
  });

  it('still fences a sealed read when access or data is invalidated', async () => {
    const flights = new ReadFlights();
    const old = deferred<string>();
    const first = flights.run('same', () => old.promise);
    flights.seal();
    flights.invalidate();
    old.resolve('before revocation');
    await expect(first).rejects.toBeInstanceOf(MetadataReadInvalidatedError);
  });

  it('releases rejected flights for retry and rejects an already cancelled consumer', async () => {
    const flights = new ReadFlights();
    await expect(flights.run('same', async () => { throw new Error('offline'); })).rejects.toThrow('offline');
    await expect(flights.run('same', async () => 'recovered')).resolves.toBe('recovered');
    const cancelled = AbortSignal.abort();
    const load = vi.fn();
    await expect(flights.run('same', load, cancelled)).rejects.toHaveProperty('name', 'AbortError');
    expect(load).not.toHaveBeenCalled();
  });
});
