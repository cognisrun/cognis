import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { attachmentUploads, toServerAttachment } from '$lib/chat-v2/attachment-uploads';
import QuickChat from '$lib/components/chat/QuickChat.svelte';
import type { HandoffTimelineItem } from '$lib/chat-v2/types';
import { closeQuickChat, openQuickChat, quickChatRequest } from './quick-chat';
import { handoffChat, recordingChat, setupChat } from './quick-chat-entries';

const mocks = vi.hoisted(() => ({
  create: vi.fn(), linkHandoff: vi.fn(), listAgents: vi.fn(), listProjects: vi.fn(), goto: vi.fn(),
  outboxPut: vi.fn(), writeComposite: vi.fn(),
}));
vi.mock('$app/navigation', () => ({ goto: mocks.goto }));
vi.mock('$lib/api/client', () => ({
  api: {
    agents: { listAll: mocks.listAgents },
    projects: { list: mocks.listProjects },
    conversations: { create: mocks.create, linkHandoff: mocks.linkHandoff, routeAgent: vi.fn() },
  },
}));
vi.mock('$lib/chat-v2/outbox', () => ({
  createIndexedDbChatV2Outbox: () => ({ get: async () => undefined, put: mocks.outboxPut, isDurable: () => true }),
}));
vi.mock('$lib/offline/document-drafts', () => ({
  DocumentDrafts: class { writeComposite = mocks.writeComposite; },
}));

const agent = (id: string, name: string) => ({
  agent_id: id, name, display_name: name, agent_type: 'primary', status: 'active', is_contact_only: false,
  shared_via_project_ids: [], agent_profiles: {}, default_agent_profile_id: null,
});

// What the conversation create request carried before the quick composer replaced the New chat dialog.
const createdFor = (agentId: string, profileId: string | null, projectId: string | null) => ({
  agent_id: agentId, agent_profile_id: profileId, agent_profile_mode: null, project_id: projectId,
  context: { type: 'web', ref: null, platform_data: {}, memory_labels: {} },
});

const RECORDING_REF = {
  artifact_id: 'art_rec', kind: 'recording', mime_type: 'application/vnd.cognis.recording+json',
  filename: 'Weekly sync', size_bytes: 2048,
};

async function mountOpened(): Promise<void> {
  const request = get(quickChatRequest)!;
  render(QuickChat, { request, onClose: closeQuickChat });
  // The agents are loaded when the agent chip names one.
  await screen.findByTestId('quick-chat-agent-name');
}

async function type(text: string): Promise<void> {
  await fireEvent.input(screen.getByTestId('quick-chat-input'), { target: { value: text } });
}

async function start(): Promise<void> {
  const send = screen.getByTestId('quick-chat-send');
  await waitFor(() => expect(send).toBeEnabled());
  await fireEvent.click(send);
  await waitFor(() => expect(mocks.goto).toHaveBeenCalledWith('/chat/conv_new'));
}

beforeEach(() => {
  vi.clearAllMocks();
  // Already uploaded files need no IndexedDB or Web Locks scope, which happy-dom lacks.
  vi.spyOn(attachmentUploads, 'resolve').mockImplementation(async (ref) => toServerAttachment(ref));
  mocks.listAgents.mockResolvedValue([agent('atlas', 'Atlas'), agent('brook', 'Brook')]);
  mocks.listProjects.mockResolvedValue([]);
  mocks.create.mockResolvedValue({ conversation_id: 'conv_new' });
  mocks.linkHandoff.mockResolvedValue({ ok: true });
  mocks.writeComposite.mockResolvedValue({});
});
afterEach(() => { cleanup(); closeQuickChat(); });

describe('recording → new conversation', () => {
  const recording = { recording_id: 'art_rec', title: 'Weekly sync' };

  it('creates the chat outside a project and sends the message with the recording attached', async () => {
    openQuickChat(recordingChat(recording, 2048));
    await mountOpened();
    await type('List the decisions');
    await start();

    expect(mocks.create).toHaveBeenCalledExactlyOnceWith(createdFor('atlas', null, null));
    expect(mocks.outboxPut).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      conversation_id: 'conv_new', content: 'List the decisions', attachments: [RECORDING_REF], chat_mode: null, status: 'pending',
    }));
    expect(mocks.writeComposite).not.toHaveBeenCalled();
  });

  it('opens the chat with the recording as an unsent draft when there is no message', async () => {
    openQuickChat(recordingChat(recording, 2048));
    await mountOpened();
    await start();

    expect(mocks.create).toHaveBeenCalledExactlyOnceWith(createdFor('atlas', null, null));
    expect(mocks.writeComposite).toHaveBeenCalledExactlyOnceWith('cognis-chat-draft:conv_new', {
      input_revision: expect.any(String), text: '', attachments: [RECORDING_REF], chat_mode: null,
    });
    expect(mocks.outboxPut).not.toHaveBeenCalled();
  });
});

