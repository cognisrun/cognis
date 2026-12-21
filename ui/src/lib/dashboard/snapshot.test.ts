import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  flushSnapshots, forgetDashboardSnapshots, readSnapshot, settleInitialLoads, trackInitialLoad, writeSnapshot,
} from './snapshot';

afterEach(() => {
  forgetDashboardSnapshots();
  vi.useRealTimers();
});

describe('the dashboard snapshot', () => {
  it('returns what the last visit left, for that account only', () => {
    writeSnapshot('a@example.com', 'home', { agents: ['atlas'] });
    expect(readSnapshot('a@example.com', 'home')).toEqual({ agents: ['atlas'] });
    expect(readSnapshot('b@example.com', 'home')).toBeNull();
    expect(readSnapshot(null, 'home')).toBeNull();
  });

  it('survives a reload through session storage', async () => {
    writeSnapshot('a@example.com', 'home', { agents: ['atlas'] });
    flushSnapshots('a@example.com');
    // A reload starts a fresh module with an empty memory, and the same tab storage.
    vi.resetModules();
    const reloaded = await import('./snapshot');
    expect(reloaded.readSnapshot('a@example.com', 'home')).toEqual({ agents: ['atlas'] });
  });

  it('is gone after logout', () => {
    writeSnapshot('a@example.com', 'home', { agents: ['atlas'] });
    flushSnapshots('a@example.com');
    forgetDashboardSnapshots();
    expect(sessionStorage.getItem('cognis.dashboard.snapshot.v1:a@example.com')).toBeNull();
    expect(readSnapshot('a@example.com', 'home')).toBeNull();
  });

  it('ignores unreadable stored data', () => {
    sessionStorage.setItem('cognis.dashboard.snapshot.v1:a@example.com', '{not json');
    expect(readSnapshot('a@example.com', 'home')).toBeNull();
  });
});

describe('a cold dashboard settling', () => {
  it('waits for every registered first read, however many register meanwhile', async () => {
    let finishFirst!: () => void;
    let finishSecond!: () => void;
    const order: string[] = [];
    trackInitialLoad(new Promise<void>((resolve) => { finishFirst = resolve; }).then(() => { order.push('first'); }));
    const settled = settleInitialLoads(5_000).then(() => order.push('settled'));
    trackInitialLoad(new Promise<void>((resolve) => { finishSecond = resolve; }).then(() => { order.push('second'); }));
    finishFirst();
    await Promise.resolve();
    finishSecond();
    await settled;
    expect(order).toEqual(['first', 'second', 'settled']);
  });

  it('shows the dashboard after the cap even when a read is slow', async () => {
    vi.useFakeTimers();
    trackInitialLoad(new Promise(() => undefined));
    let done = false;
    const settled = settleInitialLoads(1_500).then(() => { done = true; });
    await vi.advanceTimersByTimeAsync(1_499);
    expect(done).toBe(false);
    await vi.advanceTimersByTimeAsync(2);
    await settled;
    expect(done).toBe(true);
  });
});
