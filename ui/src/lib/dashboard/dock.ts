/**
 * The dashboard dock's pure rules: which agents, apps, projects and pinned chats the left group shows and in what order,
 * what collapses into each kind's stack, when that order may change, when the shared name label shows, and
 * how many windows fit before the `+N` stack. The components (`WorkspaceDock.svelte`, `WorkspaceDockItem.svelte`) only render these.
 */
import type { ActivityAvatarState } from '$lib/conversation-activity';
import { pinnedActivityRank } from '$lib/dashboard/pinned-dock';
import type { Agent, Conversation, PackageConfigurationSummary, Project } from '$lib/types/api';

export type DockLeftKind = 'agent' | 'app' | 'project' | 'chat';

/** An agent the dashboard offers in the dock, with its aggregated live state. */
export interface DockAgentEntry {
  key: string;
  agent: Agent;
  state: ActivityAvatarState;
  lastActivity: number;
  /** The chat whose background work is running, for Show running work; null when none runs. */
  runningWorkConversationId: string | null;
}

/** An app the dashboard offers in the dock. */
export interface DockAppEntry {
  key: string;
  app: PackageConfigurationSummary;
  lastActivity: number;
}

/** A project the main dashboard offers in the dock. */
export interface DockProjectEntry {
  key: string;
  project: Project;
  /** Rank by the server's activity order, newest highest; 0 is never used. */
  lastActivity: number;
}

/** A chat the person keeps in the dock: shown only while kept, as the same bubble tile as its window. */
export interface DockChatEntry {
  key: string;
  conversation: Conversation;
  agent: Agent | null;
  state: ActivityAvatarState;
}

/** What the dashboard gives the dock for its left group, and the actions behind it. */
export interface DockLauncher {
  agents: DockAgentEntry[];
  apps: DockAppEntry[];
  /** Empty on a project dashboard, whose dock goes back to the main dashboard instead. */
  projects: DockProjectEntry[];
  /** The kept chats of this dashboard's scope, in the person's pin order. */
  chats: DockChatEntry[];
  pins: string[];
  caps: DockCaps;
  openAgent(agent: Agent): void;
  newTopicChat(agent: Agent): void;
  showRunningWork(entry: DockAgentEntry): void;
  openApp(app: PackageConfigurationSummary): void;
  openProject(project: Project): void;
  /** Opens or focuses the chat's window. */
  openChat(conversation: Conversation): void;
  /** Resolves to whether the change was saved; the launcher reports a failure itself. */
  setPinned(key: string, pinned: boolean): Promise<boolean>;
  /** Moves a kept item to a zero-based place among the kept items, keeping it when it was not kept. */
  movePin(key: string, position: number): Promise<boolean>;
  /** The quick new chat at the dock's end; absent where the page has none. */
  newChat?: () => void;
}

/** A project dashboard's dock opens with its project; the chip goes back to the main dashboard. */
export interface DockProjectChip {
  projectId: string;
  name: string;
  avatarUrl: string | null;
  /** `project.metadata.icon`, as `ProjectAvatar` reads it. */
  icon: unknown;
  color: string | null;
}

export interface DockCaps {
  agents: number;
  apps: number;
  projects: number;
}

/** Decision 3: pinned and open items always show; the rest fills up to these, and what is left collapses into a stack. */
export const DOCK_CAPS: Readonly<Record<'desktop' | 'tablet', DockCaps>> = {
  desktop: { agents: 4, apps: 5, projects: 3 },
  tablet: { agents: 3, apps: 3, projects: 2 },
};

export const dockAgentKey = (agentId: string): string => `agent:${agentId}`;
export const dockAppKey = (configurationId: string): string => `app:${configurationId}`;
export const dockProjectKey = (projectId: string): string => `project:${projectId}`;
export const dockChatKey = (conversationId: string): string => `conversation:${conversationId}`;
/** The conversation ids among dock pins, in pin order. */
export const dockChatPinIds = (pins: readonly string[]): string[] =>
  pins.filter((pin) => pin.startsWith('conversation:')).map((pin) => pin.slice('conversation:'.length));

export interface DockLeftItem<T> {
  key: string;
  item: T;
  pinned: boolean;
  open: boolean;
  /** Epoch milliseconds of its last activity; 0 when it has none. */
  lastActivity: number;
}

