import { fireEvent, render, screen, waitFor, cleanup } from '@testing-library/svelte';
import { afterEach, expect, it, vi } from 'vitest';
import { goto } from '$app/navigation';
import { ConversationWorkspace } from '$lib/dashboard/conversation-workspace';
import { WorkspaceManager } from '$lib/dashboard/workspace';
import type { Conversation } from '$lib/types/api';
import WorkspaceWindowFixture from './WorkspaceWindow.test-fixture.svelte';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));

afterEach(cleanup);

async function openFullPage(): Promise<string> {
  await fireEvent.click(screen.getByRole('button', { name: 'More window options' }));
  await fireEvent.click(await screen.findByRole('menuitem', { name: 'Open full page' }));
  return vi.mocked(goto).mock.calls.at(-1)![0] as string;
}
const safe = { x: 0, y: 0, width: 1440, height: 900 };
const conversation = (id: string) => ({
  conversation_id: id, agent_id: 'agent-race', title: id, status: 'idle', project_id: 'project-one'
}) as Conversation;

it('filtered Close and stale layout cannot mutate another project or restore missing membership', async () => {
  const workspace = new ConversationWorkspace();
  workspace.setOwner('owner@race.test', null);
  await workspace.pin(conversation('first'));
  await workspace.pin({ ...conversation('second'), project_id: 'project-two' });
  const manager = new WorkspaceManager('desktop', safe);
  const stop = workspace.bind(manager, 'project-one', 'project-one-layout');
  const stale = manager.snapshot();
  manager.minimize('conversation:first');
  expect(workspace.snapshot().entries.map((entry) => entry.window.entityId)).toEqual(['first', 'second']);
  render(WorkspaceWindowFixture, { window: stale[0], manager });
  await fireEvent.click(screen.getByTitle('Close'));
  await waitFor(() => expect(workspace.snapshot().entries.map((entry) => entry.window.entityId)).toEqual(['second']));
  manager.replaceProjection(stale);
  expect(workspace.snapshot().entries.map((entry) => entry.window.entityId)).toEqual(['second']);
  expect(manager.snapshot()).toEqual([]);
  stop();
});

it('keeps the actual agent window full-page action before resolve, after acknowledgement and after restore', async () => {
  const workspace = new ConversationWorkspace();
  localStorage.clear();
  workspace.setOwner('owner@race.test', localStorage);
  const manager = new WorkspaceManager('desktop', safe);
  const stop = workspace.bind(manager, null, 'agent-link-layout');
  await manager.requestOpen({ kind: 'agent', entityId: 'agent-race', title: 'Agent',
    canonicalHref: '/chat/new?agent=agent-race' });
  const rendered = render(WorkspaceWindowFixture, { window: manager.snapshot()[0], manager });
  expect(await openFullPage()).toBe('/chat/new?agent=agent-race');
  const result = await workspace.resolveAgent('agent:agent-race', conversation('resolved'));
  expect(result.ok).toBe(true);
  await rendered.rerender({ window: manager.snapshot()[0], manager });
  expect(await openFullPage()).toBe('/chat/resolved');
  stop(); cleanup();
  const restored = new ConversationWorkspace(), restoredManager = new WorkspaceManager('desktop', safe);
  restored.setOwner('owner@race.test', localStorage);
  const stopRestored = restored.bind(restoredManager, null, 'agent-link-layout');
  render(WorkspaceWindowFixture, { window: restoredManager.snapshot()[0], manager: restoredManager });
  expect(await openFullPage()).toBe('/chat/resolved');
  stopRestored();
});
