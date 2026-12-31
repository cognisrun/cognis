import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TimelineScope } from '$lib/chat-v2/types';
import type { ToolCallTimelineItem } from '$lib/timeline-render-model';
import ToolCallBlock from './ToolCallBlock.svelte';
import { loadToolCallDetails } from './tool-call-details-loader';

vi.mock('$lib/document-coordination', async (original) => ({
  ...await original<typeof import('$lib/document-coordination')>(),
  documentCoordination: () => ({
    capture: () => ({ assertCurrent: () => {}, validate: async () => {}, signal: new AbortController().signal }),
    onInvalidated: () => () => {},
  }),
}));

await loadToolCallDetails();

const command = 'find . -name "*.log" -mtime +7 -delete';
let sequence = 0;
let scope: TimelineScope;
let posts: Record<string, unknown>[];
let answer: () => Response;
let listed: () => Response;

const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { 'content-type': 'application/json' } });

function bash(overrides: Partial<ToolCallTimelineItem> = {}): ToolCallTimelineItem {
  return { kind: 'tool_call', id: 'call-1', callId: 'call-1', toolName: 'bash', arguments: { command },
    status: 'started', timestamp: '2026-11-03T21:23:00Z', ...overrides };
}

beforeEach(() => {
  // Each test shows another conversation, as the descriptions outlive one view.
  const id = `conv-${++sequence}`;
  scope = { key: `conversation:${id}`, kind: 'conversation', conversation_id: id };
  posts = [];
  listed = () => json({ conversation_id: id, descriptions: {} });
  answer = () => json({ call_id: 'call-1', description: 'Delete logs older than a week' });
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method !== 'POST') return listed();
    posts.push(JSON.parse(String(init.body)));
    return answer();
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const button = () => screen.queryByRole('button', { name: 'Describe command' });

describe('describing a shell call', () => {
  it('shows the generated description in every view of a running call and removes the control', async () => {
    render(ToolCallBlock, { item: bash(), scope });
    // The same call in the Work sidebar, whose scope is the child session.
    const session: TimelineScope = { key: 'session:s', kind: 'session', session_id: 's', conversation_id: scope.conversation_id };
    render(ToolCallBlock, { item: bash(), scope: session, density: 'compact', summaryMode: 'command', compactLabelMode: 'description' });
    await waitFor(() => expect(screen.getAllByRole('button', { name: 'Describe command' })).toHaveLength(2));

    await fireEvent.click(screen.getAllByRole('button', { name: 'Describe command' })[0]);
    await waitFor(() => expect(button()).toBeNull());
    expect(posts).toEqual([{ conversation_id: scope.conversation_id, call_id: 'call-1', command }]);
    expect(screen.getAllByText('Delete logs older than a week').length).toBeGreaterThanOrEqual(2);
  });

  it('shows a stored description without asking again', async () => {
    listed = () => json({ conversation_id: scope.conversation_id, descriptions: { 'call-1': 'Remove old logs' } });
    render(ToolCallBlock, { item: bash({ status: 'completed' }), scope });
    expect((await screen.findAllByText('Remove old logs')).length).toBeGreaterThan(0);
    expect(button()).toBeNull();
  });

  it('keeps the control after a failure', async () => {
    answer = () => json({ detail: { code: 'description_failed', message: 'no' } }, 502);
    render(ToolCallBlock, { item: bash(), scope });
    await waitFor(() => expect(button()).not.toBeNull());
    await fireEvent.click(button()!);
    await waitFor(() => { expect(posts).toHaveLength(1); expect(button()).toBeEnabled(); });
  });

  it('is offered only for own shell calls without a description', async () => {
    render(ToolCallBlock, { item: bash({ arguments: { command, description: 'Written by the model' } }), scope });
    render(ToolCallBlock, { item: bash({ toolName: 'read', arguments: { file_path: '/tmp/a' } }), scope });
    listed = () => json({ detail: { code: 'not_found', message: 'no' } }, 404);
    render(ToolCallBlock, { item: bash(), scope });
    await waitFor(() => expect(fetch).toHaveBeenCalledOnce());
    await new Promise(resolve => setTimeout(resolve, 20));
    expect(button()).toBeNull();
  });
});
