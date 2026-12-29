/**
 * Opens a work item as a mini chat at the place it shows (a board row): its conversation, or a
 * task's newest step conversation. Work without one opens as the card's Open does.
 */
import { goto } from '$app/navigation';
import { api } from '$lib/api/client';
import { openMiniChat } from '$lib/chat/mini-chat';
import type { WorkItem } from '$lib/types/api';
import { openWorkInWorkspace, workOpenTarget } from './work-opener';

export interface WorkChatLabel {
  /** "<verb> · <agent>" */
  title: string;
  /** "<system> · <key> · <title>" */
  context: string;
}

/** The context line of work about an external item; empty without one. */
export function workContextLine(item: Pick<WorkItem, 'external'>): string {
  const external = item.external;
  if (!external) return '';
  return [external.system, external.key, external.title].filter(Boolean).join(' · ');
}

/** The conversation a task's newest step ran in; null before a step has one. */
async function taskConversation(taskId: string): Promise<string | null> {
  const steps = await api.tasks.steps(taskId);
  const latest = steps
    .filter((step) => step.conversation_id)
    .sort((a, b) => (b.started_at ?? '').localeCompare(a.started_at ?? ''))[0];
  return latest?.conversation_id ?? null;
}

function fallback(item: WorkItem) {
  if (!openWorkInWorkspace(item.open_url)) void goto(item.open_url);
}

export async function openWorkMiniChat(item: WorkItem, anchor: HTMLElement, label: WorkChatLabel): Promise<void> {
  const target = workOpenTarget(item.open_url);
  if (!target) { fallback(item); return; }
  const conversationId = target.kind === 'conversation' ? target.id : await taskConversation(target.id).catch(() => null);
  if (!conversationId) { fallback(item); return; }
  // The board's own conversations take the owner's messages through the item.
  const sends = item.kind === 'conversation' && item.origin?.type !== 'chat';
  openMiniChat({
    href: `/chat/${encodeURIComponent(conversationId)}`,
    anchor: {
      rects: () => (anchor.isConnected ? [anchor.getBoundingClientRect()] : []),
      focus: () => (anchor.isConnected ? anchor : null),
      layer: () => anchor.closest<HTMLElement>('[role="dialog"][aria-modal="true"]'),
    },
    title: label.title,
    context: label.context,
    ...(sends ? { workItemId: item.id } : {}),
  });
}
