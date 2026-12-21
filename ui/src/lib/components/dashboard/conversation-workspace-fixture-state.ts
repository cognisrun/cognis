import type { Component } from 'svelte';

let nextMountId = 0;
let activeSubscriptions = 0;

/** The real surface, which the fixture renders for session logs so their navigation stays real. */
export const realSurface: { component: Component<Record<string, unknown>, SurfaceExports> | null } = { component: null };

export interface SurfaceExports {
  getInspectorState(): { open: boolean; controlsId: string };
  toggleInspector(open?: boolean): Promise<void>;
  handleEscape(): boolean;
}

export function resetConversationWorkspaceFixture(): void {
  nextMountId = 0;
  activeSubscriptions = 0;
}

export function conversationWorkspaceSubscriptionCount(): number {
  return activeSubscriptions;
}

export function mountConversationWorkspaceFixture(): {
  mountId: number;
  destroy(): void;
} {
  nextMountId += 1;
  activeSubscriptions += 1;
  let active = true;
  return {
    mountId: nextMountId,
    destroy(): void {
      if (!active) return;
      active = false;
      activeSubscriptions -= 1;
    },
  };
}
