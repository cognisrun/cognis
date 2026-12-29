import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { ActivityAvatarState } from '$lib/conversation-activity';
import {
  agentLastActivity,
  appLastActivity,
  DOCK_CAPS,
  dockFit,
  dockLeftGroup,
  dockOverflow,
  dockPinKeyOfChat,
  dockPinPosition,
  dockStack,
  DockLabelTimer,
  DockOrderGate,
  type DockLabelState,
} from './dock';
import { dockChatEntries } from './dock-entries';
import type { Agent, Conversation } from '$lib/types/api';

const agent = (id: string) => ({ key: `agent:${id}`, id });
const app = (id: string) => ({ key: `app:${id}`, id });
const project = (id: string) => ({ key: `project:${id}`, id });
const keys = (items: { key: string }[]) => items.map((item) => item.key);

describe('dockLeftGroup', () => {
  const agents = ['a', 'b', 'c', 'd', 'e', 'f'].map(agent);
  const apps = ['p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7'].map(app);
  // a is the newest agent, f the oldest; p7 is the newest app, p1 the oldest.
  const activity = new Map<string, number>([
    ['agent:a', 600], ['agent:b', 500], ['agent:c', 400], ['agent:d', 300], ['agent:e', 200], ['agent:f', 100],
    ['app:p1', 10], ['app:p2', 20], ['app:p3', 30], ['app:p4', 40], ['app:p5', 50], ['app:p6', 60], ['app:p7', 70],
  ]);

  it('fills each kind by last activity up to the desktop caps', () => {
    const group = dockLeftGroup(agents, apps, [], [], new Set(), [], activity, DOCK_CAPS.desktop);
    expect(keys(group.agents.map((entry) => entry.item))).toEqual(['agent:a', 'agent:b', 'agent:c', 'agent:d']);
    expect(keys(group.apps.map((entry) => entry.item))).toEqual(['app:p7', 'app:p6', 'app:p5', 'app:p4', 'app:p3']);
  });

  it('uses 3 + 3 on a tablet', () => {
    const group = dockLeftGroup(agents, apps, [], [], new Set(), [], activity, DOCK_CAPS.tablet);
    expect(group.agents.map((entry) => entry.key)).toEqual(['agent:a', 'agent:b', 'agent:c']);
    expect(group.apps.map((entry) => entry.key)).toEqual(['app:p7', 'app:p6', 'app:p5']);
  });

  it('puts pins first in the person order, then open items, then the most recent', () => {
    const group = dockLeftGroup(
      agents, apps, [], [], new Set(['agent:e']), ['agent:f', 'app:p1', 'agent:c'], activity, DOCK_CAPS.desktop,
    );
    expect(group.agents.map((entry) => [entry.key, entry.pinned, entry.open])).toEqual([
      ['agent:f', true, false], ['agent:c', true, false], ['agent:e', false, true], ['agent:a', false, false],
    ]);
    expect(group.apps.map((entry) => entry.key)).toEqual(['app:p1', 'app:p7', 'app:p6', 'app:p5', 'app:p4']);
  });

  it('shows pinned and open items beyond the cap', () => {
    const group = dockLeftGroup(
      agents, apps, [], [], new Set(['agent:a', 'agent:b']), ['agent:f', 'agent:e', 'agent:d'], activity, DOCK_CAPS.tablet,
    );
    expect(group.agents.map((entry) => entry.key)).toEqual(['agent:f', 'agent:e', 'agent:d', 'agent:a', 'agent:b']);
  });

  it('ignores pins of agents and apps that are gone and keeps the caller order on ties', () => {
    const group = dockLeftGroup(
      [agent('x'), agent('y'), agent('z')], [], [], [], new Set(), ['agent:gone', 'agent:z'], new Map(), DOCK_CAPS.desktop,
    );
    expect(group.agents.map((entry) => entry.key)).toEqual(['agent:z', 'agent:x', 'agent:y']);
  });

  describe('projects', () => {
    const projects = ['p', 'q', 'r', 's', 't'].map(project);
    // The server lists projects newest first; p is the most recent.
    const rank = new Map(projects.map((entry, index) => [entry.key, projects.length - index]));

    it('shows the most recent projects up to the cap and keeps the rest for the stack', () => {
      const group = dockLeftGroup([], [], projects, [], new Set(), [], rank, DOCK_CAPS.desktop);
      expect(group.projects.map((entry) => entry.key)).toEqual(['project:p', 'project:q', 'project:r']);
      const shown = new Set(group.projects.map((entry) => entry.key));
      expect(dockStack(projects, shown, rank).map((entry) => entry.key)).toEqual(['project:s', 'project:t']);
    });

    it('puts kept projects first in the person order and counts them against the cap', () => {
      const group = dockLeftGroup([], [], projects, [], new Set(['project:q']), ['project:t', 'project:s'], rank, DOCK_CAPS.desktop);
      expect(group.projects.map((entry) => entry.key)).toEqual(['project:t', 'project:s', 'project:q']);
    });
  });

  describe('pinned chats', () => {
    const chat = (id: string) => ({ key: `conversation:${id}` });
    const chats = ['c1', 'c2', 'c3', 'c4', 'c5', 'c6'].map(chat);

    it('shows every kept chat in the person order, past any cap, and nothing else', () => {
      const group = dockLeftGroup(
        agents, apps, [], chats, new Set(['conversation:c6']),
        ['conversation:c5', 'agent:b', 'conversation:c1', 'conversation:c3', 'conversation:c2', 'conversation:c4'],
        activity, DOCK_CAPS.tablet,
      );
      expect(group.chats.map((entry) => entry.key)).toEqual([
        'conversation:c5', 'conversation:c1', 'conversation:c3', 'conversation:c2', 'conversation:c4',
      ]);
      expect(group.chats.every((entry) => entry.pinned)).toBe(true);
    });
  });
});