export interface DockLeftGroup<A, P, J, C> {
  agents: DockLeftItem<A>[];
  apps: DockLeftItem<P>[];
  projects: DockLeftItem<J>[];
  /** Pinned chats, after the projects: a chat shows only while kept, so it is never stacked away. */
  chats: DockLeftItem<C>[];
}

function pickKind<T extends { key: string }>(
  candidates: readonly T[],
  open: ReadonlySet<string>,
  pins: readonly string[],
  activity: ReadonlyMap<string, number>,
  cap: number,
): DockLeftItem<T>[] {
  const byKey = new Map(candidates.map((candidate) => [candidate.key, candidate]));
  const pinOrder = new Map(pins.map((pin, index) => [pin, index]));
  const entry = (candidate: T): DockLeftItem<T> => ({
    key: candidate.key,
    item: candidate,
    pinned: pinOrder.has(candidate.key),
    open: open.has(candidate.key),
    lastActivity: activity.get(candidate.key) ?? 0,
  });
  const recentFirst = (left: DockLeftItem<T>, right: DockLeftItem<T>) => right.lastActivity - left.lastActivity;
  const pinned = pins.flatMap((pin) => {
    const candidate = byKey.get(pin);
    return candidate ? [entry(candidate)] : [];
  });
  const rest = candidates.filter((candidate) => !pinOrder.has(candidate.key)).map(entry);
  // Array sort is stable, so ties keep the caller's order.
  const opened = rest.filter((item) => item.open).sort(recentFirst);
  const fill = rest.filter((item) => !item.open).sort(recentFirst)
    .slice(0, Math.max(0, cap - pinned.length - opened.length));
  return [...pinned, ...opened, ...fill];
}

/**
 * What a kind's stack holds: every candidate the dock does not show, most recently active first (ties keep
 * the caller's order). Empty when everything shows, and then there is no stack.
 */
export function dockStack<T extends { key: string }>(
  candidates: readonly T[],
  shownKeys: ReadonlySet<string>,
  activity: ReadonlyMap<string, number>,
): T[] {
  return candidates
    .filter((candidate) => !shownKeys.has(candidate.key))
    .sort((left, right) => (activity.get(right.key) ?? 0) - (activity.get(left.key) ?? 0));
}

/**
 * The left group: per kind, pinned items in the person's order, then open items, then the most
 * recently active until the cap. Pinned and open items can push past the cap; they are never hidden.
 * `activity` holds each key's last activity, in any unit that orders the kind's items.
 */
export function dockLeftGroup<
  A extends { key: string },
  P extends { key: string },
  J extends { key: string },
  C extends { key: string },
>(
  agents: readonly A[],
  apps: readonly P[],
  projects: readonly J[],
  chats: readonly C[],
  open: ReadonlySet<string>,
  pins: readonly string[],
  activity: ReadonlyMap<string, number>,
  caps: DockCaps,
): DockLeftGroup<A, P, J, C> {
  return {
    agents: pickKind(agents, open, pins, activity, caps.agents),
    apps: pickKind(apps, open, pins, activity, caps.apps),
    projects: pickKind(projects, open, pins, activity, caps.projects),
    // Only kept chats are candidates, so the pinned ones fill the group and nothing is left for a stack.
    chats: pickKind(chats.filter((chat) => pins.includes(chat.key)), open, pins, activity, 0),
  };
}

/**
 * Where a dragged item lands among the kept items. `shownKeys` is the kind's shown order and `index` the
 * place in it the item is dropped at (0 to length, in the list without the item itself). Kept items always
 * show first, so an item dropped past the kept ones takes the place after the last kept one of its kind.
 */
export function dockPinPosition(
  pins: readonly string[],
  key: string,
  shownKeys: readonly string[],
  index: number,
): number {
  const others = pins.filter((pin) => pin !== key);
  const kind = kindOf(key);
  const kindPins = shownKeys.filter((shown) => shown !== key && others.includes(shown));
  const before = Math.min(index, kindPins.length);
  if (before < kindPins.length) return others.indexOf(kindPins[before]);
  const last = kindPins[kindPins.length - 1] ?? others.filter((pin) => kindOf(pin) === kind).pop();
  return last === undefined ? others.length : others.indexOf(last) + 1;
}

