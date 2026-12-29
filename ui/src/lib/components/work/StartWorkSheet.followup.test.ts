import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { readable, writable } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { itemCopy } from '$lib/items/copy';
import type { ItemWork } from '$lib/items/types';
import type { ShownWorkItem } from '$lib/stores/workItems';
import StartWorkSheet from './StartWorkSheet.svelte';

const mocks = vi.hoisted(() => ({ startRowWork: vi.fn(), send: vi.fn(), close: vi.fn(), runs: [] as unknown[], live: null as null | { set(value: unknown[]): void } }));

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$lib/stores/workItems', async (importOriginal) => ({
  ...(await importOriginal<typeof import('$lib/stores/workItems')>()),
  startRowWork: mocks.startRowWork,
  sendToWorkItem: mocks.send,
  closeWorkRun: mocks.close,
  workAgents: readable(new Map()),
  workItemsFor: () => {
    const store = writable<unknown[]>(mocks.runs);
    mocks.live = store;
    return store;
  },
}));

const work: ItemWork = {
  verbs: [{ id: 'investigate', label: 'Investigate', mode: 'conversation' }, { id: 'explain', label: 'Explain', mode: 'conversation' },
    { id: 'request', label: 'Something else…', mode: 'conversation', request: true }],
  agents: ['agent_a'], context: { system_column: 'system' },
};
const ORIGIN = { type: 'document', id: 'dlv_board' } as const;
const run = (state: ShownWorkItem['state'], verb = 'investigate'): ShownWorkItem => ({
  id: 'conv:mconv_1', kind: 'conversation', title: 'Investigate: disk', agent_id: 'agent_a', project_id: null,
  origin: { ...ORIGIN, anchor: `work:${verb}:ISS-1` }, external: null, state, waiting: null, step: null, last_result: null, failure: null,
  open_url: '/chat/conv_child', started_at: null, updated_at: '2026-12-25T10:00:00Z', actions: ['open', 'send'], todos: [],
});

function open(initialVerb = 'investigate') {
  const anchor = document.createElement('div');
  document.body.append(anchor);
  return render(StartWorkSheet, { props: {
    anchor, rowAnchor: () => anchor, documentId: 'dlv_board', origin: ORIGIN as never, blockId: 'issues', rowKey: 'ISS-1', params: {},
    row: { title: 'Disk full', system: 'alerts' }, titleColumn: 'title', columnLabel: (key: string) => key,
    verbs: work.verbs, initialVerb, work, copy: itemCopy('en'), onclose: vi.fn(),
  } });
}