describe('dockChatEntries', () => {
  const conversation = (id: string, projectId: string | null = null) => ({
    conversation_id: id, agent_id: 'ada', title: `Topic ${id}`, project_id: projectId, status: 'active', has_unread: false,
  }) as unknown as Conversation;
  const summaries = { c1: conversation('c1'), c2: conversation('c2', 'apollo'), c3: conversation('c3', 'apollo') };
  const ada = { agent_id: 'ada', name: 'Ada' } as unknown as Agent;

  it('lists loaded kept chats in pin order with their agent; a chat that never loaded stays out', () => {
    const entries = dockChatEntries({
      pins: ['conversation:c3', 'conversation:gone', 'agent:ada', 'conversation:c1'], summaries, agents: [ada],
      work: [], openConversationIds: [],
    });
    expect(entries.map((entry) => [entry.key, entry.agent?.name])).toEqual([
      ['conversation:c3', 'Ada'], ['conversation:c1', 'Ada'],
    ]);
  });

  it('keeps only the project chats on a project dashboard', () => {
    const entries = dockChatEntries({
      pins: ['conversation:c1', 'conversation:c2', 'conversation:c3'], summaries, agents: [ada],
      work: [], openConversationIds: [], projectId: 'apollo',
    });
    expect(entries.map((entry) => entry.key)).toEqual(['conversation:c2', 'conversation:c3']);
  });

  it("leaves out an agent's main chat, which the agent tile already holds", () => {
    const main = {
      ...conversation('main'),
      context: { type: 'web', ref: null, platform_data: { kind: 'agent_direct' }, memory_labels: {} },
    } as Conversation;
    const entries = dockChatEntries({
      pins: ['conversation:main', 'conversation:c1'], summaries: { ...summaries, main }, agents: [ada],
      work: [], openConversationIds: [],
    });
    expect(entries.map((entry) => entry.key)).toEqual(['conversation:c1']);
    // Keeping the main chat in the dock keeps its agent instead.
    expect(dockPinKeyOfChat(main)).toBe('agent:ada');
    expect(dockPinKeyOfChat(conversation('c1'))).toBe('conversation:c1');
  });
});

describe('dockStack', () => {
  it('holds what is not shown, most recent first, and is empty when everything shows', () => {
    const items = ['a', 'b', 'c', 'd'].map(agent);
    const activity = new Map([['agent:a', 1], ['agent:b', 4], ['agent:c', 3], ['agent:d', 2]]);
    expect(dockStack(items, new Set(['agent:b']), activity).map((entry) => entry.key)).toEqual(['agent:c', 'agent:d', 'agent:a']);
    expect(dockStack(items, new Set(items.map((entry) => entry.key)), activity)).toEqual([]);
  });
});

