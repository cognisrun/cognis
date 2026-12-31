import type { DockOpenItem, DockOpenItemsResponse } from '$lib/types/api';
import type { WorkspaceDeviceClass, WorkspaceManager, WorkspaceWindowInput, WorkspaceWindowState } from './workspace';

/**
 * The dock's open items are one list per person and scope (the main dashboard, each project), the same on every device;
 * the server owns it (`/api/v1/user-preferences/dock-open-items`). Each device keeps only its layout: where a window
 * sits, its size, whether it is minimized, the phone bar's scroll. A device changes the list one item at a time (open,
 * touch, close), never by writing it whole, so two devices never undo each other. Other devices hear of a change on the
 * socket (`dock_open_items_changed`) and read the list again, as after a reconnect.
 *
 * `SharedOpenItems` is the list of one scope on this device: the server's newest list (by its revision; also kept in
 * browser storage for the first paint and offline use) with this device's changes the server has not answered yet on
 * top. `bindSharedOpenItems` keeps a workspace manager and the list in step.
 */

export type OpenItemAction = 'open' | 'touch' | 'close';

export interface OpenItemsTransport {
  list(projectId: string | null): Promise<DockOpenItemsResponse>;
  change(payload: { action: OpenItemAction; item: string; project_id?: string | null }): Promise<DockOpenItemsResponse>;
}

const SHARED_KINDS = new Set<string>(['conversation', 'agent', 'task', 'schedule', 'artifact', 'deliverable', 'shared']);
/** A touch waits this long for the next one: switching between windows sends one, for where the person stayed. */
export const OPEN_ITEM_TOUCH_DELAY_MS = 2000;

/** The item a window stands for in the shared list: an agent's main chat by its conversation once it has one. */
export function openItemKey(window: WorkspaceWindowState): string | null {
  if (window.ephemeral || !SHARED_KINDS.has(window.kind)) return null;
  if (window.kind === 'agent' && window.resolvedConversationId) return `conversation:${window.resolvedConversationId}`;
  return window.key;
}

const cacheKey = (email: string, projectId: string | null) =>
  `cognis.dock.open-items.v1:${encodeURIComponent(email.trim().toLowerCase())}:${projectId ? `project:${encodeURIComponent(projectId)}` : 'dashboard'}`;
const migratedKey = (email: string, projectId: string | null) => `${cacheKey(email, projectId)}:migrated`;

interface Operation {
  action: OpenItemAction;
  item: string;
  /** The list's revision right after the server applied it; null until it answered. */
  revision: number | null;
  /** Answered or refused, so it will not be sent again. */
  finished: Promise<void>;
  finish: () => void;
}

export interface OpenItemsView {
  /** Most recently active first: the server's list with this device's unanswered changes on top. */
  items: DockOpenItem[];
  /** The server's list has been read since this page loaded. */
  fresh: boolean;
}

function isNotFound(error: unknown): boolean {
  const status = (error as { status?: unknown } | null)?.status;
  return status === 404 || status === 422;
}

function placeholder(item: string, at: string): DockOpenItem {
  const [kind, ...rest] = item.split(':');
  return {
    item, kind: kind as DockOpenItem['kind'], id: rest.join(':'), opened_at: at, last_active_at: at,
    title: null, agent_id: null, main_chat: false,
  };
}

export class SharedOpenItems {
  private server: DockOpenItem[] = [];
  private revision = -1;
  private fresh = false;
  private pending: Operation[] = [];
  private sending: Promise<void> | null = null;
  private reading: Promise<void> | null = null;
  private rereadRequested = false;
  private readonly listeners = new Set<(view: OpenItemsView) => void>();
  private readonly touches = new Map<string, ReturnType<typeof setTimeout>>();
  private stopped = false;

  constructor(
    private readonly email: string,
    readonly projectId: string | null,
    private readonly transport: OpenItemsTransport,
    private readonly storage: Storage | null,
  ) {
    try {
      const cached = JSON.parse(storage?.getItem(cacheKey(email, projectId)) ?? 'null') as { items?: unknown } | null;
      if (Array.isArray(cached?.items)) this.server = cached.items.filter((item): item is DockOpenItem => typeof item?.item === 'string');
    } catch { /* A broken cache is an empty one: the server's list replaces it. */ }
  }

