import { describe, expect, it } from 'vitest';
import type { ActivityOverviewResponse } from '$lib/chat-v2/types';
import {
  activityOverviewHasContent,
  classifyActivityOverviewPresentation,
} from './activityOverviewState';

function overview(state: 'live' | 'catching_up' | 'partial' | 'failed', changedFiles = 0): ActivityOverviewResponse {
  return {
    schema_version: 2,
    projection_version: 'live-v1',
    scope: { key: 'conversation:c1', kind: 'conversation', conversation_id: 'c1' },
    summary: { changed_files: changedFiles, commands: 0, mutations: 0, artifacts: 0 },
    materialization: { state },
    workstreams: [],
    recent: {},
    graph_fingerprint: 'graph',
    graph_truncated: false,
  };
}

describe('activityOverviewState', () => {
  it('classifies empty live data as no activity', () => {
    const value = overview('live');
    expect(activityOverviewHasContent(value)).toBe(false);
    expect(classifyActivityOverviewPresentation(value)).toMatchObject({
      hasContent: false,
      lifecycle: { kind: 'none' },
    });
  });

  it.each(['catching_up', 'partial', 'failed'] as const)('retains content for %s', (state) => {
    expect(classifyActivityOverviewPresentation(overview(state, 2))).toMatchObject({
      hasContent: true,
    });
  });
});
