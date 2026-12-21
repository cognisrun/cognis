import { cleanup, render, screen, waitFor } from '@testing-library/svelte';
import { flushSync } from 'svelte';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { loginFixtureAccount } from '../../../test/verified-account';
import { auth } from '$lib/stores/auth';
import type { Agent, RuntimeSelection } from '$lib/types/api';
import { conversationTimelineScope, type ChatSnapshot } from '$lib/chat-v2/types';

const mocks = vi.hoisted(() => ({
  intarisDetail: vi.fn(),
  backgroundWork: vi.fn(),
}));
vi.mock('$lib/api/client', () => ({
  api: {
    artifacts: { upload: vi.fn() },
    conversations: { backgroundWork: mocks.backgroundWork },
    sessions: { intarisDetail: mocks.intarisDetail },
  },
}));
// Views of one account share the conversation's controller and timeline.
vi.mock('$lib/offline/cache', async (importOriginal) => ({
  ...await importOriginal<typeof import('$lib/offline/cache')>(),
  offlineCache: {
    currentOwner: 'profile-fixture@cognis.test',
    onOwnerChange: () => () => undefined,
    get: async () => null,
    put: async () => true,
  },
}));
vi.mock('$lib/components/chat-v2/ScopedChatV2Timeline.svelte', async () => (
  import('./SurfaceConversation.timeline-test-fixture.svelte')
));
vi.mock('$lib/components/chat-v2/ChatV2Composer.svelte', async () => (
  import('./SurfaceConversation.profile-composer-test-fixture.svelte')
));
vi.mock('$lib/components/chat-v2/ConversationPendingInteractions.svelte', async () => (
  import('./SurfaceConversation.interactions-test-fixture.svelte')
));
vi.mock('$lib/components/chat-v2/QueuedMessagesPanel.svelte', async () => (
  import('./SurfaceConversation.queue-test-fixture.svelte')
));

import SurfaceConversation from './SurfaceConversation.svelte';
import { acquireTimeline, clearTimelineMemory } from '$lib/chat-v2/timeline-controller.svelte';

const agent = {
  agent_id: 'engineer',
  default_agent_profile_id: 'developer',
  agent_profiles: {
    developer: { profile_id: 'developer' },
    'developer-senior': { profile_id: 'developer-senior', quick_switch: true, quick_switch_index: 1 },
    architect: { profile_id: 'architect', quick_switch: true, quick_switch_index: 2 },
  },
} as unknown as Agent;

function runtime(profileId: string, revision: number): RuntimeSelection {
  return {
    revision, profile_id: profileId, profile_source: 'session',
    model: 'model-a', provider_id: 'provider-a', model_source: 'agent_profile',
    reasoning_effort: 'high', reasoning_effort_source: 'agent_profile',
    fast_mode: null, fast_mode_source: 'provider_default',
  };
}

let streamRevision = 0;
/** Publish the conversation summary and turn state the sync stream carries. */
function stream(
  sessionId: string,
  pinnedProfile: string | null,
  options: { active?: boolean; conversationId?: string; lastItemId?: string } = {},
): void {
  const scope = conversationTimelineScope('conversation-one');
  streamRevision += 1;
  const { controller, release } = acquireTimeline(scope);
  controller.store.replaceFromSnapshot({
    schema_version: 2, projection_version: 'test', scope, cursor: `cursor:${streamRevision}`, server_time: '',
    conversation: {
      conversation_id: options.conversationId ?? 'conversation-one', agent_id: 'engineer', status: 'active',
      active_session_id: sessionId, agent_profile_id: pinnedProfile,
    },
    timeline: {
      items: options.lastItemId ? [{
        id: options.lastItemId, kind: 'message', role: 'assistant', message_id: options.lastItemId, content: 'Done',
        sort_key: '0001', source_refs: [], stable: true, status: 'complete', attachments: [], partial: false,
      }] : [],
      has_more_before: false, before_cursor: null,
    },
    state: { state_version: 1, active_turn: {}, pending: {}, active_session: {}, capabilities: [] },
    queue: { messages: [], queued_count: 0 },
    runtime: {
      runtime_epoch: 'profile-epoch', runtime_revision: streamRevision, generated_at: '',
      has_active_turn: options.active === true, volatile_items: [],
    },
  } as unknown as ChatSnapshot);
  release();
}