  /** Whether this device has merged its own open items into the shared list (once per person, scope and device). */
  get migrated(): boolean {
    try { return this.storage?.getItem(migratedKey(this.email, this.projectId)) === '1'; } catch { return false; }
  }

  /** The items the server listed when this device last heard from it, before this page read the list. */
  known(): ReadonlySet<string> {
    return new Set(this.server.map((item) => item.item));
  }

  view(): OpenItemsView {
    let items = [...this.server];
    const now = new Date().toISOString();
    // A touch waiting to be sent already counts here, so this device's order does not jump back meanwhile.
    const changes = [...this.pending, ...[...this.touches.keys()].map((item) => ({ action: 'touch' as const, item }))];
    for (const operation of changes) {
      const existing = items.find((item) => item.item === operation.item);
      if (operation.action === 'close') items = items.filter((item) => item.item !== operation.item);
      else if (existing || operation.action === 'open') {
        items = [{ ...(existing ?? placeholder(operation.item, now)), last_active_at: now }, ...items.filter((item) => item.item !== operation.item)];
      }
    }
    return { items, fresh: this.fresh };
  }

  subscribe(listener: (view: OpenItemsView) => void): () => void {
    this.listeners.add(listener);
    listener(this.view());
    return () => { this.listeners.delete(listener); };
  }

  /** Reads the list again; reads never overlap, and one asked for during a read follows it. */
  refresh(): Promise<void> {
    if (this.reading) { this.rereadRequested = true; return this.reading; }
    this.reading = this.transport.list(this.projectId)
      .then((response) => this.apply(response), () => undefined)
      .finally(() => {
        this.reading = null;
        if (this.rereadRequested && !this.stopped) { this.rereadRequested = false; void this.refresh(); }
      });
    return this.reading;
  }

  /** Opens and closes made here, sent in this order and shown as one change, so no item looks gone between them. */
  change(changes: { action: 'open' | 'close'; item: string }[]): void {
    for (const { item } of changes) this.cancelTouch(item);
    this.enqueue(changes);
  }

  /**
   * This device's own open items join the list, in order, as one change of the view; resolves once the server answered
   * or refused every one of them (across reconnects), and then remembers that this device has merged its items.
   */
  async migrate(items: readonly string[]): Promise<void> {
    const operations = this.enqueue(items.map((item) => ({ action: 'open' as const, item })));
    await Promise.all(operations.map((operation) => operation.finished));
    if (this.stopped) return;
    try { this.storage?.setItem(migratedKey(this.email, this.projectId), '1'); } catch { /* Storage is optional. */ }
  }

  /** The person is using an open item now; sent once they stay on it. */
  touch(item: string): void {
    this.cancelTouch(item);
    for (const [other, timer] of this.touches) { clearTimeout(timer); this.touches.delete(other); }
    if (!this.view().items.some((entry) => entry.item === item)) return;
    this.touches.set(item, setTimeout(() => {
      this.touches.delete(item);
      if (this.view().items.some((entry) => entry.item === item)) this.enqueue([{ action: 'touch', item }]);
    }, OPEN_ITEM_TOUCH_DELAY_MS));
  }

  /** Sends the changes a lost connection held back. */
  resume(): void { void this.drain(); }

  stop(): void {
    this.stopped = true;
    for (const timer of this.touches.values()) clearTimeout(timer);
    this.touches.clear();
    this.listeners.clear();
  }

  private cancelTouch(item: string): void {
    const timer = this.touches.get(item);
    if (timer) { clearTimeout(timer); this.touches.delete(item); }
  }

  private enqueue(changes: { action: OpenItemAction; item: string }[]): Operation[] {
    const operations = changes.map(({ action, item }) => {
      let finish = () => {};
      const finished = new Promise<void>((resolve) => { finish = resolve; });
      return { action, item, revision: null, finished, finish };
    });
    if (!operations.length) return operations;
    this.pending.push(...operations);
    this.publish();
    void this.drain();
    return operations;
  }

  /** Sends the changes one at a time, in order. */
  private drain(): Promise<void> {
    this.sending ??= this.send().finally(() => { this.sending = null; });
    return this.sending;
  }

