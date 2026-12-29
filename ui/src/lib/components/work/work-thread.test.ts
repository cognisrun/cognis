import { describe, expect, it } from 'vitest';
import type { TimelineItem } from '$lib/chat-v2/types';
import { workThread } from './work-thread';

let counter = 0;
const message = (role: 'user' | 'assistant', content: string, turn: string | null = null): TimelineItem => ({
  id: `m${++counter}`, kind: 'message', role, content, message_id: `m${counter}`, turn_id: turn,
  sort_key: String(counter).padStart(4, '0'), source_refs: [], stable: true,
} as unknown as TimelineItem);

describe('workThread', () => {
  it('has no thread before the person asks something', () => {
    const items = [message('user', 'Brief from the board', 't1'), message('assistant', 'Checking…', 't1'), message('assistant', 'The answer', 't1')];
    expect(workThread(items)).toEqual({ earlier: [], question: null });
  });

  it("starts with the person's own words when the brief carries some", () => {
    const brief = 'Investigate: Disk\nItem: ops disk:1\nRequest from me@example.org: Is it urgent?';
    expect(workThread([message('user', brief, 't1'), message('assistant', 'No', 't1')]).question?.content).toBe('Is it urgent?');
  });

  it("shows the latest question and folds everything before it, leaving out the board's brief and the agent's talk between tool calls", () => {
    const items = [
      message('user', 'Brief from the board', 't1'),
      message('assistant', 'Let me look', 't1'), message('assistant', 'First answer', 't1'),
      message('user', 'Is it the backup job?', 't2'), message('assistant', 'Probably', 't2'),
      message('user', 'Show the evidence', 't3'), message('assistant', 'Checking', 't3'), message('assistant', 'Here it is', 't3'),
    ];
    const thread = workThread(items);
    expect(thread.question?.content).toBe('Show the evidence');
    expect(thread.earlier.map((entry) => `${entry.role}: ${entry.content}`)).toEqual([
      'assistant: First answer', 'user: Is it the backup job?', 'assistant: Probably',
    ]);
  });
});
