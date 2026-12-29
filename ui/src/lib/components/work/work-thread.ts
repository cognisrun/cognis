/**
 * The exchange of a piece of board work in its conversation: what the person asked after the
 * first answer, and the answers to it. The first message is the brief the board wrote: only the
 * person's own words in it belong to the thread.
 */
import type { TimelineItem } from '$lib/chat-v2/types';
import { workRequestText } from './work-item-view';

export interface ThreadMessage { id: string; role: 'user' | 'assistant'; content: string }
export interface WorkThread {
  /** Everything before the latest question, oldest first (collapsed under "N earlier"). */
  earlier: ThreadMessage[];
  /** The latest question the person asked, once there is one. */
  question: ThreadMessage | null;
}

export function workThread(items: readonly TimelineItem[]): WorkThread {
  const said: ThreadMessage[] = [];
  const finalOfTurn = new Map<string, number>();
  for (const item of items) {
    if (item.kind !== 'message' || (item.role !== 'user' && item.role !== 'assistant')) continue;
    if (item.notice_id || !item.content.trim()) continue;
    // An agent's talk between tool calls is not its answer: the turn's last message is.
    if (item.role === 'assistant' && item.turn_id) {
      const earlier = finalOfTurn.get(item.turn_id);
      if (earlier !== undefined) said[earlier] = { id: item.id, role: 'assistant', content: item.content };
      else { finalOfTurn.set(item.turn_id, said.length); said.push({ id: item.id, role: 'assistant', content: item.content }); }
      continue;
    }
    said.push({ id: item.id, role: item.role, content: item.content });
  }
  const asked = said[0]?.role === 'user' ? workRequestText(said[0].content) : null;
  const spoken = said[0]?.role === 'user' ? [...(asked ? [{ ...said[0], content: asked }] : []), ...said.slice(1)] : said;
  const last = spoken.map((message) => message.role).lastIndexOf('user');
  if (last < 0) return { earlier: [], question: null };
  return { earlier: spoken.slice(0, last), question: spoken[last] };
}