describe('dockPinPosition', () => {
  const pins = ['agent:a', 'app:x', 'agent:b', 'agent:c'];

  it('moves a kept item among the kept items of its kind', () => {
    // Shown agents: a, b, c (all kept). Dropping c first puts it before a in the whole list.
    expect(dockPinPosition(pins, 'agent:c', ['agent:a', 'agent:b', 'agent:c'], 0)).toBe(0);
    // Dropping a between b and c lands after b.
    expect(dockPinPosition(pins, 'agent:a', ['agent:a', 'agent:b', 'agent:c'], 1)).toBe(2);
  });

  it('keeps an unkept item dropped past the kept ones right after the last kept one of its kind', () => {
    const shown = ['agent:a', 'agent:b', 'agent:c', 'agent:d'];
    expect(dockPinPosition(pins, 'agent:d', shown, 3)).toBe(4);
    expect(dockPinPosition(pins, 'agent:d', shown, 1)).toBe(2);
  });

  it('puts the first kept item of a kind at the end of the other kinds', () => {
    expect(dockPinPosition(['agent:a'], 'project:p', ['project:p', 'project:q'], 1)).toBe(1);
  });
});

describe('last activity', () => {
  it('is now while an agent works or waits, else its newest chat message', () => {
    expect(agentLastActivity({ directChat: 50, topicChats: [70, 20], busy: false, waiting: false }, 1000)).toBe(70);
    expect(agentLastActivity({ directChat: 50, topicChats: [], busy: true, waiting: false }, 1000)).toBe(1000);
    expect(agentLastActivity({ directChat: 0, topicChats: [], busy: false, waiting: true }, 1000)).toBe(1000);
    expect(agentLastActivity({ directChat: 0, topicChats: [], busy: false, waiting: false }, 1000)).toBe(0);
  });

  it('is now while an app has a badge or a health problem, else when it was opened here', () => {
    expect(appLastActivity({ lastOpened: 30, badge: null, healthy: true }, 1000)).toBe(30);
    expect(appLastActivity({ lastOpened: 30, badge: 0, healthy: true }, 1000)).toBe(30);
    expect(appLastActivity({ lastOpened: 30, badge: 2, healthy: true }, 1000)).toBe(1000);
    expect(appLastActivity({ lastOpened: 0, badge: null, healthy: false }, 1000)).toBe(1000);
  });
});

