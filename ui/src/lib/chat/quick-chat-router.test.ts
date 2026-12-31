import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { ConversationAgentRoute } from '$lib/types/api';
import { MIN_ROUTE_CHARS, QuickChatRouter, ROUTE_DEBOUNCE_MS } from './quick-chat-router';

const route = (agent_id: string): ConversationAgentRoute => ({ agent_id, confidence: 0.9, reason: 'classified', alternatives: [] });
const SENTENCE = 'please review the nightly backup report';

describe('QuickChatRouter', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  function setup(fetchRoute = vi.fn(async (_text: string, _project: string | null, _signal: AbortSignal) => route('agent-ops'))) {
    const onRoute = vi.fn();
    return { fetchRoute, onRoute, router: new QuickChatRouter(fetchRoute, onRoute) };
  }

  it('asks only for drafts of at least twelve characters, once typing pauses', async () => {
    const { fetchRoute, onRoute, router } = setup();
    router.update('x'.repeat(MIN_ROUTE_CHARS - 1), null);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchRoute).not.toHaveBeenCalled();

    router.update(SENTENCE.slice(0, 20), null);
    router.update(SENTENCE.slice(0, 30), null);
    router.update(SENTENCE, 'proj-1');
    // A pause between words is not the end of the sentence.
    await vi.advanceTimersByTimeAsync(1_000);
    expect(fetchRoute).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(ROUTE_DEBOUNCE_MS - 1_000);
    expect(fetchRoute).toHaveBeenCalledTimes(1);
    expect(fetchRoute.mock.calls[0].slice(0, 2)).toEqual([SENTENCE, 'proj-1']);
    expect(onRoute).toHaveBeenCalledWith(route('agent-ops'));
  });

  it('starts at most one request every 1.5 seconds', async () => {
    const { fetchRoute, router } = setup();
    router.update(SENTENCE, null);
    await vi.advanceTimersByTimeAsync(ROUTE_DEBOUNCE_MS);
    expect(fetchRoute).toHaveBeenCalledTimes(1);

    router.update(`${SENTENCE} and the weekly one`, null);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(fetchRoute).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(fetchRoute).toHaveBeenCalledTimes(2);
  });

  it('cancels a stale request and ignores its answer', async () => {
    let release!: (value: ConversationAgentRoute) => void;
    const signals: AbortSignal[] = [];
    const fetchRoute = vi.fn((_text: string, _project: string | null, signal: AbortSignal) => {
      signals.push(signal);
      return new Promise<ConversationAgentRoute>((resolve) => { release = resolve; });
    });
    const { onRoute, router } = setup(fetchRoute);
    router.update(SENTENCE, null);
    await vi.advanceTimersByTimeAsync(ROUTE_DEBOUNCE_MS);
    expect(signals).toHaveLength(1);

    router.update(`${SENTENCE} for the finance team`, null);
    expect(signals[0].aborted).toBe(true);
    release(route('agent-stale'));
    await vi.advanceTimersByTimeAsync(0);
    expect(onRoute).not.toHaveBeenCalled();
  });

  it('does not ask again for a draft it already routed', async () => {
    const { fetchRoute, router } = setup();
    router.update(SENTENCE, null);
    await vi.advanceTimersByTimeAsync(ROUTE_DEBOUNCE_MS);
    router.update(`${SENTENCE}  `, null);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchRoute).toHaveBeenCalledTimes(1);
    // The project changes the candidate agents, so it asks again.
    router.update(SENTENCE, 'proj-1');
    await vi.advanceTimersByTimeAsync(2_000);
    expect(fetchRoute).toHaveBeenCalledTimes(2);
  });

  it('keeps quiet on errors and pauses after a rate limit', async () => {
    const fetchRoute = vi.fn()
      .mockRejectedValueOnce(Object.assign(new Error('rate'), { status: 429 }))
      .mockResolvedValue(route('agent-ops'));
    const { onRoute, router } = setup(fetchRoute);
    router.update(SENTENCE, null);
    await vi.advanceTimersByTimeAsync(ROUTE_DEBOUNCE_MS);
    expect(onRoute).not.toHaveBeenCalled();

    router.update(`${SENTENCE} again`, null);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchRoute).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchRoute).toHaveBeenCalledTimes(2);
    expect(onRoute).toHaveBeenCalledTimes(1);
  });

  it('never exceeds the rate budget', async () => {
    const { fetchRoute, router } = setup();
    for (let index = 0; index < 40; index += 1) {
      router.update(`${SENTENCE} number ${index}`, null);
      await vi.advanceTimersByTimeAsync(1_500);
    }
    // 40 edits over 60 s would be 40 requests without the cap; the server allows 30 a minute.
    expect(fetchRoute.mock.calls.length).toBeLessThanOrEqual(24);
  });

  it('stops routing for good after a manual pick', async () => {
    let release!: (value: ConversationAgentRoute) => void;
    const fetchRoute = vi.fn(() => new Promise<ConversationAgentRoute>((resolve) => { release = resolve; }));
    const { onRoute, router } = setup(fetchRoute);
    router.update(SENTENCE, null);
    await vi.advanceTimersByTimeAsync(ROUTE_DEBOUNCE_MS);
    router.lock();
    release(route('agent-late'));
    await vi.advanceTimersByTimeAsync(0);
    router.update(`${SENTENCE} with more words`, null);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(onRoute).not.toHaveBeenCalled();
    expect(fetchRoute).toHaveBeenCalledTimes(1);
  });
});