describe('StartWorkSheet on a verb that already has a run', () => {
  beforeEach(() => {
    mocks.startRowWork.mockReset().mockResolvedValue({ created: true, work_item: {} });
    mocks.send.mockReset().mockResolvedValue({ id: 'conv:mconv_1', state: 'running' });
    mocks.close.mockReset().mockResolvedValue(undefined);
    mocks.runs = [run('done')];
  });
  afterEach(cleanup);

  it('offers the follow-up first and sends the message into the existing run, never a second run beside it', async () => {
    open();
    expect(screen.getByRole('radio', { name: 'Follow up on the existing run' })).toBeChecked();
    expect(screen.getByRole('radio', { name: 'Start a new one' })).toBeInTheDocument();
    expect(screen.getByTestId('start-work-submit')).toBeDisabled();
    await fireEvent.input(screen.getByTestId('start-work-text'), { target: { value: 'Is it the backup job?' } });
    await fireEvent.click(screen.getByTestId('start-work-submit'));
    expect(mocks.send).toHaveBeenCalledWith('conv:mconv_1', 'Is it the backup job?', expect.any(String));
    expect(mocks.startRowWork).not.toHaveBeenCalled();
    expect(mocks.close).not.toHaveBeenCalled();
  });

  it('starts a new run only when chosen: the finished run is closed first, then the verb starts as usual', async () => {
    open();
    await fireEvent.click(screen.getByRole('radio', { name: 'Start a new one' }));
    await fireEvent.click(screen.getByTestId('start-work-submit'));
    await vi.waitFor(() => expect(mocks.startRowWork).toHaveBeenCalledOnce());
    expect(mocks.close).toHaveBeenCalledWith(expect.objectContaining({ id: 'conv:mconv_1' }));
    expect(mocks.close.mock.invocationCallOrder[0]).toBeLessThan(mocks.startRowWork.mock.invocationCallOrder[0]);
    expect(mocks.send).not.toHaveBeenCalled();
  });

  it('starts nothing when the finished run cannot be closed', async () => {
    mocks.close.mockRejectedValue(new Error('Agent work is closed'));
    open();
    await fireEvent.click(screen.getByRole('radio', { name: 'Start a new one' }));
    await fireEvent.click(screen.getByTestId('start-work-submit'));
    expect((await screen.findByRole('alert')).textContent).toContain('Agent work is closed');
    expect(mocks.startRowWork).not.toHaveBeenCalled();
    expect(screen.getByTestId('start-work-submit')).not.toBeDisabled();
  });

  it('can only follow up a run that waits for a reply, since a second run would run beside it', () => {
    mocks.runs = [run('waiting_for_you')];
    open();
    expect(screen.getByTestId('start-work-follow-up').textContent).toBe('Follow up on the existing run');
    expect(screen.queryByRole('radio', { name: 'Start a new one' })).toBeNull();
  });

  it('does not turn the message into new work or another run when the run it was shown for is closed meanwhile', async () => {
    open();
    await fireEvent.input(screen.getByTestId('start-work-text'), { target: { value: 'Is it the backup job?' } });
    mocks.live!.set([]);
    await vi.waitFor(() => expect(screen.getByTestId('start-work-follow-up').textContent).toContain('no longer open'));
    expect(screen.getByTestId('start-work-submit')).toBeDisabled();
    await fireEvent.submit(screen.getByTestId('start-work-text').closest('form')!);
    expect(mocks.send).not.toHaveBeenCalled();
    expect(mocks.startRowWork).not.toHaveBeenCalled();
  });

  it('names what goes along in the words of the row, never by an internal key', () => {
    mocks.runs = [];
    open();
    expect(screen.getByTestId('start-work-attached')).toHaveTextContent('Attached: Disk full');
    expect(document.body.textContent).not.toContain('ISS-1');
  });

  it('starts a verb that has no run as usual', async () => {
    open('explain');
    expect(screen.queryByTestId('start-work-follow-up')).toBeNull();
    await fireEvent.click(screen.getByTestId('start-work-submit'));
    expect(mocks.startRowWork).toHaveBeenCalledOnce();
  });

  it('sends nothing while another turn on the row has begun, so the choice never turns into another', async () => {
    open();
    await fireEvent.input(screen.getByTestId('start-work-text'), { target: { value: 'Is it the backup job?' } });
    expect(screen.getByTestId('start-work-submit')).not.toBeDisabled();
    mocks.live!.set([run('running')]);
    await vi.waitFor(() => expect(screen.getByTestId('start-work-submit')).toBeDisabled());
    await fireEvent.submit(screen.getByTestId('start-work-text').closest('form')!);
    expect(mocks.send).not.toHaveBeenCalled();
    expect(mocks.startRowWork).not.toHaveBeenCalled();
  });

  it('asks only for the words of a request, needs them, and starts new work beside an earlier request', async () => {
    mocks.runs = [run('done', 'request')];
    open('request');
    expect(screen.queryByRole('radio', { name: 'Investigate' })).toBeNull();
    expect(screen.queryByText('Explain')).toBeNull();
    const text = screen.getByTestId('start-work-text');
    expect(text).toBeRequired();
    expect(text).toHaveAttribute('placeholder', 'Tell the agent what to do');
    expect(screen.getByRole('radio', { name: 'Start a new one' })).toBeChecked();
    const submit = screen.getByTestId('start-work-submit');
    expect(submit.textContent?.trim()).toBe('Start');
    for (const empty of ['', '  \n ']) {
      await fireEvent.input(text, { target: { value: empty } });
      expect(submit).toBeDisabled();
    }
    await fireEvent.submit(text.closest('form')!);
    expect(mocks.startRowWork).not.toHaveBeenCalled();

    await fireEvent.input(text, { target: { value: 'Reply that I will look next week, and remind me then' } });
    await fireEvent.click(submit);
    await vi.waitFor(() => expect(mocks.startRowWork).toHaveBeenCalledOnce());
    // The finished request is closed first, so the new words never land in its conversation.
    expect(mocks.close).toHaveBeenCalledWith(expect.objectContaining({ id: 'conv:mconv_1' }));
    const sent = JSON.stringify(mocks.startRowWork.mock.calls[0]);
    expect(sent).toContain('"verb":"request"');
    expect(sent).toContain('Reply that I will look next week, and remind me then');
  });

  it('keeps the sheet open with the error when the message is refused', async () => {
    mocks.send.mockRejectedValue(new Error('This work takes no message now'));
    open();
    await fireEvent.input(screen.getByTestId('start-work-text'), { target: { value: 'More' } });
    await fireEvent.click(screen.getByTestId('start-work-submit'));
    expect((await screen.findByRole('alert')).textContent).toContain('This work takes no message now');
    expect(screen.getByTestId('start-work-submit')).not.toBeDisabled();
    // The reply may be all that was lost: the untouched text is the same submission, text written again is not.
    await fireEvent.click(screen.getByTestId('start-work-submit'));
    await vi.waitFor(() => expect(mocks.send).toHaveBeenCalledTimes(2));
    await vi.waitFor(() => expect(screen.getByTestId('start-work-submit')).not.toBeDisabled());
    await fireEvent.input(screen.getByTestId('start-work-text'), { target: { value: '' } });
    await fireEvent.input(screen.getByTestId('start-work-text'), { target: { value: 'Is it the backup job?' } });
    await fireEvent.click(screen.getByTestId('start-work-submit'));
    await vi.waitFor(() => expect(mocks.send).toHaveBeenCalledTimes(3));
    const keys = mocks.send.mock.calls.map((call) => call[2]);
    expect(keys[1]).toBe(keys[0]);
    expect(keys[2]).not.toBe(keys[0]);
  });
});
