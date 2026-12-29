import { get, writable } from 'svelte/store';
import type { Conversation } from '$lib/types/api';
import { isAgentMainChat } from './dock';
import { workspaceOpenFailure, workspaceOpenErrorReason } from './workspace-open-result';
import {
  WorkspaceManager, parseWorkspaceWindows, serializeWorkspaceWindows, newWorkspaceWindow, workspaceWindowAtRest, workspaceKey,
  dashboardWorkspaceStorageKey, MAX_RETAINED_WORKSPACE_WINDOWS, DEFAULT_WORKSPACE_CONTENT_WIDTHS,
  type WorkspaceAdmission, type WorkspaceWindowState, type WorkspaceWindowInput, type WorkspaceOpenResult,
} from './workspace';

/**
 * The chat windows a person keeps open across dashboards (main and project), per device: their identity,
 * metadata and the layout each dashboard gave them. Keeping a chat in the dock is the `conversation:` dock
 * pin (`dock_pins`), not this.
 */
export interface RetainedConversation {
  window: WorkspaceWindowState;
  projectId: string | null;
  layouts: Record<string, WorkspaceWindowState>;
}

export interface ConversationWorkspaceState {
  entries: RetainedConversation[];
  owner: string | null;
}

export type WorkspaceIntent =
  | {
    type: 'pin'; conversationId: string; select: boolean; replaceKey?: string; admission?: WorkspaceAdmission;
    /** What the chat shows until its own read succeeds: an open chat joins even while the network fails. */
    fallback?: WorkspaceWindowInput;
  }
  | { type: 'adopt'; input: WorkspaceWindowInput }
  | { type: 'unpin'; key: string }
  | { type: 'open-agent'; agentId: string; title: string; projectId: string | null; admission?: WorkspaceAdmission }
  | { type: 'resolve'; key: string; conversationId: string }
  | { type: 'migrate'; key: string; projectId: string | null };
export interface WorkspaceResult { ok: boolean; key?: string; reason?: string }

// Saved layouts are only validated here, against no particular screen: the dashboard's own manager clamps and
// places them in its safe area, so a window sized on a wide screen comes back at its size there.
const unbounded = { x: 0, y: 0, width: Number.MAX_SAFE_INTEGER, height: Number.MAX_SAFE_INTEGER };
// A retained chat's identity and metadata; the manager that shows it places it.
const unplaced = { x: 0, y: 0, width: DEFAULT_WORKSPACE_CONTENT_WIDTHS.conversation, height: 900 };
/** What a dashboard keeps of a window: its geometry and how it got it, never its identity or metadata. */
function layoutOf(window: WorkspaceWindowState): Partial<WorkspaceWindowState> {
  return {
    rect: window.rect, restoreRect: window.restoreRect, sizing: window.sizing, maximized: window.maximized,
    snap: window.snap, sidebar: window.sidebar, defaultRect: window.defaultRect, minimized: window.minimized,
    zOrder: window.zOrder, switcherOrder: window.switcherOrder,
  };
}
const scopeKey = (projectId: string | null) => projectId ? `project:${projectId}` : 'dashboard';
function restoreWindow(value: WorkspaceWindowState): WorkspaceWindowState | null {
  const [window] = parseWorkspaceWindows(serializeWorkspaceWindows([value]), unbounded);
  if (!window) return null;
  // The legacy parser normalizes a collection's ordering. Here each layout is
  // validated separately, so retain its already persisted relative orders.
  return {
    ...window,
    zOrder: Number.isFinite(value.zOrder) ? Math.max(1, Math.round(value.zOrder)) : window.zOrder,
    switcherOrder: Number.isFinite(value.switcherOrder) ? Math.max(1, Math.round(value.switcherOrder)) : window.switcherOrder,
  };
}
export const retainedConversationId = (window: WorkspaceWindowState): string | null =>
  window.kind === 'conversation' ? window.entityId : window.resolvedConversationId ?? null;
export const isConversationWindow = (window: WorkspaceWindowState): boolean =>
  window.kind === 'conversation' || window.kind === 'agent';

