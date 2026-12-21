import { formatLabel } from '$lib/library';
import type { LinkPreviewItem, LinkPreviewObjectKind } from '$lib/types/api';

const objectKindLabels: Record<LinkPreviewObjectKind, string> = {
  conversation: 'Conversation', managed_conversation: 'Conversation', session: 'Session', task: 'Task',
  schedule: 'Schedule', project: 'Project', step_run: 'Step', workflow: 'Workflow', draft: 'Draft',
};

function stateWord(status: string): string {
  const word = status === 'waiting_controller' ? 'waiting' : status.replace(/_/g, ' ');
  return word.charAt(0).toUpperCase() + word.slice(1);
}

/** The time of day a schedule next runs, in the schedule's own time zone, as its cron reads. */
function runTime(at: string, timeZone: string | null): string {
  return new Date(at).toLocaleTimeString(undefined, {
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: timeZone ?? undefined,
  });
}

/**
 * The short second part of a bare-ID chip: what the object is and its state, e.g. "Rich document",
 * "Running · LaForge", "Task · Failed", "Schedule · 08:00".
 */
export function referenceDetail(item: LinkPreviewItem): string {
  if (item.app) return 'App';
  if (item.document) return formatLabel(item.document.format);
  const found = item.object;
  if (!found) return '';
  const parts: string[] = [];
  if (found.kind === 'managed_conversation' || found.kind === 'conversation' || found.kind === 'session') {
    parts.push(found.status ? stateWord(found.status) : objectKindLabels[found.kind]);
    // An agent's main chat is already titled with the agent's name.
    if (found.agent && !found.agent_main_chat) parts.push(found.agent.name);
  } else {
    parts.push(objectKindLabels[found.kind]);
    if (found.kind === 'schedule' && found.next_run_at) parts.push(runTime(found.next_run_at, found.timezone));
    else if (found.status) parts.push(stateWord(found.status));
  }
  return parts.join(' · ');
}
