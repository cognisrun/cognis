import { describe, expect, it } from 'vitest';
import type { ShownWorkItem } from '$lib/stores/workItems';
import { workCopy, workStatus } from './work-item-view';

const NOW = Date.parse('2026-12-28T12:00:00Z');
const work = (patch: Partial<ShownWorkItem>): ShownWorkItem => ({
  id: 'conv:1', kind: 'conversation', title: 'Review', agent_id: null, project_id: null, origin: null, external: null,
  state: 'done', waiting: null, step: null, last_result: null, failure: null, open_url: '/chat/c',
  started_at: '2026-12-25T12:00:00Z', updated_at: '2026-12-28T11:59:00Z', actions: ['open'], ...patch,
});
const says = (patch: Partial<ShownWorkItem>, unread = false) => workStatus(work(patch), workCopy('en'), NOW, unread).text;
const watch = { kind: 'watch' as const, prompt: null, options: [], since: null };

describe('workStatus', () => {
  it('says every state with the same few words in both languages', () => {
    const cases: [Partial<ShownWorkItem>, boolean, string, string][] = [
      [{ state: 'queued' }, false, 'In progress', 'Probíhá'],
      [{ state: 'running' }, false, 'In progress', 'Probíhá'],
      [{ state: 'waiting_for_you' }, false, 'Waiting for you', 'Čeká na tebe'],
      [{ state: 'done' }, true, 'Finished · new', 'Dokončeno · nové'],
      [{ state: 'done' }, false, 'Finished', 'Dokončeno'],
      [{ state: 'failed' }, false, 'Failed', 'Selhalo'],
      [{ state: 'cancelled' }, false, 'Stopped', 'Zastaveno'],
    ];
    for (const [patch, unread, en, cs] of cases) {
      expect(workStatus(work(patch), workCopy('en'), NOW, unread).text).toBe(en);
      expect(workStatus(work(patch), workCopy('cs'), NOW, unread).text).toBe(cs);
    }
  });

  it('shows how long a task runs, and no time for a conversation, whose start says nothing about this turn', () => {
    expect(says({ state: 'running' })).toBe('In progress');
    expect(says({ state: 'running', kind: 'task', started_at: '2026-12-28T10:55:00Z' })).toBe('In progress · 1 h 5 min');
  });

  it('calls work in progress when nobody has to act, and paused only when the person paused it', () => {
    expect(says({ state: 'failed', agent_on_it: true })).toBe('In progress');
    expect(says({ state: 'paused' })).toBe('In progress');
    expect(says({ state: 'paused', kind: 'task', waiting: watch })).toBe('In progress');
    expect(says({ state: 'paused', kind: 'task' })).toBe('Paused');
  });

  it('keeps the reason of a failure apart from the word', () => {
    const status = workStatus(work({ state: 'failed', failure: { reason: 'No access.', at: null } }), workCopy('en'), NOW);
    expect(status).toMatchObject({ text: 'Failed', reason: 'No access.', id: 'failed' });
  });
});
