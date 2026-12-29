/**
 * Asking an agent to fix something that did not go through (a document action, a schedule): one tap
 * sends a prefilled request to the agent's conversation; "Discuss" opens that conversation as a mini chat.
 * The server decides who sends (the document owner) and reports how far the request got.
 */
import { request } from '$lib/feedback/transport';

import type { DashboardIssue } from '$lib/types/api';

export type AgentFixState = NonNullable<DashboardIssue['agent_fix']>;

/** `GET|POST /api/v1/deliverables/{id}/action-runs/{run}/fix` (`ActionFix`). */
export interface ActionFix {
  state: AgentFixState;
  can_send: boolean;
  agent_name?: string | null;
  conversation_id: string | null;
  turn_id: string | null;
  thread_id: string | null;
}

/** `GET|POST /api/v1/tasks/{id}/fix` (`TaskAgentFix`): a failed background task's agent. */
export interface TaskAgentFix {
  agent_id: string;
  agent_name: string;
  conversation_id: string | null;
  state: AgentFixState;
}

/** The failed background task a notification tells about (`task.failed`, linking the task), if any. */
export function failedTaskOfNotification(item: { kind: string; href: string }): string | null {
  const match = item.kind === 'task.failed' ? /^\/tasks\/([^/?#]+)$/.exec(item.href) : null;
  return match ? decodeURIComponent(match[1]) : null;
}

export function fixRequestText(czech: boolean): string {
  return czech ? 'Tohle nefunguje, oprav to prosím.' : "This doesn't work, please fix it.";
}

/** The one line that says how far the request got; empty before anything was sent. */
export function agentFixLine(state: AgentFixState, agent: string, czech: boolean): string {
  switch (state) {
    case 'working': return czech ? `${agent} to řeší` : `${agent} is on it`;
    case 'replied': return czech ? `${agent} odpověděl` : `${agent} replied`;
    case 'waiting': return czech ? 'Čeká na tebe' : 'Waiting for you';
    case 'awaiting_owner': return czech ? 'Čeká na posouzení vlastníkem' : 'Awaiting owner review';
    case 'failed': return czech ? `Nepodařilo se předat (${agent})` : `Couldn't reach ${agent}`;
    default: return '';
  }
}

export function actionFixPath(deliverableId: string, runId: string): string {
  return `/api/v1/deliverables/${encodeURIComponent(deliverableId)}/action-runs/${encodeURIComponent(runId)}/fix`;
}

export function loadActionFix(deliverableId: string, runId: string): Promise<ActionFix> {
  return request<ActionFix>(actionFixPath(deliverableId, runId));
}

export function sendActionFix(deliverableId: string, runId: string, body: string): Promise<ActionFix> {
  return request<ActionFix>(actionFixPath(deliverableId, runId), { method: 'POST', body: JSON.stringify({ body }) });
}

export function loadTaskFix(taskId: string): Promise<TaskAgentFix> {
  return request<TaskAgentFix>(`/api/v1/tasks/${encodeURIComponent(taskId)}/fix`);
}

export function sendTaskFix(taskId: string, body: string): Promise<TaskAgentFix> {
  return request<TaskAgentFix>(`/api/v1/tasks/${encodeURIComponent(taskId)}/fix`, {
    method: 'POST', body: JSON.stringify({ body }),
  });
}