function identity(window: WorkspaceWindowState): string {
  const id = retainedConversationId(window);
  return id ? `conversation:${id}` : window.key;
}

const account = (email: string) => encodeURIComponent(email.trim().toLowerCase());
export function conversationWorkspaceStorageKey(email: string): string {
  return `cognis.conversation-workspace.v2:${account(email)}`;
}
/**
 * The store before chats were kept in the dock: the same windows plus the old per-device pins. Its windows are
 * read until the dock pin migration (`legacy-conversation-pins.ts`) moves the pins and removes it.
 */
export function legacyConversationWorkspaceStorageKey(email: string): string {
  return `cognis.conversation-workspace.v1:${account(email)}`;
}

/** Membership has one owner; dashboard managers are scoped layout projections. */
export class ConversationWorkspace {
  private queue: Promise<unknown> = Promise.resolve();
  private scope = 0;
  get scopeRevision(): number { return this.scope; }
  private bindings = new WeakMap<WorkspaceManager, symbol>();
  async execute(intent: WorkspaceIntent, resolve?: (id: string) => Promise<Conversation>): Promise<WorkspaceResult> {
    const scope = this.scope;
    const result = this.queue.then(() => scope === this.scope
      ? this.reduce(intent, resolve ?? (async (id) =>
        (await import('$lib/api/client')).api.conversations.detail(id, { includeState: false })))
      : { ok: false, reason: 'scope-changed' });
    this.queue = result.catch(() => {});
    return result;
  }
  private async reduce(intent: WorkspaceIntent, resolve: (id: string) => Promise<Conversation>): Promise<WorkspaceResult> {
    const owner = this.snapshot().owner;
    if (!owner) return { ok: false, reason: 'owner-unavailable' };
    const scope = this.scope;
    if (intent.type === 'pin' || intent.type === 'resolve') {
      if (intent.type === 'pin') {
        const retained = this.snapshot().entries.find((item) => !intent.replaceKey
          && retainedConversationId(item.window) === intent.conversationId);
        if (retained) return { ok: true, key: retained.window.key };
      }
      let conversation: Conversation | null = null;
      try {
        conversation = await resolve(intent.conversationId);
      } catch (error) {
        if (intent.type !== 'pin' || !intent.fallback) throw error;
      }
      if (scope !== this.scope || owner !== this.snapshot().owner) return { ok: false, reason: 'scope-changed' };
      if (intent.type === 'resolve') return this.resolveAgentNow(intent.key, conversation!);
      return this.retainNow(intent, conversation);
    }
    switch (intent.type) {
      case 'adopt': {
        const { input } = intent;
        const key = workspaceKey(input.kind, input.entityId);
        const entries = this.snapshot().entries;
        const existing = entries.find((entry) => entry.window.key === key
          || (input.kind === 'conversation' && retainedConversationId(entry.window) === input.entityId));
        if (existing) {
          // What the shared list knows that this device did not (a chat read that failed here) fills in.
          const known = { mainChat: existing.window.mainChat || input.mainChat, agentId: existing.window.agentId ?? input.agentId ?? null };
          if (known.mainChat !== existing.window.mainChat || known.agentId !== (existing.window.agentId ?? null)) {
            this.publish(entries.map((entry) => entry === existing ? { ...entry, window: { ...entry.window, ...known } } : entry));
          }
          return { ok: true, key: existing.window.key };
        }
        // The shared list holds the cap itself; an arrival it has room for but this device has not stays out.
        if (entries.length >= MAX_RETAINED_WORKSPACE_WINDOWS) return { ok: false, reason: 'full' };
        const window = { ...newWorkspaceWindow(input, unplaced, 1, 1), minimized: true };
        this.publish([...entries, { window, projectId: null, layouts: {} }]);
        return { ok: true, key };
      }
      case 'unpin': this.unpinNow(intent.key); break;
      case 'migrate': this.migrateNow(intent.key, intent.projectId); break;
      case 'open-agent': {
        const key = `agent:${intent.agentId}`;
        if (this.snapshot().entries.some((entry) => entry.window.key === key)) return { ok: true, key };
        if (intent.admission && !intent.admission.current()) return { ok: false, reason: 'superseded' };
        const evict = this.roomFor(intent.admission);
        const window = newWorkspaceWindow({ kind: 'agent', entityId: intent.agentId, title: intent.title,
          canonicalHref: `/chat/new?agent=${encodeURIComponent(intent.agentId)}` }, unplaced, 1, 1);
        this.publish([...this.snapshot().entries.filter((entry) => entry.window.key !== evict),
          { window, projectId: intent.projectId, layouts: {} }]);
        return { ok: true, key };
      }
    }
    return { ok: true };
  }
  /** Local callers already have a verified conversation. */
  async pinAndSelect(conversation: Conversation, select = true, replaceKey?: string): Promise<WorkspaceResult> {
    const intent: Extract<WorkspaceIntent, { type: 'pin' }> = {
      type: 'pin', conversationId: conversation.conversation_id, select, ...(replaceKey ? { replaceKey } : {})
    };
    return this.execute(intent, async () => conversation);
  }
  /**
   * The kept chat that gives up its place for one more: null when there is room or nothing makes room (the chat is
   * added all the same; opening never fails for a full set). The caller publishes its removal together with the add.
   */
  private roomFor(admission: WorkspaceAdmission | undefined): string | null {
    const entries = this.snapshot().entries;
    if (entries.length < MAX_RETAINED_WORKSPACE_WINDOWS) return null;
    const room = admission?.makeRoom(entries.map((entry) => entry.window)) ?? null;
    return room && entries.some((entry) => entry.window.key === room) ? room : null;
  }
  private retainNow(intent: Extract<WorkspaceIntent, { type: 'pin' }>, conversation: Conversation | null): WorkspaceResult {
    if (!this.snapshot().owner || (conversation && conversation.conversation_id !== intent.conversationId)) return { ok: false, reason: 'scope-changed' };
    // Validate capacity before replacing anything. The owner serializes the whole operation.
    const entries = this.snapshot().entries;
    const replace = entries.find((entry) => entry.window.key === intent.replaceKey);
    const added = !entries.some((entry) => retainedConversationId(entry.window) === intent.conversationId);
    // A page that asked to be added after its navigation was superseded adds nothing and makes no room.
    if (added && intent.admission && !intent.admission.current()) return { ok: false, reason: 'superseded' };
    const evict = added && !replace ? this.roomFor(intent.admission) : null;
    if (replace) this.unpinNow(replace.window.key);
    if (conversation ? !this.pinNow(conversation, evict) : !this.pinWindowNow(intent.fallback!, evict)) {
      return { ok: false, reason: 'scope-changed' };
    }
    const key = this.snapshot().entries.find((entry) => retainedConversationId(entry.window) === intent.conversationId)?.window.key;
    return { ok: !!key, key };
  }
  private store = writable<ConversationWorkspaceState>({ entries: [], owner: null });
  subscribe = this.store.subscribe;
  private storage: Storage | null = null;
  private migrated = new Set<string>();