describe('SurfaceConversation profile switcher', () => {
  let sessions: Record<string, RuntimeSelection>;
  beforeAll(() => {
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  });
  beforeEach(loginFixtureAccount);
  beforeEach(() => {
    sessions = {};
    mocks.backgroundWork.mockReset().mockResolvedValue({ background_work_changed: false });
    mocks.intarisDetail.mockReset().mockImplementation(async (sid: string) => ({ runtime_selection: sessions[sid] }));
  });
  afterEach(async () => {
    cleanup();
    clearTimelineMemory();
    await auth.clear();
  });

  // A dashboard window mounts the chat with no conversation from its host.
  it('shows the profile of the active session without host conversation data', async () => {
    // The conversation pin still holds the startup profile; the session runs on architect.
    sessions['sess-1'] = runtime('architect', 3);
    stream('sess-1', 'developer-senior');
    render(SurfaceConversation, { conversationId: 'conversation-one', agent });
    await waitFor(() => expect(screen.getByTitle('Profile: architect')).toBeInTheDocument());
  });

  it('ignores a summary streamed for another conversation', async () => {
    stream('sess-other', 'architect', { conversationId: 'conversation-other' });
    render(SurfaceConversation, { conversationId: 'conversation-one', agent });
    await Promise.resolve();
    expect(mocks.intarisDetail).not.toHaveBeenCalled();
    expect(screen.getByTitle('Profile: developer · Default')).toBeInTheDocument();
  });

  it('follows a session rotation to the profile the new session runs on', async () => {
    sessions['sess-1'] = runtime('developer-senior', 1);
    sessions['sess-2'] = runtime('architect', 4);
    stream('sess-1', 'developer-senior');
    render(SurfaceConversation, { conversationId: 'conversation-one', agent });
    await waitFor(() => expect(screen.getByTitle('Profile: developer-senior')).toBeInTheDocument());
    stream('sess-2', 'developer-senior');
    await waitFor(() => expect(screen.getByTitle('Profile: architect')).toBeInTheDocument());
  });

  it('reads the runtime once per session revision for every mounted view', async () => {
    sessions['sess-1'] = runtime('developer-senior', 1);
    sessions['sess-2'] = runtime('architect', 4);
    stream('sess-1', 'developer-senior');
    for (let mount = 0; mount < 3; mount += 1) render(SurfaceConversation, { conversationId: 'conversation-one', agent });
    await waitFor(() => expect(screen.getAllByTitle('Profile: developer-senior')).toHaveLength(3));
    expect(mocks.intarisDetail).toHaveBeenCalledOnce();
    stream('sess-2', 'developer-senior');
    await waitFor(() => expect(screen.getAllByTitle('Profile: architect')).toHaveLength(3));
    expect(mocks.intarisDetail.mock.calls.map(([sessionId]) => sessionId)).toEqual(['sess-1', 'sess-2']);
  });

  it('does not let a late read of a rotated-away session replace the new session', async () => {
    let releaseOld!: () => void;
    sessions['sess-2'] = runtime('architect', 4);
    mocks.intarisDetail.mockImplementation(async (sid: string) => {
      if (sid === 'sess-1') await new Promise<void>((resolve) => { releaseOld = resolve; });
      return { runtime_selection: sessions[sid] ?? runtime('developer-senior', 9) };
    });
    stream('sess-1', 'developer-senior');
    render(SurfaceConversation, { conversationId: 'conversation-one', agent });
    await waitFor(() => expect(releaseOld).toBeTypeOf('function'));
    stream('sess-2', 'developer-senior');
    await waitFor(() => expect(screen.getByTitle('Profile: architect')).toBeInTheDocument());
    releaseOld();
    await Promise.resolve();
    expect(screen.getByTitle('Profile: architect')).toBeInTheDocument();
  });

  it('follows an agent profile switch inside the same session once the turn ends', async () => {
    sessions['sess-1'] = runtime('developer-senior', 1);
    stream('sess-1', 'developer-senior');
    render(SurfaceConversation, { conversationId: 'conversation-one', agent });
    await waitFor(() => expect(screen.getByTitle('Profile: developer-senior')).toBeInTheDocument());
    stream('sess-1', 'developer-senior', { active: true });
    sessions['sess-1'] = runtime('architect', 2);
    stream('sess-1', 'architect', { active: true });
    await Promise.resolve();
    expect(mocks.intarisDetail).toHaveBeenCalledOnce();
    stream('sess-1', 'architect');
    await waitFor(() => expect(screen.getByTitle('Profile: architect')).toBeInTheDocument());
  });

  it('follows a profile switch made in a turn this window never saw running', async () => {
    sessions['sess-1'] = runtime('developer-senior', 1);
    stream('sess-1', 'developer-senior', { lastItemId: 'reply-1' });
    for (let mount = 0; mount < 3; mount += 1) render(SurfaceConversation, { conversationId: 'conversation-one', agent });
    await waitFor(() => expect(screen.getAllByTitle('Profile: developer-senior')).toHaveLength(3));
    // The turn started and settled between two syncs: idle before, idle after, new history.
    sessions['sess-1'] = runtime('architect', 2);
    stream('sess-1', 'developer-senior', { lastItemId: 'reply-2' });
    await waitFor(() => expect(screen.getAllByTitle('Profile: architect')).toHaveLength(3));
    expect(mocks.intarisDetail).toHaveBeenCalledTimes(2);
  });

  it('follows a profile switch made in a turn that finished by updating its newest row in place', async () => {
    sessions['sess-1'] = runtime('developer-senior', 1);
    stream('sess-1', 'developer-senior', { lastItemId: 'reply-1' });
    render(SurfaceConversation, { conversationId: 'conversation-one', agent });
    await waitFor(() => expect(screen.getByTitle('Profile: developer-senior')).toBeInTheDocument());
    stream('sess-1', 'developer-senior', { lastItemId: 'reply-1', active: true });
    flushSync();
    sessions['sess-1'] = runtime('architect', 2);
    // Same session, pin and newest row id: only the finished turn tells it apart.
    stream('sess-1', 'developer-senior', { lastItemId: 'reply-1' });
    await waitFor(() => expect(screen.getByTitle('Profile: architect')).toBeInTheDocument());
    expect(mocks.intarisDetail).toHaveBeenCalledTimes(2);
  });

  it('labels the agent default as Default and any other profile plainly', async () => {
    sessions['sess-1'] = runtime('developer', 1);
    stream('sess-1', null);
    render(SurfaceConversation, { conversationId: 'conversation-one', agent });
    await waitFor(() => expect(screen.getByTitle('Profile: developer · Default')).toBeInTheDocument());
    sessions['sess-1'] = runtime('architect', 2);
    stream('sess-1', 'architect');
    await waitFor(() => expect(screen.getByTitle('Profile: architect')).toBeInTheDocument());
  });
});
