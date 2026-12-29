import { describe, expect, it } from 'vitest';
import type { ShownWorkItem } from '$lib/stores/workItems';
import { verbStatesByRow } from './work-item-view';

const ORIGIN = { type: 'document', id: 'doc_a' };
const run = (id: string, state: ShownWorkItem['state'], patch: Partial<ShownWorkItem> = {}): ShownWorkItem => ({
  id, kind: 'conversation', title: id, agent_id: null, project_id: null,
  origin: { ...ORIGIN, anchor: 'work:investigate:row 1: a' } as ShownWorkItem['origin'], external: null, state,
  waiting: null, step: null, last_result: null, failure: null, open_url: '/chat/c', started_at: null,
  updated_at: '2026-12-25T10:00:00Z', actions: ['open', 'send'], ...patch,
} as ShownWorkItem);

describe('verbStatesByRow', () => {
  it('is busy while the verb has a run going, whatever else ran before, and keys rows that contain colons', () => {
    const states = verbStatesByRow([
      run('conv:old', 'done', { updated_at: '2026-12-24T10:00:00Z' }),
      run('conv:new', 'running', { actions: ['open', 'cancel'] }),
    ], ORIGIN);
    expect(states['row 1: a'].investigate.phase).toBe('busy');
  });

  it('turns into a follow-up when the run waits for the person or is done, and takes messages', () => {
    expect(verbStatesByRow([run('c', 'done')], ORIGIN)['row 1: a'].investigate.phase).toBe('followup');
    expect(verbStatesByRow([run('c', 'waiting_for_you')], ORIGIN)['row 1: a'].investigate.phase).toBe('followup');
  });

  it('leaves the verb alone when the run takes no message, failed, or was cancelled', () => {
    expect(verbStatesByRow([run('c', 'waiting_for_you', { actions: ['open', 'approve', 'deny'] })], ORIGIN)).toEqual({});
    expect(verbStatesByRow([run('c', 'done', { actions: ['open'] })], ORIGIN)).toEqual({});
    expect(verbStatesByRow([run('c', 'failed')], ORIGIN)).toEqual({});
    expect(verbStatesByRow([run('c', 'cancelled')], ORIGIN)).toEqual({});
  });

  it('counts a start still waiting for the server as busy, and ignores other origins and unanchored work', () => {
    const placeholder = run('pending:x', 'queued', { optimistic: true, actions: [] });
    expect(verbStatesByRow([placeholder], ORIGIN)['row 1: a'].investigate.phase).toBe('busy');
    expect(verbStatesByRow([placeholder], { type: 'document', id: 'doc_b' })).toEqual({});
    expect(verbStatesByRow([run('c', 'running', { origin: { ...ORIGIN, anchor: 'fbt_1' } as ShownWorkItem['origin'] })], ORIGIN)).toEqual({});
  });
});