  snapshot(): ConversationWorkspaceState { return get(this.store); }

  setOwner(email: string | null, storage: Storage | null): void {
    if (email === this.snapshot().owner) return;
    ++this.scope;
    this.storage = storage;
    this.migrated.clear();
    const entries: RetainedConversation[] = [];
    if (email && storage) {
      try {
        const parsed = JSON.parse(storage.getItem(conversationWorkspaceStorageKey(email))
          ?? storage.getItem(legacyConversationWorkspaceStorageKey(email)) ?? 'null');
        if ((parsed?.version === 1 || parsed?.version === 2) && Array.isArray(parsed.entries)) {
          for (const entry of parsed.entries.slice(0, MAX_RETAINED_WORKSPACE_WINDOWS)) {
            const window = restoreWindow(entry.window);
            if (!window || !isConversationWindow(window)) continue;
            const layouts: Record<string, WorkspaceWindowState> = {};
            for (const [key, value] of Object.entries(entry.layouts ?? {})) {
              const layout = restoreWindow(value as WorkspaceWindowState);
              if (layout && layout.key === window.key) layouts[key] = layout;
            }
            if (!entries.some((item) => identity(item.window) === identity(window))) {
              entries.push({ window, layouts, projectId: typeof entry.projectId === 'string' ? entry.projectId : null });
            }
          }
          if (Array.isArray(parsed.migrated)) {
            this.migrated = new Set(parsed.migrated.filter((key: unknown) => typeof key === 'string'));
          }
        }
      } catch { /* Browser storage is optional; invalid saved state is ignored. */ }
    }
    this.store.set({ owner: email, entries });
    if (email && storage) {
      // Windows read from the old key move to the new one now, before the pin migration removes the old key.
      this.save();
      this.migrateNow(dashboardWorkspaceStorageKey(email), null);
    }
  }

