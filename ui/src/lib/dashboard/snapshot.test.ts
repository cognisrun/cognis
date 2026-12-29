import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// The account this document holds (document coordination owner: profile and account).
const coordination = vi.hoisted(() => ({ owner: 'profile\na@example.com' as string | null }));
vi.mock('$lib/document-coordination', () => ({ documentCoordination: () => coordination }));

import {
  flushSnapshots, forgetDashboardSnapshots, readSnapshot, settleInitialLoads, trackInitialLoad, writeSnapshot,
} from './snapshot';

const stored = () => Object.keys(localStorage).filter(key => key.startsWith('cognis.dashboard.snapshot.'));

beforeEach(() => { coordination.owner = 'profile\na@example.com'; });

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

  it('survives the app being closed and started again', async () => {
    writeSnapshot('a@example.com', 'home', { agents: ['atlas'] });
    flushSnapshots('a@example.com');
    // A new start has a fresh module with an empty memory, and the same device storage.
    vi.resetModules();
    const restarted = await import('./snapshot');
    expect(restarted.readSnapshot('a@example.com', 'home')).toEqual({ agents: ['atlas'] });
    expect(restarted.readSnapshot('b@example.com', 'home')).toBeNull();
  });

  it('keeps one account on the device', () => {
    writeSnapshot('a@example.com', 'home', { agents: ['atlas'] });
    flushSnapshots('a@example.com');
    coordination.owner = 'profile\nb@example.com';
    writeSnapshot('b@example.com', 'home', { agents: ['vela'] });
    flushSnapshots('b@example.com');
    expect(stored()).toHaveLength(1);
    expect(localStorage.getItem(stored()[0])).toContain('vela');
  });

  it('is not written by a window whose account was signed out elsewhere', () => {
    writeSnapshot('a@example.com', 'home', { agents: ['atlas'] });
    coordination.owner = null;
    flushSnapshots('a@example.com');
    expect(stored()).toEqual([]);
  });

  it('is gone after logout', () => {
    writeSnapshot('a@example.com', 'home', { agents: ['atlas'] });
    flushSnapshots('a@example.com');
    forgetDashboardSnapshots();
    expect(stored()).toEqual([]);
    expect(readSnapshot('a@example.com', 'home')).toBeNull();
  });

  it('ignores unreadable stored data', () => {
    writeSnapshot('a@example.com', 'home', { agents: ['atlas'] });
    flushSnapshots('a@example.com');
    const [key] = stored();
    forgetDashboardSnapshots();
    localStorage.setItem(key, '{not json');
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
