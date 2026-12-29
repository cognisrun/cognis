import { describe, expect, it } from 'vitest';
import type { WorkItem } from '$lib/types/api';
import { rowAnchorKey, rowWork, workAnchorVerb } from './work-item-view';

const work = (id: string, anchor: string | null, state: WorkItem['state'], updated: string, key: string | null = null): WorkItem => ({
  id, kind: 'conversation', title: id, agent_id: 'agent_a', project_id: null,
  origin: { type: anchor ? 'document' : 'chat', id: anchor ? 'lin_board' : 'conv_main', anchor },
  external: key ? { system: 'tracker', key, title: null, url: null } : null, state, waiting: null, step: null,
  last_result: null, failure: null, open_url: `/chat/${id}`, started_at: null, updated_at: updated, actions: ['open'],
});
const BOARD = { type: 'document', id: 'lin_board' };

describe('row anchors', () => {
  it('reads the row key of action and work anchors, keys with colons included', () => {
    expect(rowAnchorKey('action:delegate:t2')).toBe('t2');
    expect(rowAnchorKey('work:review:repo:42')).toBe('repo:42');
    expect(workAnchorVerb('work:review:repo:42')).toBe('review');
    expect(rowAnchorKey('fbt_1')).toBeNull();
    expect(workAnchorVerb('action:delegate:t2')).toBeNull();
  });
});

describe('rowWork', () => {
  it('prefers work started on the row over work about its item started elsewhere', () => {
    const items = [
      work('conv:chat', null, 'running', '2026-12-23T12:00:00Z', 'repo#1'),
      work('conv:row', 'work:review:t1', 'done', '2026-12-23T10:00:00Z', 'repo#1'),
    ];
    expect(rowWork(items, BOARD, 't1', 'repo#1').map((item) => item.id)).toEqual(['conv:row']);
  });

  it('shows work started in a chat when the row started none, matched by the external key', () => {
    const items = [work('conv:chat', null, 'running', '2026-12-23T12:00:00Z', 'repo#1'), work('conv:other', null, 'running', '2026-12-23T12:00:00Z', 'repo#2')];
    expect(rowWork(items, BOARD, 't1', 'repo#1').map((item) => item.id)).toEqual(['conv:chat']);
    expect(rowWork(items, BOARD, 't3', null)).toEqual([]);
  });

  it('ignores work another list started on a row with the same local key', () => {
    const other = { ...work('conv:other', 'work:review:t1', 'running', '2026-12-23T12:00:00Z', 'repo#9'),
      origin: { type: 'document' as const, id: 'lin_other', anchor: 'work:review:t1' } };
    expect(rowWork([other], BOARD, 't1', 'repo#1')).toEqual([]);
    // It still shows on the row about its external item.
    expect(rowWork([other], BOARD, 't5', 'repo#9').map((item) => item.id)).toEqual(['conv:other']);
  });

  it('of several, shows the newest active one, else the newest finished one', () => {
    const items = [
      work('conv:a', 'work:review:t1', 'running', '2026-12-23T09:00:00Z'),
      work('conv:b', 'work:reply:t1', 'failed', '2026-12-23T11:00:00Z'),
      work('conv:c', 'work:review:t1', 'waiting_for_you', '2026-12-23T10:00:00Z'),
    ];
    expect(rowWork(items, BOARD, 't1', null).map((item) => item.id)).toEqual(['conv:c']);
    expect(rowWork(items.filter((item) => item.id === 'conv:b'), BOARD, 't1', null).map((item) => item.id)).toEqual(['conv:b']);
  });
});