  private save(): void {
    const state = this.snapshot();
    if (!state.owner || !this.storage) return;
    try {
      const entries = state.entries.map((entry) => ({
        ...entry,
        window: workspaceWindowAtRest(entry.window),
        layouts: Object.fromEntries(Object.entries(entry.layouts).map(([key, layout]) => [key, workspaceWindowAtRest(layout)])),
      }));
      this.storage.setItem(conversationWorkspaceStorageKey(state.owner), JSON.stringify({
        version: 2, entries, migrated: [...this.migrated],
      }));
    } catch { /* Persistence must never block chat. */ }
  }

  private publish(entries: RetainedConversation[]): void {
    const unique = new Map<string, RetainedConversation>();
    for (const entry of entries) {
      const key = identity(entry.window);
      const previous = unique.get(key);
      if (!previous || (previous.window.kind === 'agent' && entry.window.kind === 'conversation')) unique.set(key, entry);
    }
    this.store.update((state) => ({ ...state, entries: [...unique.values()] }));
    this.save();
  }

  migrate(key: string, projectId: string | null): Promise<WorkspaceResult> {
    return this.execute({ type: 'migrate', key, projectId });
  }
  private migrateNow(key: string, projectId: string | null): void {
    if (this.migrated.has(key) || !this.storage) return;
    let windows: WorkspaceWindowState[] = [];
    try { windows = parseWorkspaceWindows(this.storage.getItem(key), unbounded); } catch { return; }
    this.migrated.add(key);
    const entries = [...this.snapshot().entries];
    for (const window of windows.filter(isConversationWindow)) {
      const existing = entries.find((entry) => identity(entry.window) === identity(window));
      if (existing) existing.layouts = { ...existing.layouts, [scopeKey(projectId)]: window };
      else if (entries.length < MAX_RETAINED_WORKSPACE_WINDOWS) {
        entries.push({ window, projectId, layouts: { [scopeKey(projectId)]: window } });
      }
    }
    this.publish(entries);
  }

  async pin(conversation: Conversation): Promise<boolean> { return (await this.pinAndSelect(conversation, false)).ok; }
  /** `evict` leaves the set in the same publish as the chat joins it. */
  private pinNow(conversation: Conversation, evict: string | null = null): boolean {
    if (!this.snapshot().owner) return false;
    const entries = this.snapshot().entries.filter((entry) => entry.window.key !== evict);
    const existing = entries.find((entry) => retainedConversationId(entry.window) === conversation.conversation_id);
    if (!existing) {
      const window = newWorkspaceWindow({
        kind: 'conversation', entityId: conversation.conversation_id,
        title: conversation.title || 'Conversation', agentId: conversation.agent_id,
        canonicalHref: `/chat/${encodeURIComponent(conversation.conversation_id)}`,
      }, unplaced, 1, 1);
      this.publish([...entries, { window, projectId: conversation.project_id ?? null, layouts: {} }]);
    }
    this.updateConversation(conversation);
    return true;
  }

  /** A chat whose own read failed joins with what its opener knew; its read later fills in the rest. */
  private pinWindowNow(input: WorkspaceWindowInput, evict: string | null): boolean {
    const entries = this.snapshot().entries.filter((entry) => entry.window.key !== evict);
    if (entries.some((entry) => retainedConversationId(entry.window) === input.entityId)) return true;
    this.publish([...entries, { window: newWorkspaceWindow(input, unplaced, 1, 1), projectId: null, layouts: {} }]);
    return true;
  }

