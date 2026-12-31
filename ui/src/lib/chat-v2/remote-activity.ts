import type { RemoteTurnActivity } from '$lib/chat-v2/types';

/** The fixed words of `TOOL_WORDS` in `cognis/core/a2a/messages.py`, as a person reads them. */
const WORK: Record<string, string> = {
  'date and time': 'Checking the date and time',
  'web search': 'Searching the web',
  'web page': 'Reading a web page',
  document: 'Writing a document',
  attachment: 'Attaching a file',
};

/** Say what an agent of another instance does, or nothing while it only thinks or writes. */
export function remoteActivityLabel(activity?: RemoteTurnActivity | null): string | null {
  if (!activity) return null;
  if (activity.waits_for_owner) return 'Waiting for the owner of the agent';
  const work = activity.working_on.map((word) => WORK[word] ?? 'Using a tool');
  return work.length ? [...new Set(work)].join(' · ') : null;
}
