import { phoneDock } from '$lib/dashboard/phone-dock';
import { WorkspaceManager } from '$lib/dashboard/workspace';

/** The app shell's bottom bar for fixture pages: a dock with nothing in it, which still shows All. */
export function publishEmptyPhoneDock(): void {
  const none = () => undefined;
  phoneDock.set({
    manager: new WorkspaceManager('phone', { x: 0, y: 0, width: 390, height: 844 }),
    active: true,
    scope: null,
    agents: [], conversations: [], tasks: [],
    launcher: {
      agents: [], apps: [], projects: [], chats: [], pins: [], caps: { agents: 1, apps: 0, projects: 0 },
      openAgent: none, newTopicChat: none, showRunningWork: none, openApp: none, openProject: none, openChat: none,
      setPinned: async () => true, movePin: async () => true,
    },
    openWindow: none,
  });
}