  unpin(key: string): Promise<WorkspaceResult> { return this.execute({ type: 'unpin', key }); }
  private unpinNow(key: string): void {
    this.publish(this.snapshot().entries.filter((entry) => entry.window.key !== key));
  }

  updateConversation(conversation: Conversation): void {
    const entries = this.snapshot().entries;
    let changed = false;
    const next = entries.map((entry) => {
      if (retainedConversationId(entry.window) !== conversation.conversation_id) return entry;
      const title = conversation.title || entry.window.title;
      const mainChat = isAgentMainChat(conversation) || undefined;
      if (entry.projectId === (conversation.project_id ?? null) && entry.window.title === title
        && entry.window.agentId === conversation.agent_id && entry.window.status === conversation.status
        && entry.window.mainChat === mainChat) return entry;
      changed = true;
      return { ...entry, projectId: conversation.project_id ?? null, window: {
        ...entry.window, title, agentId: conversation.agent_id, status: conversation.status, mainChat,
      } };
    });
    if (changed) this.publish(next);
  }

  resolveAgent(key: string, conversation: Conversation): Promise<WorkspaceResult> {
    return this.execute({ type: 'resolve', key, conversationId: conversation.conversation_id }, async () => conversation);
  }
  private resolveAgentNow(key: string, conversation: Conversation): WorkspaceResult {
    const entries = this.snapshot().entries;
    const entry = entries.find((item) => item.window.key === key);
    if (!entry) return { ok: false, reason: 'missing-selection' };
    const existing = entries.find((item) => item !== entry
      && retainedConversationId(item.window) === conversation.conversation_id);
    if (existing) this.unpinNow(key);
    else {
      this.publish(entries.map((item) => item === entry ? { ...item, window: {
        ...item.window, resolvedConversationId: conversation.conversation_id,
        canonicalHref: `/chat/${encodeURIComponent(conversation.conversation_id)}`,
      } } : item));
      this.updateConversation(conversation);
    }
    return { ok: true, key: existing?.window.key ?? key };
  }

  /**
   * With the kept chats full, an admission that drops the least recently used minimized chat, never one that holds a
   * draft or a queued send. Nothing to drop adds the chat all the same.
   */
  private async roomWithoutUnsentWork(manager: WorkspaceManager): Promise<WorkspaceAdmission | undefined> {
    if (this.snapshot().entries.length < MAX_RETAINED_WORKSPACE_WINDOWS) return undefined;
    const { conversationHoldsUnsentWork } = await import('$lib/chat-v2/unsent-work');
    const kept = new Set(this.snapshot().entries.map((entry) => entry.window.key));
    const minimized = manager.snapshot().filter((window) => window.minimized && kept.has(window.key))
      .sort((a, b) => a.zOrder - b.zOrder);
    for (const window of minimized) {
      const id = retainedConversationId(window);
      if (id && await conversationHoldsUnsentWork(id)) continue;
      return { current: () => true, makeRoom: () => window.key };
    }
    return undefined;
  }

