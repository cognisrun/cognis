import { SvelteMap } from 'svelte/reactivity';

import { request } from '$lib/chat-v2/api';
import type { TimelineScope } from '$lib/chat-v2/types';
import { documentCoordination } from '$lib/document-coordination';
import { normalizedToolName } from '$lib/tool-call-header';
import type { ToolCallTimelineItem } from '$lib/timeline-render-model';

/**
 * Generated one-line descriptions of shell calls the model left without one. Every view of a call
 * (chat, Work, sub-sessions, task steps) reads them here; the call itself never changes.
 */
type Scope = Pick<TimelineScope, 'conversation_id' | 'session_id' | 'step_run_id'>;

const PATH = '/api/v1/command-descriptions';
/** Conversation behind each opened scope; null where the caller may not describe commands. */
const conversations = new SvelteMap<string, string | null>();
const descriptions = new SvelteMap<string, string>();
const requested = new Set<string>();
let observing = false;

function query(scope: Scope): Record<string, string> | null {
  if (scope.conversation_id) return { conversation_id: scope.conversation_id };
  if (scope.session_id) return { session_id: scope.session_id };
  if (scope.step_run_id) return { step_run_id: scope.step_run_id };
  return null;
}
const scopeKey = (params: Record<string, string>) => new URLSearchParams(params).toString();
const callKey = (conversationId: string, callId: string) => `${conversationId}\n${callId}`;

function commandOf(item: ToolCallTimelineItem): string {
  return /bash|shell/.test(normalizedToolName(item)) && typeof item.arguments?.command === 'string'
    ? item.arguments.command.trim() : '';
}

/** A shell call whose model wrote no description. */
export function lacksDescription(item: ToolCallTimelineItem): boolean {
  const description = item.arguments?.description;
  return commandOf(item) !== '' && !(typeof description === 'string' && description.trim());
}

function conversationOf(scope: Scope | undefined): string | null {
  const params = scope && query(scope);
  return params ? conversations.get(scopeKey(params)) ?? null : null;
}

/** The call as its views show it: with the generated description where the model wrote none. */
export function withDescription(item: ToolCallTimelineItem, scope: Scope | undefined): ToolCallTimelineItem {
  if (!lacksDescription(item)) return item;
  const conversationId = conversationOf(scope);
  const description = conversationId ? descriptions.get(callKey(conversationId, item.callId)) : undefined;
  return description ? { ...item, arguments: { ...item.arguments, description } } : item;
}

export function canDescribe(item: ToolCallTimelineItem, scope: Scope | undefined): boolean {
  return lacksDescription(item) && conversationOf(scope) !== null;
}

/** Read what was generated in this scope before; one request however many calls ask. */
export async function loadDescriptions(scope: Scope): Promise<void> {
  const params = query(scope);
  if (!params) return;
  const key = scopeKey(params);
  if (requested.has(key)) return;
  if (!observing) {
    observing = true;
    documentCoordination().onInvalidated(() => {
      requested.clear(); conversations.clear(); descriptions.clear();
    });
  }
  requested.add(key);
  try {
    const found = await request<{ conversation_id: string; descriptions: Record<string, string> }>(`${PATH}?${key}`);
    for (const [callId, description] of Object.entries(found.descriptions)) {
      descriptions.set(callKey(found.conversation_id, callId), description);
    }
    conversations.set(key, found.conversation_id);
  } catch (error) {
    // Somebody else's conversation stays without the control; anything else is read again by the next call shown.
    if ((error as { status?: number }).status !== 404) requested.delete(key);
  }
}

/** Generate the description of one call; every view of it shows the result. */
export async function describeCommand(item: ToolCallTimelineItem, scope: Scope): Promise<void> {
  const params = query(scope), conversationId = conversationOf(scope);
  if (!params || !conversationId) return;
  const result = await request<{ call_id: string; description: string }>(PATH, {
    method: 'POST',
    // The start of a very long command says enough.
    body: JSON.stringify({ ...params, call_id: item.callId, command: commandOf(item).slice(0, 20_000) }),
  });
  descriptions.set(callKey(conversationId, item.callId), result.description);
}
