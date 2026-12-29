import { cleanup, render, screen } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import ChatMessage from './ChatMessage.svelte';
import { now } from '$lib/stores/now';
import type { MessageTimelineItem } from '$lib/timeline-render-model';

let unsubscribe = () => {};

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date('2026-12-28T10:00:00Z'));
});

afterEach(() => {
  cleanup();
  unsubscribe();
  vi.useRealTimers();
});

it('shows a message that arrives between two clock updates as just now', async () => {
  // Another row keeps the shared clock running, so it is 45 seconds behind here.
  unsubscribe = now.subscribe(() => {});
  vi.advanceTimersByTime(45_000);
  const item: MessageTimelineItem = {
    id: 'msg-new', kind: 'message', sessionId: 'sess_time', role: 'user', content: 'Hello', html: '<p>Hello</p>', seq: 1,
    timestamp: '2026-12-28T10:00:45Z',
  };
  render(ChatMessage, { item });
  expect(screen.getByText(/ · just now$/)).toBeInTheDocument();

  vi.advanceTimersByTime(75_000);
  await tick();
  expect(screen.getByText(/ · 1 minute ago$/)).toBeInTheDocument();
});
