import {
  conversationTimelineScope,
  sessionTimelineScope,
  type TimelineScope,
  type WorkstreamRef,
} from '$lib/chat-v2/types';
import type { BackgroundWorkItem } from '$lib/types/api';

export type ChildView =
  | { kind: 'delegate'; conversationId: string; sessionId: string; controllerRootConversationId: string; nodeKey: string }
  | { kind: 'managed'; conversationId: string; sessionId: string; controllerRootConversationId: string; nodeKey: string };

export function childViewForWorkstream(node: WorkstreamRef, controllerRootId: string): ChildView {
  return node.kind === 'managed' && Boolean(node.conversation_id || node.link_id) && node.conversation_id
    ? { kind: 'managed', conversationId: node.conversation_id, sessionId: node.session_id, controllerRootConversationId: controllerRootId, nodeKey: node.key }
    : {
        kind: 'delegate',
        conversationId: node.conversation_id ?? controllerRootId,
        sessionId: node.session_id,
        controllerRootConversationId: controllerRootId,
        nodeKey: node.key,
      };
}

export function childViewScope(view: ChildView): TimelineScope {
  return view.kind === 'managed'
    ? conversationTimelineScope(view.conversationId)
    : sessionTimelineScope(view.sessionId, view.conversationId);
}

export async function resolveChildWorkstreamIdentity(
  node: WorkstreamRef,
  loadIdentity: (sessionId: string) => Promise<WorkstreamRef | null>,
): Promise<WorkstreamRef | null> {
  if (node.conversation_id) return node;
  const identity = await loadIdentity(node.session_id);
  if (!identity?.conversation_id || identity.session_id !== node.session_id) return null;
  // Keep navigation topology while replacing guessed ownership and presentation.
  return { ...node, ...identity, key: node.key, root_key: node.root_key, parent_key: node.parent_key };
}

export function fallbackWorkstream(
  sessionId: string,
  controllerRootId: string,
  work: BackgroundWorkItem[] = [],
): WorkstreamRef {
  const item = work.find((candidate) => (
    candidate.session_id === sessionId
    || (candidate.kind === 'managed_conversation' && candidate.work_id === sessionId)
  ));
  const managedConversationId = item?.kind === 'managed_conversation'
    ? item.target_conversation_id ?? null
    : null;
  const key = `fallback:${sessionId}`;
  return {
    key,
    root_key: `conversation:${controllerRootId}`,
    parent_key: `conversation:${controllerRootId}`,
    kind: managedConversationId ? 'managed' : 'delegate',
    edge_kind: managedConversationId ? 'managed_conversation' : 'delegate',
    ordinal: 0,
    conversation_id: managedConversationId,
    session_id: item?.session_id ?? sessionId,
    event_store_session_id: item?.session_id ?? sessionId,
    title: item?.title ?? 'Child session',
    agent_id: item?.agent_id ?? 'unknown',
    agent_profile_id: item?.agent_profile_id ?? null,
    status: item?.status ?? 'unknown',
    current: true,
    superseded: false,
    activity_state: item && ['running', 'queued', 'active'].includes(item.status) ? 'ongoing' : null,
  };
}

export function eventNeedsTreeRefresh(event: { type: string } & Record<string, unknown>): boolean {
  if (event.type === 'work_invalidated' || event.type.startsWith('delegation_')) return true;
  if (event.type !== 'chat_v2_frame') return false;
  const serialized = JSON.stringify(event);
  return serialized.includes('"tool_name":"delegate"')
    || serialized.includes('"tool_name":"agent_conversation_create"');
}
