import { describe, expect, it } from 'vitest';
import {
  entityActivityState,
  workspaceConversationForWindow,
  workspaceWindowActivityState,
  workspaceWindowStatusLabel,
  workspaceWindowTitle,
} from './workspace-activity';
import type { WorkspaceWindowState } from './workspace';
import type { BackgroundWorkItem, Conversation } from '$lib/types/api';

describe('workspace window status label', () => {
  it.each([
    ['deliverable', 'buffered', null],
    ['artifact', 'attached', null],
    ['task', 'waiting_for_input', 'Waiting for input'],
    ['conversation', null, null],
  ] as const)('%s with %s shows %s', (kind, status, expected) => {
    expect(workspaceWindowStatusLabel({ kind, status })).toBe(expected);
  });
});

describe('workspace activity states', () => {
  it.each([
    ['running', { active: true, attention: false, error: false }],
    ['ready', { active: true, attention: false, error: false }],
    ['paused', { active: false, attention: true, error: false }],
    ['failed', { active: false, attention: false, error: true }],
    ['completed', { active: false, attention: false, error: false }],
    ['enabled', { active: false, attention: false, error: false }],
  ])('maps %s without treating enabled schedules as running', (status, expected) => {
    expect(entityActivityState(status)).toMatchObject(expected);
  });

  it('surfaces unread conversation activity only while minimized', () => {
    const window = {
      kind: 'conversation',
      entityId: 'conversation-1',
      minimized: false,
    } as WorkspaceWindowState;
    const conversation = {
      conversation_id: 'conversation-1',
      has_unread: true,
      has_active_turn: false,
      pending_notification_types: [],
      context: {},
    } as unknown as Conversation;
    expect(workspaceWindowActivityState(window, conversation).unread).toBe(false);
    expect(workspaceWindowActivityState({ ...window, minimized: true }, conversation).unread).toBe(true);
  });

  it('shows the background-work ring for a chat window whose workers are running, and drops it when they stop', () => {
    const window = { kind: 'conversation', entityId: 'conversation-1', minimized: true } as WorkspaceWindowState;
    const conversation = {
      conversation_id: 'conversation-1', has_unread: false, has_active_turn: false, pending_notification_types: [], context: {},
    } as unknown as Conversation;
    const worker = (status: string, controller = 'conversation-1') => ({
      kind: 'managed_conversation', work_id: 'w1', controller_conversation_id: controller, status,
    }) as unknown as BackgroundWorkItem;

    expect(workspaceWindowActivityState(window, conversation, [worker('running')])).toMatchObject({ background: true, active: false });
    expect(workspaceWindowActivityState(window, conversation, [worker('completed')]).background).toBe(false);
    expect(workspaceWindowActivityState(window, conversation, [worker('running', 'another-chat')]).background).toBe(false);
    // A running turn takes the ring over, like in the chat list.
    expect(workspaceWindowActivityState(window, { ...conversation, has_active_turn: true } as Conversation, [worker('running')]))
      .toMatchObject({ active: true, background: false });
  });

  it('still shows the worker ring for a chat whose summary is not loaded, by the chat id', () => {
    const chat = { kind: 'conversation', entityId: 'conversation-1', minimized: true } as WorkspaceWindowState;
    const agent = { kind: 'agent', entityId: 'agent-1', resolvedConversationId: 'conversation-1', minimized: true } as WorkspaceWindowState;
    const worker = {
      kind: 'managed_conversation', work_id: 'w1', controller_conversation_id: 'conversation-1', status: 'running',
    } as unknown as BackgroundWorkItem;

    expect(workspaceWindowActivityState(chat, null, [worker]).background).toBe(true);
    expect(workspaceWindowActivityState(agent, null, [worker]).background).toBe(true);
    expect(workspaceWindowActivityState(chat, null, []).background).toBe(false);
    expect(workspaceWindowActivityState({ ...chat, entityId: 'other' } as WorkspaceWindowState, null, [worker]).background).toBe(false);
  });

  it('uses canonical resolved-conversation metadata for minimized agent windows', () => {
    const window = {
      kind: 'agent',
      entityId: 'agent-1',
      resolvedConversationId: 'conversation-1',
      title: 'Agent title',
      minimized: true,
    } as WorkspaceWindowState;
    const conversation = {
      conversation_id: 'conversation-1',
      title: 'Canonical conversation title',
      has_unread: true,
      has_active_turn: true,
      pending_notification_types: ['question'],
      context: {},
    } as unknown as Conversation;

    expect(workspaceConversationForWindow(window, [conversation])).toBe(conversation);
    expect(workspaceWindowTitle(window, conversation)).toBe('Canonical conversation title');
    expect(workspaceWindowActivityState(window, conversation)).toMatchObject({
      active: true,
      attention: false,
      unread: true,
      label: 'Control chat is working · Unread control chat activity',
    });
  });
});