describe('continue a package setup with an agent', () => {
  it('starts in the setup project with one of the person’s agents that work in it, and sends the brief', async () => {
    mocks.listAgents.mockResolvedValue([agent('atlas', 'Atlas'), agent('brook', 'Brook'), agent('cedar', 'Cedar')]);
    openQuickChat(setupChat('  Help me finish the setup.\n', {
      project_id: 'proj_a',
      agents: [{ agent_id: 'atlas', is_owned_by_caller: true }, { agent_id: 'brook', is_owned_by_caller: true }, { agent_id: 'cedar', is_owned_by_caller: false }],
    }));
    await mountOpened();
    await fireEvent.click(screen.getByTestId('quick-chat-agent'));
    expect(screen.getByTestId('quick-chat-agent-picker')).toHaveTextContent('Brook');
    expect(screen.getByTestId('quick-chat-agent-picker')).not.toHaveTextContent('Cedar');
    await fireEvent.click(screen.getByTestId('quick-chat-agent'));
    await start();

    expect(mocks.create).toHaveBeenCalledExactlyOnceWith(createdFor('atlas', null, 'proj_a'));
    expect(mocks.outboxPut).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      conversation_id: 'conv_new', content: 'Help me finish the setup.', attachments: [], chat_mode: null,
    }));
  });
});

describe('handoff → new conversation', () => {
  const item = {
    kind: 'handoff', id: 'handoff-1', sort_key: '1', text: 'Handoff summary', focus: '', source_session_id: 'sess-new', source_seq: 7,
    source_refs: [
      { store: 'intaris', session_id: 'sess-old', seq: 3 },
      { store: 'intaris', session_id: 'sess-new', seq: 7 },
      { store: 'cognis', session_id: 'sess-other', seq: 9 },
    ],
  } as unknown as HandoffTimelineItem;
  const source = { conversation_id: 'conv_old', agent_id: 'atlas', project_id: 'proj_home', agent_profile_id: 'developer' };

  it('keeps the source agent, project and profile, saves the handoff as an unsent draft and links the cards', async () => {
    const onLinked = vi.fn();
    openQuickChat(handoffChat(item, source, 'ignored-active-profile', onLinked)!);
    await mountOpened();
    await start();

    expect(mocks.create).toHaveBeenCalledExactlyOnceWith(createdFor('atlas', 'developer', 'proj_home'));
    expect(mocks.writeComposite).toHaveBeenCalledExactlyOnceWith('cognis-chat-draft:conv_new', {
      input_revision: expect.any(String), text: 'Handoff summary', attachments: [], chat_mode: null,
    });
    expect(mocks.outboxPut).not.toHaveBeenCalled();
    expect(mocks.linkHandoff).toHaveBeenCalledExactlyOnceWith('conv_old', {
      source_session_id: 'sess-new', source_event_seq: 7, recipient_conversation_id: 'conv_new',
    });
    expect(onLinked).toHaveBeenCalledOnce();
  });

  it('does not open without an Intaris source to link', () => {
    expect(handoffChat({ ...item, source_refs: [] }, source, null)).toBeNull();
  });

  it('can hand off to another agent, which starts from its own default profile', async () => {
    openQuickChat(handoffChat(item, source, null)!);
    await mountOpened();
    // happy-dom still dispatches clicks to a disabled button, so check what a browser would block.
    expect(screen.getByTestId('quick-chat-agent')).toBeEnabled();
    await fireEvent.click(screen.getByTestId('quick-chat-agent'));
    const brook = screen.getByTestId('quick-chat-agent-picker').querySelector('[data-agent-id="brook"]');
    await fireEvent.click(brook!);
    await start();

    expect(mocks.create).toHaveBeenCalledExactlyOnceWith(createdFor('brook', null, 'proj_home'));
    expect(mocks.writeComposite).toHaveBeenCalledExactlyOnceWith('cognis-chat-draft:conv_new', {
      input_revision: expect.any(String), text: 'Handoff summary', attachments: [], chat_mode: null,
    });
    expect(mocks.linkHandoff).toHaveBeenCalledExactlyOnceWith('conv_old', {
      source_session_id: 'sess-new', source_event_seq: 7, recipient_conversation_id: 'conv_new',
    });
  });
});