  /** Closing a filtered projection never removes another project's retained chat. */
  bind(manager: WorkspaceManager, projectId: string | null, legacyKey: string): () => void {
    void this.migrate(legacyKey, projectId);
    let applying = false;
    const binding = Symbol('workspace-binding');
    this.bindings.set(manager, binding);
    let active = true;
    const live = () => active && this.bindings.get(manager) === binding;
    const pending = new Map<string, Promise<WorkspaceOpenResult>>();
    const project = scopeKey(projectId);
    const matches = (entry: RetainedConversation) => !projectId || entry.projectId === projectId;
    const open = async (input: WorkspaceWindowInput, admission?: WorkspaceAdmission): Promise<WorkspaceOpenResult> => {
      const scope = this.scope;
      const existing = manager.snapshot().some((window) => input.kind === 'conversation'
        ? retainedConversationId(window) === input.entityId : window.key === `agent:${input.entityId}`);
      try {
        const room = admission ?? await this.roomWithoutUnsentWork(manager);
        const result = await this.execute(input.kind === 'agent'
          ? { type: 'open-agent', agentId: input.entityId, title: input.title, projectId, admission: room }
          : { type: 'pin', conversationId: input.entityId, select: true, admission: room, fallback: input });
        if (!live() || scope !== this.scope) return { status: 'failed', reason: 'scope-changed' };
        if (admission && !admission.current()) return { status: 'failed', reason: 'superseded' };
        if (!result.ok) return workspaceOpenFailure(result.reason ?? 'open-failed');
        if (!result.key) return { status: 'failed', reason: 'missing-key' };
        const projected = manager.snapshot().find((window) => window.key === result.key
          && (input.kind === 'conversation' ? retainedConversationId(window) === input.entityId
            : window.kind === 'agent' && window.entityId === input.entityId));
        if (!projected) return { status: 'failed', reason: 'not-projected' };
        if (projected.minimized) manager.restore(result.key);
        manager.focus(result.key);
        return { status: existing ? 'focused' : 'opened', key: result.key };
      } catch (error) {
        return { status: 'failed', reason: workspaceOpenErrorReason(error) };
      }
    };
    manager.setMembershipActions({
      open: (input, admission) => {
        // A page's admission is its own navigation's: it never joins another request for the same chat.
        if (admission) return open(input, admission);
        const id = `${this.scope}:${input.kind}:${input.entityId}`;
        const current = pending.get(id);
        if (current) return current;
        const request = open(input).finally(() => { if (pending.get(id) === request) pending.delete(id); });
        pending.set(id, request);
        return request;
      },
      close: async (key) => { await this.execute({ type: 'unpin', key }); },
      resolve: async (key, conversationId) => { await this.execute({ type: 'resolve', key, conversationId }); },
      adopt: async (input) => { await this.execute({ type: 'adopt', input }); },
    });
    const apply = () => {
      if (applying || !live()) return;
      applying = true;
      const entries = this.snapshot().entries.filter(matches);
      const current = manager.snapshot();
      const native = current.filter((window) => !isConversationWindow(window));
      // A chat this dashboard has no layout for yet is placed by its manager like any window it opens.
      const place = new Set<string>();
      const projected = entries.map((entry) => {
        const layout = entry.layouts[project] ?? current.find((item) => item.key === entry.window.key);
        if (!layout) place.add(entry.window.key);
        // Metadata and resolved identity belong to membership, not saved layout.
        return { ...entry.window, ...(layout ? layoutOf(layout) : {}) };
      });
      const windows = [...native, ...projected.map((window) => {
        const existing = current.find((item) => item.key === window.key);
        return existing ? {
          ...window, refreshToken: existing.refreshToken, focusRevision: existing.focusRevision,
          ...(manager.hasDashboardSnapshot() ? { minimized: existing.minimized } : {}),
        } : window;
      })];
      if (place.size > 0 || JSON.stringify(windows) !== JSON.stringify(manager.snapshot())) {
        manager.replaceProjection(windows, place);
      }
      applying = false;
    };
    const stopWorkspace = this.subscribe(apply);
    const stopManager = manager.subscribe(() => {
      if (applying || !live()) return;
      const windows = manager.persistentSnapshot().filter(isConversationWindow);
      let entries = this.snapshot().entries;
      for (const window of windows) {
        const existing = entries.find((entry) => entry.window.key === window.key && identity(entry.window) === identity(window));
        if (existing && matches(existing)) {
          const layout = { ...existing.window, ...layoutOf(window) };
          entries = entries.map((entry) => entry === existing ? {
            ...entry, layouts: { ...entry.layouts, [project]: layout },
          } : entry);
        }
      }
      if (JSON.stringify(entries) !== JSON.stringify(this.snapshot().entries)) {
        this.store.update((state) => ({ ...state, entries }));
        this.save();
      }
      apply();
    });
    return () => {
      if (live()) { manager.setMembershipActions(null); this.bindings.delete(manager); }
      active = false;
      pending.clear();
      stopManager(); stopWorkspace();
    };
  }
}

export const conversationWorkspace = new ConversationWorkspace();
