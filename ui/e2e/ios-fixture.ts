import { expect, type Locator, type Page } from '@playwright/test';

import { installTaskCockpitFixture } from './task-cockpit-fixture';
import { DEFAULT_USER_PREFERENCES } from '../src/lib/user-preferences';

const LONG_LINE = `const summary = ${JSON.stringify('x'.repeat(240))};`;
export const timeline = Array.from({ length: 6 }, (_, index) => {
  const sequence = index + 1;
  const role = sequence % 2 === 0 ? 'assistant' : 'user';
  const content = sequence === 2 ? `Here is the snippet:\n\n\`\`\`js\n${LONG_LINE}\n\`\`\`\n` : `Message ${sequence} about the release.`;
  return {
    id: `message:ios-${sequence}`, kind: 'message', stable: true, role, content, partial: false, attachments: [],
    sort_key: `0000:${String(sequence).padStart(15, '0')}:000000:02:000000000`, message_id: `msg-ios-${sequence}`,
    source_refs: [{ store: 'intaris', session_id: 'sess-task-chat', seq: sequence, event_type: `${role}_message` }],
  };
});
export const agent = { agent_id: 'agent-alpha', name: 'Alpha', display_name: 'Alpha', avatar_url: null, status: 'active', agent_type: 'primary',
  is_contact_only: false, shared_via_project_ids: [], profiles: [], default_agent_profile_id: 'default', agent_profiles: { default: { enabled: true } } };

/** `before` registers more routes ahead of the first load, so the first dashboard read already sees them. */
export async function setup(page: Page, before?: (page: Page) => Promise<void>) {
  await installTaskCockpitFixture(page, { dashboardWorkspaceWindows: false, dashboardConversation: true, conversationTimelineItems: timeline });
  const preferences = structuredClone(DEFAULT_USER_PREFERENCES);
  preferences.display.dashboard_workspace_windows = false;
  await page.route('**/api/v1/user-preferences', (route) => route.fulfill({ json: preferences }));
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: 'owner@cognis.test', name: 'Owner', role: 'user' } }));
  await page.route('**/api/v1/notifications**', (route) => route.fulfill({
    json: new URL(route.request().url()).pathname === '/api/v1/notifications' ? [] : { count: 0 },
  }));
  await page.route('**/api/v1/inbox**', (route) => route.fulfill({ json: { items: [], unread_count: 0, next_cursor: null } }));
  await page.route('**/api/v1/agents?**', (route) => route.fulfill({ json: { items: [agent], has_more: false, next_cursor: null } }));
  await page.route('**/api/v1/projects**', (route) => (new URL(route.request().url()).pathname === '/api/v1/projects'
    ? route.fulfill({ json: [] }) : route.fallback()));
  await page.route('**/api/v1/conversations/route', (route) => route.fulfill({
    json: { agent_id: 'agent-alpha', confidence: 0.9, reason: 'classified', alternatives: [] },
  }));
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'platform', { configurable: true, value: 'MacIntel' });
  });
  await before?.(page);
  await page.goto('/');
  await expect(page.getByTestId('control-center')).toBeVisible();
}

export interface Finger { x: number; y: number }
export interface Drag {
  from: Finger; dx: number; dy: number; steps?: number; stepMs?: number; holdMs?: number;
  /** An element that follows the finger: its largest translation (px) during the drag is reported. */
  follow?: { selector: string; axis: 'x' | 'y' };
}

/** One finger: touchstart on the element under `from`, moves in steps, a pause (a still finger is no flick), touchend. */
export async function drag(page: Page, { from, dx, dy, steps = 10, stepMs = 16, holdMs = 0, follow }: Drag): Promise<{ prevented: boolean; peak: number; trace: number[] }> {
  return page.evaluate(async ({ from, dx, dy, steps, stepMs, holdMs, follow }) => {
    const target = document.elementFromPoint(from.x, from.y)!;
    // WebKit has no Touch constructor; it builds touches with the document factory methods.
    const legacy = document as unknown as { createTouch(...args: unknown[]): Touch; createTouchList(...touches: Touch[]): TouchList };
    const touch = (x: number, y: number) => typeof Touch === 'function' && !('createTouch' in document)
      ? new Touch({ identifier: 7, target, clientX: x, clientY: y, pageX: x, pageY: y, screenX: x, screenY: y })
      : legacy.createTouch(window, target, 7, x, y, x, y);
    const fire = (type: string, x: number, y: number, ended = false) => {
      const t = touch(x, y);
      const list = (items: Touch[]) => ('createTouchList' in document ? legacy.createTouchList(...items) : items);
      const init = { bubbles: true, cancelable: true, touches: list(ended ? [] : [t]), targetTouches: list(ended ? [] : [t]), changedTouches: list([t]) };
      const event = new TouchEvent(type, init as TouchEventInit);
      target.dispatchEvent(event);
      return event.defaultPrevented;
    };
    const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
    let peak = 0;
    const trace: number[] = [];
    const measure = () => {
      const element = follow && document.querySelector(follow.selector);
      if (!element) return;
      const matrix = new DOMMatrix(getComputedStyle(element).transform);
      const value = follow!.axis === 'x' ? matrix.m41 : matrix.m42;
      trace.push(value);
      peak = Math.max(peak, value);
    };
    let prevented = false;
    fire('touchstart', from.x, from.y);
    for (let step = 1; step <= steps; step += 1) {
      await sleep(stepMs);
      measure();
      prevented = fire('touchmove', from.x + (dx * step) / steps, from.y + (dy * step) / steps) || prevented;
    }
    await sleep(holdMs || 30);
    measure();
    fire('touchend', from.x + dx, from.y + dy, true);
    return { prevented, peak, trace };
  }, { from, dx, dy, steps, stepMs, holdMs, follow });
}

export const centre = async (locator: Locator): Promise<Finger> => {
  const box = (await locator.boundingBox())!;
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
};