/**
 * An agent's last activity: the newest message in its direct chat or any topic chat in this scope, or
 * now while it runs a turn or background work or something of it waits for the person.
 */
export function agentLastActivity(
  input: { directChat: number; topicChats: readonly number[]; busy: boolean; waiting: boolean },
  now: number,
): number {
  if (input.busy || input.waiting) return now;
  return Math.max(0, input.directChat, ...input.topicChats);
}

/** An app's last activity: when it was last opened on this device, or now while it has a badge or a health problem. */
export function appLastActivity(
  input: { lastOpened: number; badge: number | null | undefined; healthy: boolean },
  now: number,
): number {
  if ((input.badge ?? 0) > 0 || !input.healthy) return now;
  return Math.max(0, input.lastOpened);
}

export const DOCK_RESORT_INTERVAL_MS = 10_000;

/**
 * Keeps the left group still while the person uses the dock. A new order is taken only while the dock
 * is neither hovered nor focused, and at most once every 10 s. Meanwhile the shown order keeps its
 * items in place, drops what no longer exists and appends only what must newly show (pinned or open
 * items); an item that merely became more active waits. `pinChange` (the person's own pin change)
 * applies only the pins at once: pinned items move to the front of their kind in pin order and
 * everything else keeps its place.
 */
const kindOf = (key: string) => key.slice(0, key.indexOf(':'));

export class DockOrderGate {
  private shown: string[] | null = null;
  private sortedAt = -Infinity;
  /** Kinds (agent, app) that have shown at least one item: only their first arrival bypasses the hold. */
  private readonly loadedKinds = new Set<string>();

  constructor(private readonly interval = DOCK_RESORT_INTERVAL_MS) {}

  order(
    proposed: readonly string[],
    input: {
      now: number;
      interacting: boolean;
      exists: (key: string) => boolean;
      /** Pinned or open: shows even while the order is held. */
      mustShow: (key: string) => boolean;
      pins: readonly string[];
      /** The item the person just pinned or unpinned. */
      pinChange?: string;
    },
  ): string[] {
    const due = input.now - this.sortedAt >= this.interval;
    const shown = this.shown ?? [];
    if (this.shown === null || (!input.interacting && due)) {
      if (this.shown === null || !sameOrder(shown, proposed)) this.sortedAt = shown.length || proposed.length ? input.now : -Infinity;
      this.shown = [...proposed];
      for (const key of proposed) this.loadedKinds.add(kindOf(key));
      return [...this.shown];
    }
    const kept = shown.filter((key) => input.exists(key));
    // Agents and apps load separately: a kind that has never shown takes its proposed items as they come.
    const added = proposed.filter((key) => !kept.includes(key) && (input.mustShow(key) || !this.loadedKinds.has(kindOf(key))));
    let held = [...kept, ...added];
    if (input.pinChange) {
      const changed = input.pinChange;
      const pinned = new Set(input.pins);
      // An unpinned item leaves at once when it no longer earns a place, and otherwise takes the
      // place the new order gives it among the unpinned items; every other item keeps its place.
      held = held.filter((key) => key !== changed);
      const kinds = [...new Set([...held, ...proposed].map(kindOf))];
      held = kinds.flatMap((kind) => {
        const rest = held.filter((key) => kindOf(key) === kind && !pinned.has(key));
        if (kindOf(changed) === kind && !pinned.has(changed) && proposed.includes(changed)) {
          // Right after the last held item the new order puts before it.
          const before = new Set(proposed.slice(0, proposed.indexOf(changed)));
          let at = 0;
          rest.forEach((key, index) => { if (before.has(key)) at = index + 1; });
          rest.splice(at, 0, changed);
        }
        return [...input.pins.filter((pin) => kindOf(pin) === kind && (held.includes(pin) || (pin === changed && proposed.includes(pin)))), ...rest];
      });
    }
    this.shown = held;
    for (const key of held) this.loadedKinds.add(kindOf(key));
    return [...this.shown];
  }

  /** When a held order may next be replaced, for the caller's timer; null while nothing is held. */
  nextAt(proposed: readonly string[]): number | null {
    if (this.shown === null || sameOrder(this.shown, proposed)) return null;
    return this.sortedAt + this.interval;
  }
}