  private async send(): Promise<void> {
    for (let next = this.nextUnsent(); next && !this.stopped; next = this.nextUnsent()) {
      const operation = next;
      try {
        const response = await this.transport.change({ action: operation.action, item: operation.item, project_id: this.projectId });
        operation.revision = response.revision;
        operation.finish();
        this.apply(response);
      } catch (error) {
        // Not something the person may have open (gone, or not theirs): the change is dropped, so the item leaves.
        if (isNotFound(error)) {
          this.pending = this.pending.filter((entry) => entry !== operation);
          operation.finish();
          this.publish();
          continue;
        }
        // Offline or failing: the change waits for the next resume.
        return;
      }
    }
  }

  private nextUnsent(): Operation | undefined {
    return this.pending.find((operation) => operation.revision === null);
  }

  /**
   * The server's list at `revision` replaces an older one, never a newer one (answers and reads can arrive out of
   * order), and holds every change of this device it answered with a revision up to it.
   */
  private apply(response: DockOpenItemsResponse): void {
    if (this.stopped) return;
    if (!this.fresh || response.revision > this.revision) {
      this.revision = response.revision;
      this.server = response.items;
      this.fresh = true;
      try {
        this.storage?.setItem(cacheKey(this.email, this.projectId), JSON.stringify({ items: this.server }));
      } catch { /* The cache is optional. */ }
    }
    this.pending = this.pending.filter((operation) => operation.revision === null || operation.revision > this.revision);
    this.publish();
  }

  private publish(): void {
    const view = this.view();
    for (const listener of [...this.listeners]) listener(view);
  }
}

/** What a device that did not open an item shows for it until the item's own page or window says more. */
export function openItemWindowInput(item: DockOpenItem): WorkspaceWindowInput {
  const kind = item.kind;
  const route = kind === 'conversation' ? 'chat' : kind === 'task' ? 'tasks' : kind === 'schedule' ? 'schedules' : kind === 'agent' ? null : kind === 'shared' ? 'library/shared' : 'd';
  const fallback: Record<DockOpenItem['kind'], string> = {
    conversation: 'Conversation', agent: 'Main chat', task: 'Task', schedule: 'Schedule', artifact: 'Document', deliverable: 'Document',
    shared: 'Shared document',
  };
  return {
    kind,
    entityId: item.id,
    title: item.title || fallback[kind],
    status: null,
    agentId: item.agent_id,
    mainChat: item.main_chat || undefined,
    canonicalHref: route ? `/${route}/${encodeURIComponent(item.id)}` : `/chat/new?agent=${encodeURIComponent(item.id)}`,
  };
}

/**
 * Keeps a workspace manager and the shared list in step. What the person opens or closes here goes to the list; what
 * another device opened arrives here (minimized on a larger screen, so nothing covers the person's work) and what it
 * closed leaves. What arrives from the list is never sent back as this device's own change. The first time a device
 * does this for a scope, the items it had open on its own join the list, except child conversations (`isChild`): an
 * agent's managed conversation is a step inside its parent's item, and one kept here as its own item leaves.
 *
 * An item the list lets go of (its cap, or a close on another device) leaves this device too, unless its chat holds a
 * draft or a queued send (`holdsUnsentWork`): that stays until the input is sent or cleared, so nothing typed is lost.
 */