describe('DockOrderGate', () => {
  const base = { exists: () => true, mustShow: () => false, pins: [] as string[] };

  it('holds the order while the dock is used and then at most every 10 s', () => {
    const gate = new DockOrderGate();
    const order = (keys: string[], now: number, interacting: boolean) => gate.order(keys, { ...base, now, interacting });
    expect(order(['agent:a', 'agent:b', 'agent:c'], 0, false)).toEqual(['agent:a', 'agent:b', 'agent:c']);
    // A newer order while hovered stays out.
    expect(order(['agent:c', 'agent:a', 'agent:b'], 20_000, true)).toEqual(['agent:a', 'agent:b', 'agent:c']);
    // Released after the interval: it applies.
    expect(order(['agent:c', 'agent:a', 'agent:b'], 20_001, false)).toEqual(['agent:c', 'agent:a', 'agent:b']);
    // Within 10 s of that change another order waits, even with the dock idle.
    expect(order(['agent:b', 'agent:c', 'agent:a'], 25_000, false)).toEqual(['agent:c', 'agent:a', 'agent:b']);
    expect(gate.nextAt(['agent:b', 'agent:c', 'agent:a'])).toBe(30_001);
    expect(order(['agent:b', 'agent:c', 'agent:a'], 30_001, false)).toEqual(['agent:b', 'agent:c', 'agent:a']);
  });

  it('while held, drops removed items and adds only what is pinned or open', () => {
    const gate = new DockOrderGate();
    gate.order(['agent:a', 'agent:b', 'agent:c'], { ...base, now: 0, interacting: false });
    const present = new Set(['agent:a', 'agent:c', 'agent:d', 'agent:e']);
    // d just opened a window; e merely became the most active agent and waits for the next re-sort.
    expect(gate.order(['agent:e', 'agent:d', 'agent:c', 'agent:a'], {
      ...base,
      now: 1_000,
      interacting: true,
      exists: (key) => present.has(key),
      mustShow: (key) => key === 'agent:d',
    })).toEqual(['agent:a', 'agent:c', 'agent:d']);
  });

  it('applies the person\'s own pin change at once and leaves other moves for later', () => {
    const gate = new DockOrderGate();
    gate.order(['agent:a', 'agent:b', 'agent:c', 'app:x', 'app:y'], { ...base, now: 0, interacting: false });
    // Pinning y and c; meanwhile a became less active than b, which must not move yet.
    expect(gate.order(['agent:c', 'agent:b', 'agent:a', 'app:y', 'app:x'], {
      ...base,
      now: 1,
      interacting: true,
      pins: ['app:y', 'agent:c'],
      mustShow: (key) => key === 'app:y' || key === 'agent:c',
      pinChange: 'agent:c',
    })).toEqual(['agent:c', 'agent:a', 'agent:b', 'app:y', 'app:x']);

    // Unpinning c, which no longer earns a place, takes it out at once.
    expect(gate.order(['agent:b', 'agent:a', 'app:y', 'app:x'], {
      ...base,
      now: 2,
      interacting: true,
      pins: ['app:y'],
      mustShow: (key) => key === 'app:y',
      pinChange: 'agent:c',
    })).toEqual(['agent:a', 'agent:b', 'app:y', 'app:x']);
  });

  it('moves an unpinned item that still earns a place to its new spot at once', () => {
    const gate = new DockOrderGate();
    gate.order(['agent:c', 'agent:a', 'agent:b'], { ...base, now: 0, interacting: false, pins: ['agent:c'] });
    // c is less recent than a and b; meanwhile b overtook a, which must wait.
    expect(gate.order(['agent:b', 'agent:a', 'agent:c'], {
      ...base,
      now: 1,
      interacting: true,
      pins: [],
      pinChange: 'agent:c',
    })).toEqual(['agent:a', 'agent:b', 'agent:c']);

    // Placed after the last held item the new order puts before it, so a and b keep their order.
    const other = new DockOrderGate();
    other.order(['agent:c', 'agent:a', 'agent:b'], { ...base, now: 0, interacting: false, pins: ['agent:c'] });
    expect(other.order(['agent:b', 'agent:c', 'agent:a'], {
      ...base, now: 1, interacting: true, pins: [], pinChange: 'agent:c',
    })).toEqual(['agent:a', 'agent:b', 'agent:c']);
  });

  it('holds an emptied dock while it is used', () => {
    const gate = new DockOrderGate();
    gate.order(['app:x'], { ...base, now: 0, interacting: false });
    expect(gate.order([], { ...base, now: 1, interacting: true, exists: () => false })).toEqual([]);
    expect(gate.order(['app:y'], { ...base, now: 2, interacting: true, exists: (key) => key === 'app:y' })).toEqual([]);
  });

  it('holds a kind whose shown items all went away while the dock is used', () => {
    const gate = new DockOrderGate();
    gate.order(['agent:a', 'app:x'], { ...base, now: 0, interacting: false });
    const present = new Set(['agent:a', 'app:y']);
    expect(gate.order(['agent:a', 'app:y'], {
      ...base, now: 1, interacting: true, exists: (key) => present.has(key),
    })).toEqual(['agent:a']);
  });

  it('shows agents and apps as each first loads, even while the dock is focused', () => {
    const gate = new DockOrderGate();
    expect(gate.order([], { ...base, now: 0, interacting: false })).toEqual([]);
    expect(gate.order(['agent:a'], { ...base, now: 500, interacting: true })).toEqual(['agent:a']);
    // Apps arrive a moment later.
    expect(gate.order(['agent:a', 'app:x', 'app:y'], { ...base, now: 900, interacting: true }))
      .toEqual(['agent:a', 'app:x', 'app:y']);
  });
});

