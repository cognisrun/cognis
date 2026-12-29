import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TimelineItem } from '$lib/chat-v2/types';
import type { ShownWorkItem } from '$lib/stores/workItems';
import WorkFollowUp from './WorkFollowUp.svelte';

const mocks = vi.hoisted(() => ({ snapshot: vi.fn(), tasksChat: vi.fn(), openMiniChat: vi.fn() }));
vi.mock('$lib/chat-v2/api', () => ({ chatV2Api: { snapshot: mocks.snapshot } }));
vi.mock('$lib/api/client', () => ({ api: { tasks: { chat: mocks.tasksChat } } }));
vi.mock('$lib/chat/mini-chat', () => ({ openMiniChat: mocks.openMiniChat }));
vi.mock('$lib/chat-v2/conversation-controller.svelte', () => ({ holdConversation: () => ({ controller: { id: 'held' } }) }));
vi.mock('$lib/components/chat-surface/SurfaceComposer.svelte', async () => ({ default: (await import('./WorkFollowUp.composer-stub.svelte')).default }));

const message = (n: number, role: 'user' | 'assistant', content: string, turn: string): TimelineItem => ({
  id: `m${n}`, kind: 'message', role, content, message_id: `m${n}`, turn_id: turn, sort_key: String(n).padStart(4, '0'), source_refs: [], stable: true,
} as unknown as TimelineItem);

const conversation = (state: ShownWorkItem['state'], actions: ShownWorkItem['actions']): ShownWorkItem => ({
  id: 'conv:mconv_1', kind: 'conversation', title: 'Investigate: disk', agent_id: 'agent_a', project_id: null,
  origin: { type: 'app', id: 'pcfg_board', anchor: 'work:investigate:k1' }, external: null, state, waiting: null, step: null,
  last_result: { summary: 'The disk fills in 25 hours.', deliverable_id: null, at: '2026-12-25T10:00:00Z' }, failure: null,
  open_url: '/chat/conv_child', started_at: null, updated_at: '2026-12-25T10:00:00Z', actions, todos: [],
});

beforeEach(() => {
  mocks.snapshot.mockReset().mockResolvedValue({ timeline: { items: [] } });
  mocks.tasksChat.mockReset();
  mocks.openMiniChat.mockReset();
});
afterEach(cleanup);

describe('WorkFollowUp', () => {
  it("opens the run's own conversation composer, sending through the work item", async () => {
    render(WorkFollowUp, { item: conversation('done', ['open', 'send']) });
    const field = screen.getByTestId('work-follow-up-field');
    expect(field).not.toBeDisabled();
    expect(field.textContent).toContain('Ask a follow-up');
    await fireEvent.click(field);
    const composer = await screen.findByTestId('composer-stub');
    expect(composer.dataset.workItem).toBe('conv:mconv_1');
    expect(composer.dataset.conversation).toBe('conv_child');
  });

  it('keeps the field disabled while the agent works on a message, and enables it again when the turn is over', async () => {
    const view = render(WorkFollowUp, { item: conversation('running', ['open']) });
    expect(screen.getByTestId('work-follow-up-field')).toBeDisabled();
    await view.rerender({ item: conversation('done', ['open', 'send']) });
    expect(screen.getByTestId('work-follow-up-field')).not.toBeDisabled();
  });

  it('shows the latest question above the answer and folds earlier exchanges under a count', async () => {
    mocks.snapshot.mockResolvedValue({ timeline: { items: [
      message(1, 'user', 'Brief from the board', 't1'), message(2, 'assistant', 'First answer', 't1'),
      message(3, 'user', 'Is it the backup job?', 't2'), message(4, 'assistant', 'Probably', 't2'),
      message(5, 'user', 'Show the evidence', 't3'), message(6, 'assistant', 'Here it is', 't3'),
    ] } });
    render(WorkFollowUp, { item: conversation('done', ['open', 'send']) });
    expect((await screen.findByTestId('work-thread-question')).textContent).toContain('Show the evidence');
    const earlier = screen.getByTestId('work-thread-earlier');
    expect(earlier.textContent).toContain('3 earlier');
    expect(screen.queryByTestId('work-thread-earlier-list')).toBeNull();
    await fireEvent.click(earlier);
    const list = screen.getByTestId('work-thread-earlier-list');
    expect(list.textContent).toContain('First answer');
    expect(list.textContent).toContain('Is it the backup job?');
    expect(list.textContent).not.toContain('Brief from the board');
  });

  it('reads the thread again when the work item changes, never on a timer', async () => {
    const view = render(WorkFollowUp, { item: conversation('running', ['open']) });
    await waitFor(() => expect(mocks.snapshot).toHaveBeenCalledTimes(1));
    await view.rerender({ item: { ...conversation('done', ['open', 'send']), updated_at: '2026-12-25T10:05:00Z' } });
    await waitFor(() => expect(mocks.snapshot).toHaveBeenCalledTimes(2));
  });

  it('continues a finished task in a task chat, since a task has no conversation to message', async () => {
    mocks.tasksChat.mockResolvedValue({ conversation_id: 'conv_task_chat', session_id: 's1' });
    const task: ShownWorkItem = { ...conversation('done', ['open', 'continue']), id: 'task:t1', kind: 'task', open_url: '/tasks/t1' };
    render(WorkFollowUp, { item: task });
    expect(screen.queryByTestId('work-follow-up-field')).toBeNull();
    await fireEvent.click(screen.getByTestId('work-continue-chat'));
    await waitFor(() => expect(mocks.openMiniChat).toHaveBeenCalledWith(expect.objectContaining({ href: '/chat/conv_task_chat' })));
    expect(mocks.tasksChat).toHaveBeenCalledWith('t1');
    expect(mocks.snapshot).not.toHaveBeenCalled();
  });

  it('offers a project reader neither the follow-up field nor Continue in chat on a finished task', () => {
    const task: ShownWorkItem = { ...conversation('done', ['open']), id: 'task:t1', kind: 'task', open_url: '/tasks/t1' };
    render(WorkFollowUp, { item: task });
    expect(screen.queryByTestId('work-continue-chat')).toBeNull();
    expect(screen.queryByTestId('work-follow-up-field')).toBeNull();
  });

  it('takes a message for a task that is running, through the same composer', async () => {
    const task: ShownWorkItem = { ...conversation('running', ['open', 'send']), id: 'task:t1', kind: 'task', open_url: '/tasks/t1' };
    render(WorkFollowUp, { item: task });
    await fireEvent.click(screen.getByTestId('work-follow-up-field'));
    expect((await screen.findByTestId('composer-stub')).dataset.workItem).toBe('task:t1');
  });
});