export function bindSharedOpenItems(
  manager: WorkspaceManager,
  shared: SharedOpenItems,
  device: () => WorkspaceDeviceClass,
  isChild: (conversationId: string) => Promise<boolean> = async () => false,
  holdsUnsentWork: (window: WorkspaceWindowState) => Promise<boolean> = async () => false,
): () => void {
  let previous = new Map<string, WorkspaceWindowState>();
  let top: string | null = null;
  let reconciled = false;
  let reconciling = false;
  let stopped = false;
  // Items the list brought that the manager is still adding (a chat waits for its membership's queue).
  const arriving = new Set<string>();

  const localKeys = () => new Map(manager.snapshot().flatMap((window) => {
    const key = openItemKey(window);
    return key ? [[key, window] as const] : [];
  }));

  const follow = (items: DockOpenItem[]) => {
    const listed = new Set(items.map((item) => item.item));
    const local = localKeys();
    for (const [key, window] of local) {
      if (listed.has(key)) continue;
      if (window.kind !== 'conversation' && window.kind !== 'agent') { void manager.close(window.key); continue; }
      void holdsUnsentWork(window).catch(() => true).then((holds) => {
        if (!holds && !stopped && !shared.view().items.some((item) => item.item === key)) void manager.close(window.key);
      });
    }
    for (const item of [...items].reverse()) {
      const window = local.get(item.item);
      // New here, or known here with less than the list knows (whose main chat it is).
      if (window && !(item.main_chat && !window.mainChat) && !(item.agent_id && !window.agentId)) continue;
      if (!window) arriving.add(item.item);
      void manager.adopt(openItemWindowInput(item)).finally(() => {
        arriving.delete(item.item);
        // The list may have let it go while it was being added: it leaves again, and nothing is sent.
        const added = localKeys().get(item.item);
        if (added && !stopped && !shared.view().items.some((entry) => entry.item === item.item)) void manager.close(added.key);
      });
    }
    if (device() === 'phone') {
      const windows = localKeys();
      manager.orderByRecency(items.flatMap((item) => windows.get(item.item)?.key ?? []));
    }
  };

  // What this device last heard from the server, and what it had open when this page started.
  const known = shared.known();
  const atBind = new Set(localKeys().keys());

  // The first answer from the server: this device's own items join the list once (all in one change, so none is taken
  // for closed while the others are queued), an item the list had and lost while this device was away leaves here, an
  // item opened here meanwhile joins, and the rest arrives.
  const reconcile = (items: DockOpenItem[], children: ReadonlySet<string>) => {
    const listed = new Set(items.map((item) => item.item));
    // Oldest first, so the most recent here is also the most recent in the list.
    const own = [...localKeys().entries()].filter(([key]) => !listed.has(key)).sort(([, a], [, b]) => a.zOrder - b.zOrder);
    const migrating = !shared.migrated;
    const joining = own
      .filter(([key]) => !children.has(key) && (migrating || !known.has(key) || !atBind.has(key)))
      .map(([key]) => key);
    for (const [key, window] of own) if (!joining.includes(key)) void manager.close(window.key);
    if (migrating) void shared.migrate(joining);
    else shared.change(joining.map((item) => ({ action: 'open', item })));
  };

  // The child conversations among the items this device kept on its own, before it merges them into the list.
  const strays = async (): Promise<Set<string>> => {
    if (shared.migrated) return new Set();
    const found = await Promise.all([...atBind].map(async (key) => (
      key.startsWith('conversation:') && await isChild(key.slice('conversation:'.length)).catch(() => false) ? key : null)));
    return new Set(found.filter((key): key is string => key !== null));
  };

  const stopView = shared.subscribe((view) => {
    if (stopped || !view.fresh) return;
    if (reconciled) { follow(view.items); return; }
    if (reconciling) return;
    reconciling = true;
    void strays().then((children) => {
      if (stopped) return;
      reconciled = true;
      reconcile(shared.view().items, children);
      follow(shared.view().items);
    });
  });

  const stopManager = manager.subscribe(() => {
    if (stopped) return;
    const current = localKeys();
    const opened = new Set<string>();
    const changes: { action: 'open' | 'close'; item: string }[] = [];
    const leaving: string[] = [];
    if (reconciled) {
      const listed = new Set(shared.view().items.map((item) => item.item));
      // Closed here first, then opened here: a full device lets one go for the next, so the server need not.
      for (const key of previous.keys()) if (!current.has(key) && listed.has(key)) changes.push({ action: 'close', item: key });
      for (const [key, window] of current) {
        if (previous.has(key) || listed.has(key)) continue;
        if (arriving.has(key)) leaving.push(window.key);
        else { opened.add(key); changes.push({ action: 'open', item: key }); }
      }
    }
    previous = current;
    if (changes.length) shared.change(changes);
    for (const key of leaving) void manager.close(key);
    // The window the person works in (the page on a phone) is the one in use.
    const front = [...current.entries()].filter(([, window]) => !window.minimized).sort(([, a], [, b]) => b.zOrder - a.zOrder)[0]?.[0] ?? null;
    if (front !== top) {
      top = front;
      if (front && reconciled && !opened.has(front)) shared.touch(front);
    }
  });

  void shared.refresh();
  return () => { stopped = true; stopView(); stopManager(); };
}
