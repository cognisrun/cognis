import { expect, it, vi } from 'vitest';

import { SharedProjectClient, type SharedProjectChange } from './shared';

const socket = vi.hoisted(() => ({ listeners: new Set<(event: Record<string, unknown>) => void>(), views: [] as string[] }));
vi.mock('$lib/ws/client', () => ({
  wsClient: {
    subscribe(listener: (event: Record<string, unknown>) => void) {
      socket.listeners.add(listener);
      return () => socket.listeners.delete(listener);
    },
    watchSharedProject(view: string) {
      socket.views.push(view);
      return () => {};
    },
  },
}));

it('reads a project again after a lost connection, and hears no news of others', () => {
  const heard: SharedProjectChange[] = [];
  const stop = new SharedProjectClient('fit_1').watch((change) => heard.push(change));
  const say = (event: Record<string, unknown>) => { for (const listener of [...socket.listeners]) listener(event); };
  say({ type: 'project_changed', view_id: 'another view', parts: ['chats'], chat_id: null, task_id: null, unavailable: false });
  expect(heard).toEqual([]);
  // Another window kept the project open, so its instance says nothing again.
  say({ type: 'reconnected', missed_events_count: 0 });
  expect(heard).toEqual([{ parts: ['project', 'documents', 'chats', 'tasks'], chat_id: null, task_id: null, unavailable: false }]);
  say({ type: 'project_changed', view_id: socket.views[0], parts: ['tasks'], chat_id: null, task_id: 'task_1', unavailable: false });
  expect(heard[1]).toMatchObject({ parts: ['tasks'], task_id: 'task_1' });
  stop();
  say({ type: 'reconnected', missed_events_count: 0 });
  expect(heard).toHaveLength(2);
});