describe('DockLabelTimer', () => {
  let states: DockLabelState[];
  let timer: DockLabelTimer;
  const last = () => states.at(-1) ?? { key: null, mode: 'hidden' };

  beforeEach(() => {
    vi.useFakeTimers();
    states = [];
    timer = new DockLabelTimer((state) => states.push(state));
  });
  afterEach(() => {
    timer.destroy();
    vi.useRealTimers();
  });

  it('shows the tooltip at once, never a short label first, and moves it from item to item', () => {
    timer.hover('agent:a', false);
    expect(states).toEqual([{ key: 'agent:a', mode: 'label' }]);
    timer.hover('app:p1', false);
    expect(last()).toEqual({ key: 'app:p1', mode: 'label' });
  });

  it('shows the rich preview at once on a window tile and keeps previewing while sliding', () => {
    timer.hover('window:w1', true);
    expect(states).toEqual([{ key: 'window:w1', mode: 'preview' }]);
    timer.hover('window:w2', true);
    expect(last()).toEqual({ key: 'window:w2', mode: 'preview' });
    timer.hover('agent:a', false);
    expect(last()).toEqual({ key: 'agent:a', mode: 'label' });
  });

  it('hides 150 ms after leaving and shows at once again on re-entry', () => {
    timer.hover('agent:a', false);
    timer.leave();
    vi.advanceTimersByTime(149);
    expect(last().mode).toBe('label');
    vi.advanceTimersByTime(1);
    expect(last()).toEqual({ key: null, mode: 'hidden' });
    timer.hover('agent:b', false);
    expect(last()).toEqual({ key: 'agent:b', mode: 'label' });
  });

  it('keeps the tooltip when leaving and returning within 150 ms', () => {
    timer.hover('agent:a', false);
    timer.leave();
    vi.advanceTimersByTime(100);
    timer.hover('agent:a', false);
    vi.advanceTimersByTime(500);
    expect(states).toEqual([{ key: 'agent:a', mode: 'label' }]);
  });

  it('shows the label at once on keyboard focus', () => {
    timer.focus('agent:a');
    expect(last()).toEqual({ key: 'agent:a', mode: 'label' });
    timer.focus(null);
    expect(last()).toEqual({ key: null, mode: 'hidden' });
  });
});

describe('dockOverflow', () => {
  const quiet: ActivityAvatarState = {
    active: false, background: false, attention: false, unread: false, error: false, tone: 'default', label: '',
  };
  const waiting: ActivityAvatarState = { ...quiet, attention: true, tone: 'amber', label: 'Waiting for you' };
  const running: ActivityAvatarState = { ...quiet, active: true, label: 'Working' };

  it('shows every window that fits', () => {
    expect(dockOverflow(['w1', 'w2', 'w3'], 3 * 52, () => quiet)).toEqual({ visible: ['w1', 'w2', 'w3'], hidden: [], urgent: null });
  });

  it('keeps one slot for the stack, which carries the most urgent state it holds', () => {
    const states: Record<string, ActivityAvatarState> = { w4: running, w5: waiting, w6: quiet };
    const result = dockOverflow(['w1', 'w2', 'w3', 'w4', 'w5', 'w6'], 4 * 52, (window) => states[window] ?? quiet);
    expect(result.visible).toEqual(['w1', 'w2', 'w3']);
    expect(result.hidden).toEqual(['w4', 'w5', 'w6']);
    expect(result.urgent).toBe(waiting);
  });

  it('has no urgent state when the stack holds only quiet windows', () => {
    expect(dockOverflow(['w1', 'w2', 'w3'], 2 * 52, () => quiet).urgent).toBeNull();
  });
});

describe('dockFit', () => {
  const counts = { agents: { total: 8, forced: 1 }, apps: { total: 9, forced: 3 }, projects: { total: 0, forced: 0 } };
  const base = { caps: { agents: 4, apps: 5, projects: 3 }, counts, pinnedChats: 0, windows: 8, chip: false, plus: true };

  it('fits everything while the row is unmeasured', () => {
    expect(dockFit({ ...base, width: null })).toEqual({ caps: base.caps, windowSlots: 8 });
  });

  it('keeps the caps when the row is wide enough, and spends what the windows leave on the launcher kinds', () => {
    expect(dockFit({ ...base, width: 1366 }).caps).toEqual(base.caps);
    // 1024 px less the padding (26), 8 windows (450), Show dashboard and plus (84) and three separators (99) is 365:
    // six launcher tiles at 58 px less two group ends, a stack counting as one.
    const { caps } = dockFit({ ...base, width: 1024 });
    const tiles = (kind: 'agents' | 'apps') => Math.max(counts[kind].forced, Math.min(counts[kind].total, caps[kind])) + 1;
    expect(tiles('agents') + tiles('apps')).toBe(6);
  });

  it('never takes an open or pinned item out of a kind, however narrow the row, and then squeezes the windows', () => {
    const fit = dockFit({ ...base, width: 700 });
    expect(Math.max(counts.agents.forced, Math.min(counts.agents.total, fit.caps.agents))).toBe(1);
    expect(Math.max(counts.apps.forced, Math.min(counts.apps.total, fit.caps.apps))).toBe(3);
    expect(fit.windowSlots).toBeLessThan(8);
    expect(fit.windowSlots).toBeGreaterThanOrEqual(1);
  });
});