function sameOrder(left: readonly string[], right: readonly string[]): boolean {
  return left.length === right.length && left.every((key, index) => key === right[index]);
}

export const DOCK_LABEL_HIDE_MS = 150;

export interface DockLabelState {
  key: string | null;
  mode: 'hidden' | 'label' | 'preview';
}

interface LabelClock {
  setTimeout(callback: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
}

const systemClock: LabelClock = {
  setTimeout: (callback, ms) => setTimeout(callback, ms),
  clearTimeout: (handle) => clearTimeout(handle as ReturnType<typeof setTimeout>),
};

/**
 * The dock's one shared tooltip. Hovering an item shows its tooltip at once, never a short label first:
 * the preview for a window or task tile, the name label for anything else, and it moves at once from
 * item to item. Leaving the dock hides it after 150 ms. Keyboard focus shows the label at once.
 */
export class DockLabelTimer {
  private state: DockLabelState = { key: null, mode: 'hidden' };
  private pointerKey: string | null = null;
  private focusKey: string | null = null;
  private hideTimer: unknown = null;

  constructor(
    private readonly onChange: (state: DockLabelState) => void,
    private readonly clock: LabelClock = systemClock,
  ) {}

  /** The pointer rests on `key`; `previewable` for window and task tiles. */
  hover(key: string, previewable: boolean): void {
    this.cancel('hideTimer');
    this.pointerKey = key;
    this.set(key, previewable ? 'preview' : 'label');
  }

  /** The pointer left the dock. */
  leave(): void {
    this.pointerKey = null;
    if (this.state.mode === 'hidden' || this.focusKey !== null) {
      if (this.focusKey !== null) this.set(this.focusKey, 'label');
      return;
    }
    this.cancel('hideTimer');
    this.hideTimer = this.clock.setTimeout(() => {
      this.hideTimer = null;
      this.set(null, 'hidden');
    }, DOCK_LABEL_HIDE_MS);
  }

  /** Keyboard focus moved to `key`, or left the dock with null. */
  focus(key: string | null): void {
    this.focusKey = key;
    this.cancel('hideTimer');
    if (key !== null) this.set(key, 'label');
    else if (this.pointerKey === null) this.set(null, 'hidden');
  }

  /** A click or a menu took over: no label until the pointer moves to another item. */
  dismiss(): void {
    this.cancel('hideTimer');
    this.set(null, 'hidden');
  }

  destroy(): void {
    this.cancel('hideTimer');
  }

  private cancel(name: 'hideTimer'): void {
    if (this[name] !== null) this.clock.clearTimeout(this[name]);
    this[name] = null;
  }

  private set(key: string | null, mode: DockLabelState['mode']): void {
    if (this.state.key === key && this.state.mode === mode) return;
    this.state = { key, mode };
    this.onChange({ ...this.state });
  }
}

/** Tile pitch: a 44 px tile and the 8 px gap. */
export const DOCK_TILE_PITCH = 52;

/**
 * The windows that fit in `width` px of right group; the rest goes into the `+N` stack, which takes the
 * most urgent state of what it holds. One slot is given up for the stack when anything overflows.
 */
export function dockOverflow<T>(
  windows: readonly T[],
  width: number,
  stateOf: (window: T) => ActivityAvatarState | null,
): { visible: T[]; hidden: T[]; urgent: ActivityAvatarState | null } {
  const slots = Math.max(1, Math.floor(width / DOCK_TILE_PITCH));
  if (windows.length <= slots) return { visible: [...windows], hidden: [], urgent: null };
  const visible = windows.slice(0, Math.max(0, slots - 1));
  const hidden = windows.slice(visible.length);
  const urgent = hidden
    .map(stateOf)
    .filter((state): state is ActivityAvatarState => state !== null)
    .reduce<ActivityAvatarState | null>((best, state) => (
      !best || pinnedActivityRank(state) > pinnedActivityRank(best) ? state : best
    ), null);
  return { visible, hidden, urgent: urgent && pinnedActivityRank(urgent) > 1 ? urgent : null };
}

/** A stable tint per agent for its topic-chat bubbles: the same agent always gets the same hue. */
export function agentTint(agentId: string): string {
  let hash = 0;
  for (const char of agentId) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return `hsl(${hash % 360} 62% 48%)`;
}
