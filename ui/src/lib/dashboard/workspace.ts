import { get, writable, type Readable } from 'svelte/store';
import type { DeliverableIcon } from '$lib/types/api';

export type WorkspaceDeviceClass = 'desktop' | 'tablet' | 'phone';
/** `shared`: a document of another instance, by the item that it was shared as. */
export type WorkspaceEntityKind = 'conversation' | 'agent' | 'task' | 'schedule' | 'attention' | 'artifact' | 'deliverable' | 'shared';
export type WorkspaceDocumentKind = Extract<WorkspaceEntityKind, 'artifact' | 'deliverable' | 'shared'>;

/** Whether a window shows a document, which has its own width, title bar controls and scroll position. */
export function isDocumentKind(kind: WorkspaceEntityKind): kind is WorkspaceDocumentKind {
  return kind === 'artifact' || kind === 'deliverable' || kind === 'shared';
}
export type WorkspacePreset = 'center' | 'left' | 'right' | 'maximize' | 'restore';
export type WorkspaceSnapTarget = 'left' | 'right' | 'maximize';

export interface WorkspaceSafeRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface WorkspaceRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface WorkspaceWindowInput {
  kind: WorkspaceEntityKind;
  entityId: string;
  title: string;
  status?: string | null;
  canonicalHref: string;
  agentId?: string | null;
  /** A deliverable window's identity icon; the dock shows it instead of an agent avatar. */
  icon?: DeliverableIcon | null;
  /** The app whose entry document a document window shows; reported by the document on load, whichever way it was opened. */
  appConfigurationId?: string | null;
  /** A document window's sidebar, shown or hidden by the window's panel toggle; it follows the window through revisions. */
  sidebarOpen?: boolean;
  /** A document window's Contents, opened or closed by the reader in that window; kept with the window like its sidebar. */
  contentsOpen?: boolean;
  /** A document that asks for the full width (`canvas: wide` or a dashboard); reported by the document on load. */
  wideContent?: boolean;
  ephemeral?: boolean;
  /** A chat that is its agent's main chat: the dock shows it as the agent, whatever else it knows about the agent. */
  mainChat?: boolean;
}

/** `default`: the window keeps the width of its text column; `user`: the user resized it and it keeps its size. */
export type WorkspaceSizing = 'default' | 'user';

/** A window's inner side panels: whether one is shown and how much wider the window grew for it. */
export interface WorkspaceSidebarState {
  open: boolean;
  extraWidth: number;
}

export interface WorkspaceWindowState extends WorkspaceWindowInput {
  key: string;
  rect: WorkspaceRect;
  restoreRect: WorkspaceRect | null;
  sizing: WorkspaceSizing;
  maximized: boolean;
  /** Snapped to one half of the safe area. */
  snap: 'left' | 'right' | null;
  sidebar: WorkspaceSidebarState;
  /** Where the manager placed the window; it follows the safe area while the window is still there. */
  defaultRect: WorkspaceRect | null;
  minimized: boolean;
  zOrder: number;
  switcherOrder: number;
  refreshToken: number;
  focusRevision: number;
  resolvedConversationId?: string | null;
}

/** Opaque manager-owned gesture, never persisted or projected. */
export interface WorkspaceInteraction {
  readonly key: string;
  readonly id: symbol;
}

export interface WorkspaceInteractionPreview {
  rect: WorkspaceRect;
  /** The snap the move would end in now; the pointer has pushed past the edge or dwelled at it. */
  snapTarget: WorkspaceSnapTarget | null;
  /** While the pointer rests at an edge without the snap met: ms until the dwell completes. */
  snapPendingMs: number | null;
}

interface GeometryInteraction {
  kind: 'move' | 'resize';
  expected: WorkspaceWindowState;
  startX: number;
  startY: number;
  /** Where the pointer went down; only a move up from there can end in maximize. */
  initialY: number;
  origin: WorkspaceRect;
  pointerRatioX: number;
  titleOffsetY: number;
  detached: boolean;
  lastPointer: { x: number; y: number } | null;
  /** Since when the pointer has rested in the edge zone of `target`. */
  dwell: { target: WorkspaceSnapTarget; since: number } | null;
  preview: WorkspaceInteractionPreview | null;
}

function sameRect(left: WorkspaceRect | null, right: WorkspaceRect | null): boolean {
  return left === right || !!left && !!right
    && left.x === right.x && left.y === right.y
    && left.width === right.width && left.height === right.height;
}

interface PersistedWorkspaceState {
  version: 1;
  windows: WorkspaceWindowState[];
}

export type WorkspaceOpenResult =
  | { status: 'opened' | 'focused'; key: string }
  | { status: 'failed'; reason: string };
export type WorkspaceRestoreResult = { status: 'restored'; key: string };
export type WorkspaceSwitcherPlacement = 'before' | 'after';
export type WorkspaceDashboardActionResult =
  | { status: 'minimized'; count: number }
  | { status: 'empty'; count: 0 }
  | { status: 'restored'; count: number }
  | { status: 'inactive'; count: 0 };

const MIN_WIDTH = 360;
const MIN_HEIGHT = 320;
/**
 * The windows a workspace keeps, minimized ones included. They cost nothing while minimized (their body is not
 * mounted), so this is only a bound on the saved set: the least recently used minimized window leaves when it is full.
 * Keep it equal to `MAX_DOCK_OPEN_ITEMS` in cognis/api/models.py, the shared list's cap.
 */
export const MAX_RETAINED_WORKSPACE_WINDOWS = 30;

/**
 * How many windows a screen shows at once. More only cost rendering, so it follows the width (about one window per
 * 220 px, 3 to 8): 6 on an iPad at 1366 px. Minimized windows do not count.
 */
export function visibleWindowLimit(width: number): number {
  return Math.max(3, Math.min(8, Math.floor(width / 220)));
}

/**
 * How a page claims its place in the open set (the phone's dock bar): nothing is added once the navigation that asked
 * is superseded, and a full set makes room in the same step that adds it, never before.
 */
export interface WorkspaceAdmission {
  current(): boolean;
  /** The key of the window that makes room, chosen among `windows` when the add commits; null adds nothing. */
  makeRoom(windows: readonly WorkspaceWindowState[]): string | null;
}
export const WORKSPACE_SNAP_THRESHOLD = 28;
/** A move snaps when the pointer (not the window edge) is within this many px of the edge and rests there, or pushes past it. */
export const WORKSPACE_SNAP_EDGE = 8;
export const WORKSPACE_SNAP_DWELL_MS = 250;
export const WORKSPACE_DOCK_GAP = 12;

export function workspaceSafeRectFromContent(
  bounds: { top: number; right: number; bottom: number; left: number },
  contentPadding: { top: number; right: number; bottom: number; left: number },
  shellTop: number,
  viewportWidth: number,
  horizontalPadding = 12,
): WorkspaceSafeRect {
  const top = Math.max(bounds.top + contentPadding.top, shellTop);
  const left = Math.max(bounds.left + contentPadding.left, 0) + horizontalPadding;
  const right = Math.min(bounds.right - contentPadding.right, viewportWidth) - horizontalPadding;
  const bottom = bounds.bottom - contentPadding.bottom;
  return {
    x: left,
    y: top,
    width: Math.max(0, right - left),
    height: Math.max(0, bottom - top),
  };
}

export function workspaceSafeRectWithDock(
  safe: WorkspaceSafeRect,
  dockHeight: number,
  gap = WORKSPACE_DOCK_GAP,
): WorkspaceSafeRect {
  if (dockHeight <= 0) return { ...safe };
  return {
    ...safe,
    height: Math.max(0, safe.height - dockHeight - gap),
  };
}

export function workspaceSafeRectAboveDock(
  safe: WorkspaceSafeRect,
  dockTop: number | null,
  gap = WORKSPACE_DOCK_GAP,
): WorkspaceSafeRect {
  if (dockTop === null) return { ...safe };
  const safeBottom = safe.y + safe.height;
  const reservedBottom = Math.min(safeBottom, dockTop - gap);
  return {
    ...safe,
    height: Math.max(0, reservedBottom - safe.y),
  };
}

/** A project dashboard keeps its open items apart from the main dashboard's. */
export function projectWorkspaceStorageKey(userEmail: string, projectId: string): string {
  return `cognis-project-workspace:${encodeURIComponent(userEmail)}:${encodeURIComponent(projectId)}`;
}

export function dashboardWorkspaceStorageKey(userEmail: string | null | undefined): string {
  return `cognis.dashboard.workspace.v1:${encodeURIComponent(userEmail?.trim().toLowerCase() || 'anonymous')}`;
}

export function workspaceDeviceClass(width: number, coarsePointer: boolean): WorkspaceDeviceClass {
  if (width < 768) return 'phone';
  if (width < 1024 || coarsePointer) return 'tablet';
  return 'desktop';
}

/** Geometry validated against no particular screen: nothing is clamped. */
const UNBOUNDED_RECT: WorkspaceSafeRect = { x: 0, y: 0, width: Number.MAX_SAFE_INTEGER, height: Number.MAX_SAFE_INTEGER };

/**
 * The edge zone the pointer is in. It snaps at once when it has reached the edge itself (`pushed`) and otherwise
 * after resting in the zone for `WORKSPACE_SNAP_DWELL_MS`. Maximize needs a deliberate move up into the top zone
 * (`movedUp`), so a sideways drag of a window that sits at the top never maximizes it.
 */
export function workspaceSnapZone(
  clientX: number,
  clientY: number,
  safe: WorkspaceSafeRect,
  movedUp = true,
): { target: WorkspaceSnapTarget; pushed: boolean } | null {
  const edge = WORKSPACE_SNAP_EDGE;
  const right = safe.x + safe.width;
  if (movedUp && clientY <= safe.y + edge) return { target: 'maximize', pushed: clientY <= safe.y };
  if (clientX <= safe.x + edge) return { target: 'left', pushed: clientX <= safe.x };
  if (clientX >= right - edge) return { target: 'right', pushed: clientX >= right };
  return null;
}

export function workspaceKey(kind: WorkspaceEntityKind, entityId: string): string {
  return `${kind}:${entityId}`;
}

export function activeWorkspaceWindowKey(
  windows: readonly WorkspaceWindowState[],
): string | null {
  return windows
    .filter((window) => !window.minimized)
    .reduce<WorkspaceWindowState | null>((active, window) => (
      !active || window.zOrder > active.zOrder ? window : active
    ), null)?.key ?? null;
}

export function workspaceKeyboardOwner(
  windows: readonly WorkspaceWindowState[],
  workspaceVisible: boolean,
  blockingOverlayActive: boolean,
): string | null {
  if (!workspaceVisible || blockingOverlayActive) return null;
  return activeWorkspaceWindowKey(windows);
}

export interface WorkspaceEscapeTarget {
  handleEscape(): boolean;
}

export function dispatchWorkspaceEscape(
  manager: WorkspaceManager,
  targets: Readonly<Record<string, WorkspaceEscapeTarget | undefined>>,
  workspaceVisible: boolean,
  blockingOverlayActive: boolean,
): boolean {
  if (!workspaceVisible || blockingOverlayActive) return false;
  const key = manager.focusedTopVisibleKey();
  if (!key) return false;
  if (targets[key]?.handleEscape()) return true;
  manager.close(key);
  return true;
}

export function clampWorkspaceRect(
  rect: WorkspaceRect,
  safe: WorkspaceSafeRect,
): WorkspaceRect {
  const minWidth = Math.min(MIN_WIDTH, safe.width);
  const minHeight = Math.min(MIN_HEIGHT, safe.height);
  const width = Math.min(safe.width, Math.max(minWidth, rect.width));
  const height = Math.min(safe.height, Math.max(minHeight, rect.height));
  return {
    x: Math.min(safe.x + safe.width - width, Math.max(safe.x, rect.x)),
    y: Math.min(safe.y + safe.height - height, Math.max(safe.y, rect.y)),
    width,
    height,
  };
}

/**
 * The width a window needs for its text column at its default size: the measured `70ch` reading measure plus
 * the window chrome around it. The layer measures them at the live font sizes; these are the values at the
 * default text size, used until it has.
 */
export interface WorkspaceContentWidths {
  /** Chats and tasks: the chat message measure. */
  conversation: number;
  /** A standard document: the Rich markdown measure. */
  document: number;
  /** Schedules and attention items: short forms. */
  compact: number;
}

export const DEFAULT_WORKSPACE_CONTENT_WIDTHS: WorkspaceContentWidths = {
  conversation: 688,
  document: 720,
  compact: 560,
};
export const WORKSPACE_PLACEMENT_GAP = 12;
export const WORKSPACE_CASCADE_OFFSET = 24;
/** New windows open this far below the safe top, clear of the maximize snap zone. */
export const WORKSPACE_TOP_INSET = WORKSPACE_SNAP_THRESHOLD;

function sameWidths(left: WorkspaceContentWidths, right: WorkspaceContentWidths): boolean {
  return left.conversation === right.conversation && left.document === right.document && left.compact === right.compact;
}

/** The default width of a window; a wide document takes the full safe width. */
export function workspaceContentWidth(
  window: Pick<WorkspaceWindowInput, 'kind' | 'wideContent'>,
  widths: WorkspaceContentWidths,
  safe: WorkspaceSafeRect,
): number {
  const width = isDocumentKind(window.kind)
    ? (window.wideContent ? safe.width : widths.document)
    : window.kind === 'schedule' || window.kind === 'attention'
      ? widths.compact
      : widths.conversation;
  return Math.min(safe.width, width);
}

/** A window of this width centred in the safe area, from below the maximize snap zone to the bottom. */
export function workspaceCenteredRect(safe: WorkspaceSafeRect, width: number): WorkspaceRect {
  const fitted = Math.min(safe.width, width);
  const inset = safe.height - WORKSPACE_TOP_INSET >= MIN_HEIGHT ? WORKSPACE_TOP_INSET : 0;
  return {
    x: Math.round(safe.x + (safe.width - fitted) / 2), y: safe.y + inset, width: fitted, height: safe.height - inset,
  };
}

export interface WorkspacePlacement {
  rect: WorkspaceRect;
  /** A new rect for the one window already open, when the pair or edge stack moves it. */
  existing: WorkspaceRect | null;
}

/**
 * Where a new window of `width` opens beside the visible windows (bottom to top). The first is centred. A
 * second goes beside the first, centred as a pair, when both fit; otherwise the first moves to the left edge
 * and the second opens at the right edge. The first moves only while it is still where the manager placed it
 * (`firstPlaced`); a window the user moved or resized keeps its rect, and the second opens at the edge away
 * from it. Later windows open centred and cascade.
 */
export function workspacePlacement(
  safe: WorkspaceSafeRect,
  visible: readonly WorkspaceRect[],
  width: number,
  firstPlaced = true,
): WorkspacePlacement {
  const centered = workspaceCenteredRect(safe, width);
  if (visible.length === 0) return { rect: centered, existing: null };
  if (visible.length === 1) {
    const first = visible[0];
    const right = { ...centered, x: safe.x + safe.width - centered.width };
    if (!firstPlaced) {
      const firstCentre = first.x + first.width / 2;
      return { rect: firstCentre < safe.x + safe.width / 2 ? right : { ...centered, x: safe.x }, existing: null };
    }
    const pairWidth = first.width + WORKSPACE_PLACEMENT_GAP + centered.width;
    if (pairWidth <= safe.width) {
      const left = Math.round(safe.x + (safe.width - pairWidth) / 2);
      return {
        rect: { ...centered, x: left + first.width + WORKSPACE_PLACEMENT_GAP },
        existing: { ...first, x: left },
      };
    }
    return { rect: right, existing: { ...first, x: safe.x } };
  }
  const offset = (visible.length - 2) * WORKSPACE_CASCADE_OFFSET;
  return {
    rect: clampWorkspaceRect({
      x: centered.x + offset,
      y: centered.y + offset,
      width: centered.width,
      height: centered.height - offset,
    }, safe),
    existing: null,
  };
}

/** The rect `delta` wider (or narrower), moved left as far as needed to stay in the safe area. */
export function workspaceGrownRect(
  rect: WorkspaceRect,
  delta: number,
  safe: WorkspaceSafeRect,
): WorkspaceRect {
  const width = Math.max(Math.min(MIN_WIDTH, safe.width), Math.min(safe.width, rect.width + delta));
  return { ...rect, width, x: Math.max(safe.x, Math.min(rect.x, safe.x + safe.width - width)) };
}

export function workspacePresetRect(
  preset: Exclude<WorkspacePreset, 'restore'>,
  safe: WorkspaceSafeRect,
  device: WorkspaceDeviceClass,
): WorkspaceRect {
  if (preset === 'maximize') return { ...safe };
  if (preset === 'left') {
    return clampWorkspaceRect({ ...safe, width: safe.width / 2 }, safe);
  }
  if (preset === 'right') {
    return clampWorkspaceRect({
      ...safe,
      x: safe.x + safe.width / 2,
      width: safe.width / 2,
    }, safe);
  }
  return device === 'tablet' ? { ...safe } : workspaceCenteredRect(safe, DEFAULT_WORKSPACE_CONTENT_WIDTHS.conversation);
}

const CLOSED_SIDEBAR: WorkspaceSidebarState = { open: false, extraWidth: 0 };

function cloneWindows(windows: WorkspaceWindowState[]): WorkspaceWindowState[] {
  return windows.map((window) => ({
    ...window,
    rect: { ...window.rect },
    restoreRect: window.restoreRect ? { ...window.restoreRect } : null,
    // Layouts saved before windows recorded their side panels have none open.
    sidebar: { ...CLOSED_SIDEBAR, ...window.sidebar },
    defaultRect: window.defaultRect ? { ...window.defaultRect } : null,
  }));
}

/**
 * A window as it is saved: as wide as without its side panel, and with whether that panel is open. After a reload
 * the panel reports its width again and grows the window by the same rule as when it opened. Every store of window
 * layouts saves this.
 */
export function workspaceWindowAtRest<T extends WorkspaceWindowState>(window: T): T {
  return {
    ...window,
    rect: { ...window.rect, width: window.rect.width - (window.sidebar?.extraWidth ?? 0) },
    sidebar: { open: window.sidebar?.open ?? false, extraWidth: 0 },
  };
}

/** The state of a window the manager has just placed at `rect`. */
export function newWorkspaceWindow(
  input: WorkspaceWindowInput,
  rect: WorkspaceRect,
  zOrder: number,
  switcherOrder: number,
): WorkspaceWindowState {
  return {
    ...input,
    key: workspaceKey(input.kind, input.entityId),
    status: input.status ?? null,
    rect: { ...rect },
    restoreRect: null,
    sizing: 'default',
    maximized: false,
    snap: null,
    sidebar: { ...CLOSED_SIDEBAR },
    defaultRect: { ...rect },
    minimized: false,
    zOrder,
    switcherOrder,
    refreshToken: 0,
    focusRevision: 1,
  };
}

function raiseWorkspaceWindows(
  windows: WorkspaceWindowState[],
  key: string,
  incrementFocusRevision: boolean,
): WorkspaceWindowState[] {
  const zOrderByKey = new Map(
    [
      ...windows
        .filter((window) => window.key !== key)
        .sort((left, right) => left.zOrder - right.zOrder),
      ...windows.filter((window) => window.key === key),
    ].map((window, index) => [window.key, index + 1]),
  );
  // Window array order owns stable mounted DOM identity. Visual stacking is
  // z-index-only, so focusing must not move a scrollable subtree in the DOM.
  return windows.map((window) => ({
    ...window,
    zOrder: zOrderByKey.get(window.key) ?? window.zOrder,
    focusRevision: incrementFocusRevision && window.key === key
      ? window.focusRevision + 1
      : window.focusRevision,
  }));
}

function isFiniteRect(value: unknown): value is WorkspaceRect {
  if (!value || typeof value !== 'object') return false;
  const rect = value as Record<string, unknown>;
  return ['x', 'y', 'width', 'height'].every((field) => (
    typeof rect[field] === 'number' && Number.isFinite(rect[field])
  ));
}

function optionalString(value: unknown): string | null {
  return typeof value === 'string' && value.length <= 500 ? value : null;
}

function safeCanonicalHref(value: unknown): string | null {
  if (
    typeof value !== 'string'
    || !value.startsWith('/')
    || value.startsWith('//')
    || value.includes('\\')
    || value.length > 1000
  ) return null;
  try {
    const base = new URL('https://cognis.invalid/');
    const parsed = new URL(value, base);
    if (parsed.origin !== base.origin) return null;
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return null;
  }
}

function persistedWindow(
  value: unknown,
  safeRect: WorkspaceSafeRect,
  fallbackSwitcherOrder: number,
): WorkspaceWindowState | null {
  if (!value || typeof value !== 'object') return null;
  const item = value as Record<string, unknown>;
  if (
    !(item.kind === 'conversation' || item.kind === 'agent' || item.kind === 'task'
      || item.kind === 'schedule' || item.kind === 'artifact' || item.kind === 'deliverable' || item.kind === 'shared')
    || typeof item.entityId !== 'string'
    || !item.entityId
    || item.entityId.length > 500
    || typeof item.title !== 'string'
    || !item.title
    || item.title.length > 500
    || safeCanonicalHref(item.canonicalHref) === null
    || !isFiniteRect(item.rect)
  ) return null;
  const kind = item.kind;
  const entityId = item.entityId;
  const restoreRect = item.restoreRect === null
    ? null
    : isFiniteRect(item.restoreRect)
      ? clampWorkspaceRect(item.restoreRect, safeRect)
      : null;
  // Layouts saved before windows recorded their sizing keep their rect as the user's and are never refit.
  const sizing: WorkspaceSizing = item.sizing === 'default' ? 'default' : 'user';
  return {
    kind,
    entityId,
    key: workspaceKey(kind, entityId),
    title: item.title,
    status: optionalString(item.status),
    canonicalHref: safeCanonicalHref(item.canonicalHref)!,
    agentId: optionalString(item.agentId),
    rect: clampWorkspaceRect(item.rect, safeRect),
    restoreRect,
    sizing,
    maximized: item.maximized === true,
    snap: item.snap === 'left' || item.snap === 'right' ? item.snap : null,
    // Saved without the panel's growth (see `workspaceWindowAtRest`); the panel grows the window once it reports.
    sidebar: { open: (item.sidebar as { open?: unknown } | null | undefined)?.open === true, extraWidth: 0 },
    defaultRect: sizing === 'default' && isFiniteRect(item.defaultRect) ? { ...item.defaultRect } : null,
    // A document window's own panels: Details and Contents reopen as the reader left them.
    ...(item.sidebarOpen === true ? { sidebarOpen: true } : {}),
    ...(item.contentsOpen === true ? { contentsOpen: true } : {}),
    ...(item.mainChat === true ? { mainChat: true } : {}),
    // Kept so that a window left minimized, whose document is not mounted to report it, stays its app's.
    ...(optionalString(item.appConfigurationId) ? { appConfigurationId: optionalString(item.appConfigurationId) } : {}),
    minimized: item.minimized === true,
    zOrder: typeof item.zOrder === 'number' && Number.isFinite(item.zOrder)
      ? Math.max(1, Math.round(item.zOrder))
      : 1,
    switcherOrder: typeof item.switcherOrder === 'number' && Number.isFinite(item.switcherOrder)
      ? Math.max(1, Math.round(item.switcherOrder))
      : fallbackSwitcherOrder,
    refreshToken: 0,
    focusRevision: 1,
    resolvedConversationId: optionalString(item.resolvedConversationId),
  };
}

export function serializeWorkspaceWindows(
  windows: readonly WorkspaceWindowState[],
): string {
  const state: PersistedWorkspaceState = {
    version: 1,
    windows: cloneWindows(windows.filter((window) => !window.ephemeral)).map((window) => ({
      ...workspaceWindowAtRest(window),
      // Fetched with the document on mount; not a persisted preference.
      icon: undefined,
      wideContent: undefined,
      refreshToken: 0,
      focusRevision: 1,
    })),
  };
  return JSON.stringify(state);
}

export function parseWorkspaceWindows(
  serialized: string | null,
  safeRect: WorkspaceSafeRect,
): WorkspaceWindowState[] {
  if (!serialized) return [];
  try {
    const state = JSON.parse(serialized) as { version?: unknown; windows?: unknown };
    if (state.version !== 1 || !Array.isArray(state.windows)) return [];
    const byKey = new Map<string, { window: WorkspaceWindowState; storedIndex: number }>();
    for (const [storedIndex, value] of state.windows
      .slice(0, MAX_RETAINED_WORKSPACE_WINDOWS)
      .entries()) {
      const window = persistedWindow(value, safeRect, storedIndex + 1);
      if (window && !byKey.has(window.key)) byKey.set(window.key, { window, storedIndex });
    }
    const normalizedZOrder = [...byKey.values()]
      .sort((left, right) => left.window.zOrder - right.window.zOrder || left.storedIndex - right.storedIndex)
      .map(({ window, storedIndex }, index) => ({
        window: { ...window, zOrder: index + 1 },
        storedIndex,
      }));
    return normalizedZOrder
      .sort((left, right) => (
        left.window.switcherOrder - right.window.switcherOrder || left.storedIndex - right.storedIndex
      ))
      .map(({ window }, index) => ({ ...window, switcherOrder: index + 1 }));
  } catch {
    return [];
  }
}

export class WorkspaceManager implements Readable<WorkspaceWindowState[]> {
  private readonly closeGuards = new Map<string, () => boolean>();

  registerCloseGuard(key: string, guard: () => boolean): () => void {
    this.closeGuards.set(key, guard);
    return () => {
      if (this.closeGuards.get(key) === guard) this.closeGuards.delete(key);
    };
  }

  private readonly interactions = new Map<WorkspaceInteraction, GeometryInteraction>();
  private reconcilingSafeRect = false;
  private membership: {
    open(input: WorkspaceWindowInput, admission?: WorkspaceAdmission): Promise<WorkspaceOpenResult>;
    close(key: string): Promise<void>;
    resolve(key: string, conversationId: string): Promise<void>;
    adopt(input: WorkspaceWindowInput): Promise<void>;
  } | null = null;
  setMembershipActions(actions: WorkspaceManager['membership']): void { this.membership = actions; }
  async requestOpen(input: WorkspaceWindowInput, admission?: WorkspaceAdmission): Promise<WorkspaceOpenResult> {
    if (this.membership && (input.kind === 'conversation' || input.kind === 'agent')) {
      return this.membership.open(input, admission);
    }
    return this.open(input, admission);
  }
  private readonly closedListeners = new Set<(window: WorkspaceWindowState) => void>();
  /** Calls `listener` for every window that leaves the open set, until the returned stop. */
  whenClosed(listener: (window: WorkspaceWindowState) => void): () => void {
    this.closedListeners.add(listener);
    return () => { this.closedListeners.delete(listener); };
  }
  private notifyClosed(window: WorkspaceWindowState): void {
    this.onClosed?.(window);
    for (const listener of [...this.closedListeners]) listener(window);
  }
  private readonly store = writable<WorkspaceWindowState[]>([]);
  // This is intentionally session-only. Any explicit window action clears it so the
  // dashboard control never revives a window after the workspace has changed.
  private dashboardSnapshot: { visibleKeys: string[]; focusedKey: string | null } | null = null;
  private contentWidths: WorkspaceContentWidths = DEFAULT_WORKSPACE_CONTENT_WIDTHS;
  // The width each window's shown side panels take, as last reported by its content; session-only.
  private readonly panelWidths = new Map<string, number>();
  // When each window last came to the front or arrived. A window another surface adds can carry any z-order, so the
  // least recently used one is read from here, not from `zOrder`.
  private readonly usedAt = new Map<string, number>();
  private useClock = 0;

  constructor(
    private device: WorkspaceDeviceClass,
    private safeRect: WorkspaceSafeRect,
    private readonly onClosed?: (window: WorkspaceWindowState) => void,
    private readonly onVisibilityChanged?: (
      window: WorkspaceWindowState,
      visible: boolean,
    ) => void,
  ) {
    this.store.subscribe((windows) => {
      const front = activeWorkspaceWindowKey(windows);
      // Windows that arrive together (a restored workspace) were last used in the order they are stacked.
      for (const window of windows.filter((item) => !this.usedAt.has(item.key)).sort((a, b) => a.zOrder - b.zOrder)) {
        this.usedAt.set(window.key, ++this.useClock);
      }
      if (front) this.usedAt.set(front, ++this.useClock);
      if (this.usedAt.size > windows.length) {
        const keys = new Set(windows.map((window) => window.key));
        for (const key of [...this.usedAt.keys()]) if (!keys.has(key)) this.usedAt.delete(key);
      }
      for (const [token, session] of this.interactions) {
        const current = windows.find((window) => window.key === token.key);
        if (!current || current.minimized || current.kind !== session.expected.kind
            || current.entityId !== session.expected.entityId
            || current.resolvedConversationId !== session.expected.resolvedConversationId
            || !this.reconcilingSafeRect && (
              !sameRect(current.rect, session.expected.rect)
              || !sameRect(current.restoreRect, session.expected.restoreRect)
            )) {
          this.interactions.delete(token);
        } else {
          // A safe-area reflow can resize the window mid-gesture (a side panel turning into an overlay): the
          // gesture's origin size changes by as much, so its commit does not bring back the old size. Other
          // updates (a title, a status) change no size. A drag out of a preset carries the window's restored
          // size, panel growth included, so it follows that instead of the preset's.
          if (session.detached && current.restoreRect) {
            const restored = this.restoredFromPreset(current).rect;
            session.origin = { ...session.origin, width: restored.width, height: restored.height };
          } else {
            session.origin = {
              ...session.origin,
              width: session.origin.width + current.rect.width - session.expected.rect.width,
              height: session.origin.height + current.rect.height - session.expected.rect.height,
            };
          }
          session.expected = current;
        }
      }
    });
  }

  subscribe = this.store.subscribe;

  snapshot(): WorkspaceWindowState[] {
    return cloneWindows(get(this.store));
  }

  persistentSnapshot(): WorkspaceWindowState[] {
    const current = get(this.store);
    const visibleKeys = new Set(this.dashboardSnapshot?.visibleKeys ?? []);
    return cloneWindows(current.map((window) => (
      visibleKeys.has(window.key) ? { ...window, minimized: false } : window
    )));
  }

  getSafeRect(): WorkspaceSafeRect {
    return { ...this.safeRect };
  }

  get deviceClass(): WorkspaceDeviceClass {
    return this.device;
  }

  /**
   * An item another device opened joins this workspace minimized: it covers nothing here, and showing it opens it where a
   * window opening now would go. A full workspace takes nothing; the shared list has already let one go to make room.
   */
  async adopt(input: WorkspaceWindowInput): Promise<void> {
    if (this.membership && (input.kind === 'conversation' || input.kind === 'agent')) return this.membership.adopt(input);
    const current = get(this.store);
    const key = workspaceKey(input.kind, input.entityId);
    const existing = current.find((window) => window.key === key);
    if (existing) {
      if ((input.mainChat && !existing.mainChat) || (input.agentId && !existing.agentId)) {
        this.updateMetadata(key, { mainChat: existing.mainChat || input.mainChat, agentId: existing.agentId ?? input.agentId ?? null });
      }
      return;
    }
    if (current.length >= MAX_RETAINED_WORKSPACE_WINDOWS) return;
    // Placed among the windows that are not shown: the ones on screen keep their places.
    const placed = this.withPlaced(
      current.filter((window) => window.minimized), input, current.length + 1,
      Math.max(0, ...current.map((window) => window.switcherOrder)) + 1,
    ).find((window) => window.key === key)!;
    this.store.set([...current, { ...placed, minimized: true }]);
  }

  /**
   * A phone shows its open items by recency, the same on every device: `keys` most recent first. The z-order is all a
   * phone has of a layout, so it follows; the windows not named keep their order below.
   */
  orderByRecency(keys: readonly string[]): void {
    const current = get(this.store);
    const named = keys.filter((key) => current.some((window) => window.key === key));
    const rest = current.filter((window) => !named.includes(window.key)).sort((a, b) => a.zOrder - b.zOrder).map((window) => window.key);
    const order = new Map([...rest, ...[...named].reverse()].map((key, index) => [key, index + 1]));
    if (current.every((window) => window.zOrder === order.get(window.key))) return;
    this.store.set(current.map((window) => ({ ...window, zOrder: order.get(window.key) ?? window.zOrder })));
  }

  beginInteraction(
    key: string, kind: 'move' | 'resize', pointerX: number, pointerY: number,
  ): WorkspaceInteraction | null {
    const window = get(this.store).find((item) => item.key === key);
    if (!window || window.minimized) return null;
    for (const token of this.interactions.keys()) {
      if (token.key === key) this.interactions.delete(token);
    }
    const token = { key, id: Symbol(key) };
    this.interactions.set(token, {
      kind, expected: window, startX: pointerX, startY: pointerY, initialY: pointerY,
      origin: { ...window.rect },
      pointerRatioX: Math.max(0, Math.min(1, (pointerX - window.rect.x) / window.rect.width)),
      titleOffsetY: Math.max(0, pointerY - window.rect.y),
      detached: window.restoreRect === null,
      lastPointer: null,
      dwell: null,
      preview: null,
    });
    return token;
  }

  isInteractionActive(token: WorkspaceInteraction): boolean {
    return this.interactions.has(token);
  }

  previewInteraction(
    token: WorkspaceInteraction, pointerX: number, pointerY: number,
  ): WorkspaceInteractionPreview | null {
    const session = this.interactions.get(token);
    if (!session || !Number.isFinite(pointerX) || !Number.isFinite(pointerY)) return null;
    let dx = pointerX - session.startX;
    let dy = pointerY - session.startY;
    if (session.kind === 'move' && !session.detached) {
      if (Math.hypot(dx, dy) < 16) return null;
      const source = this.restoredFromPreset(session.expected).rect;
      session.origin = clampWorkspaceRect({
        ...source,
        x: pointerX - source.width * session.pointerRatioX,
        y: pointerY - session.titleOffsetY,
      }, this.safeRect);
      session.startX = pointerX;
      session.startY = pointerY;
      session.detached = true;
      dx = 0;
      dy = 0;
    }
    const rect = clampWorkspaceRect(session.kind === 'move'
      ? { ...session.origin, x: session.origin.x + dx, y: session.origin.y + dy }
      : { ...session.origin, width: session.origin.width + dx, height: session.origin.height + dy },
    this.safeRect);
    session.lastPointer = { x: pointerX, y: pointerY };
    const zone = session.kind === 'move'
      ? workspaceSnapZone(pointerX, pointerY, this.safeRect, pointerY < session.initialY)
      : null;
    const now = Date.now();
    if (!zone) session.dwell = null;
    else if (session.dwell?.target !== zone.target) session.dwell = { target: zone.target, since: now };
    const remaining = zone && session.dwell ? WORKSPACE_SNAP_DWELL_MS - (now - session.dwell.since) : 0;
    const met = zone !== null && (zone.pushed || remaining <= 0);
    session.preview = {
      rect,
      snapTarget: met ? zone.target : null,
      snapPendingMs: zone && !met ? remaining : null,
    };
    return session.preview;
  }

  finishInteraction(token: WorkspaceInteraction, cancelled = false): void {
    const session = this.interactions.get(token);
    // A safe-area publication can race the component's next visual frame.
    // Recompute both geometry and snap at the canonical commit boundary.
    if (session?.lastPointer) {
      this.previewInteraction(token, session.lastPointer.x, session.lastPointer.y);
    }
    this.interactions.delete(token);
    if (!session?.preview) return;
    const previewRect = clampWorkspaceRect(session.preview.rect, this.safeRect);
    const snap = cancelled ? null : session.preview.snapTarget;
    this.clearDashboardSnapshot();
    this.store.update((windows) => windows.map((window) => {
      if (window.key !== token.key) return window;
      const sizing = session.kind === 'resize' ? 'user' : window.sizing;
      if (!snap) {
        // Dragged out of a preset, it has its restored width, grown by an open panel as the preview showed.
        const extraWidth = window.restoreRect && session.kind === 'move'
          ? this.restoredFromPreset(window).sidebar.extraWidth : window.sidebar.extraWidth;
        return {
          ...window, rect: previewRect, restoreRect: null, maximized: false, snap: null, sizing, defaultRect: null,
          sidebar: { ...window.sidebar, extraWidth },
        };
      }
      return {
        ...window,
        rect: workspacePresetRect(snap, this.safeRect, this.device),
        // Restored, it gets its own width back, and an open side panel grows it again. From one preset to another
        // it keeps the geometry it had before the first.
        restoreRect: window.restoreRect
          ? { ...window.restoreRect }
          : { ...previewRect, width: previewRect.width - window.sidebar.extraWidth },
        maximized: snap === 'maximize',
        snap: snap === 'left' || snap === 'right' ? snap : null,
        sizing,
        sidebar: { ...window.sidebar, extraWidth: 0 },
        defaultRect: null,
      };
    }));
  }

  abandonInteraction(token: WorkspaceInteraction): void {
    this.interactions.delete(token);
  }

  hasDashboardSnapshot(): boolean {
    return this.dashboardSnapshot !== null;
  }

  hydrate(serialized: string | null): void {
    this.clearDashboardSnapshot();
    const windows = parseWorkspaceWindows(serialized, this.laysOut ? this.safeRect : UNBOUNDED_RECT);
    this.store.set(windows);
    for (const window of windows) {
      if (!window.minimized) this.onVisibilityChanged?.(window, true);
    }
  }

  /**
   * Replaces the windows with a projection of them. Windows named in `place` are new to this workspace: they
   * are placed like any opening window, in order, beside the others. One that arrives minimized (an item another
   * device opened) gets its place for when it is shown, and stays minimized.
   */
  replaceProjection(windows: WorkspaceWindowState[], place: ReadonlySet<string> = new Set()): void {
    const previous = get(this.store);
    const clamped = cloneWindows(windows).map((window) => ({
      ...window, rect: this.laysOut ? clampWorkspaceRect(window.rect, this.safeRect) : window.rect,
    }));
    let placed = clamped.filter((window) => !place.has(window.key));
    for (const window of clamped.filter((item) => place.has(item.key))) {
      if (!window.minimized) {
        placed = this.withPlaced(placed, window, window.zOrder, window.switcherOrder);
        continue;
      }
      // Placed among the windows that are not shown, so the ones on screen keep their places.
      const arrived = this.withPlaced(placed.filter((item) => item.minimized), window, window.zOrder, window.switcherOrder)
        .find((item) => item.key === window.key)!;
      placed = [...placed, { ...arrived, minimized: true }];
    }
    const byKey = new Map(placed.map((window) => [window.key, window]));
    const next = clamped.map((window) => byKey.get(window.key)!);
    for (const window of previous) {
      if (!next.some((item) => item.key === window.key)) this.notifyClosed(window);
      if (!window.minimized && !next.some((item) => item.key === window.key && !item.minimized)) {
        this.onVisibilityChanged?.(window, false);
      }
    }
    this.store.set(next);
    for (const window of next) {
      if (!window.minimized && !previous.some((item) => item.key === window.key && !item.minimized)) {
        this.onVisibilityChanged?.(window, true);
      }
    }
  }

  focusedTopVisibleKey(): string | null {
    return activeWorkspaceWindowKey(get(this.store));
  }

  setDevice(device: WorkspaceDeviceClass): void {
    if (device === this.device) return;
    const laidOut = this.laysOut;
    this.device = device;
    // Leaving a phone, the windows still have the geometry a larger screen saved: the next safe area fits them.
    if (laidOut && this.laysOut) this.reclamp();
  }

  /**
   * A phone lays out no windows. It keeps each window's geometry as a larger screen saved it, so what it persists
   * (the open set and its order) never carries a size made for the phone over the desktop's or tablet's.
   */
  private get laysOut(): boolean {
    return this.device !== 'phone';
  }

  /**
   * The measured widths windows open at. When the text size changes, a window at its default size takes the new
   * width around the same centre, keeping any width a side panel added; a resized or maximized one keeps its rect.
   */
  setContentWidths(widths: WorkspaceContentWidths): void {
    const previous = this.contentWidths;
    this.contentWidths = { ...widths };
    if (sameWidths(previous, widths) || !this.laysOut) return;
    this.store.update((windows) => windows.map((window) => (
      window.sizing === 'default' ? this.reflow(window, this.safeRect) : window
    )));
  }

  /** Whether the window has its own free geometry, rather than a maximized, snapped or tablet preset. */
  private isFree(window: WorkspaceWindowState): boolean {
    return !(window.maximized || window.snap || window.restoreRect || this.device === 'tablet');
  }

  /**
   * The window laid out again in the current safe area (which was `previousSafe`). A preset keeps its preset. A
   * window at its default size takes its current content width: centred stays centred, and one still where the
   * manager placed it keeps the full height. A resized window keeps its size, clamped. Any open side panel then
   * grows it again by the same rule as when it opened.
   */
  private reflow(window: WorkspaceWindowState, previousSafe: WorkspaceSafeRect): WorkspaceWindowState {
    const preset = window.maximized ? 'maximize' : window.snap;
    if (preset) {
      return { ...window, rect: workspacePresetRect(preset, this.safeRect, this.device), sidebar: { ...window.sidebar, extraWidth: 0 } };
    }
    if (window.restoreRect) return { ...window, rect: clampWorkspaceRect(window.rect, this.safeRect) };
    let base: WorkspaceRect = { ...window.rect, width: window.rect.width - window.sidebar.extraWidth };
    let defaultRect = window.defaultRect;
    if (window.sizing === 'default') {
      const width = workspaceContentWidth(window, this.contentWidths, this.safeRect);
      if (defaultRect) {
        const centered = sameRect(defaultRect, workspaceCenteredRect(previousSafe, defaultRect.width));
        const fitted = workspaceCenteredRect(this.safeRect, width);
        defaultRect = centered ? fitted : clampWorkspaceRect({
          ...fitted, x: Math.round(defaultRect.x + (defaultRect.width - width) / 2),
        }, this.safeRect);
        base = { ...defaultRect };
      } else {
        base = clampWorkspaceRect({ ...base, x: Math.round(base.x + (base.width - width) / 2), width }, this.safeRect);
      }
    } else {
      base = clampWorkspaceRect(base, this.safeRect);
    }
    return this.withSidebar({ ...window, rect: base, defaultRect, sidebar: { ...window.sidebar, extraWidth: 0 } });
  }

  /**
   * A maximized or snapped window back at its own geometry: the rect it had, or at its default size its current
   * content width around the same centre, grown by an open side panel.
   */
  private restoredFromPreset(window: WorkspaceWindowState): WorkspaceWindowState {
    let rect = clampWorkspaceRect(window.restoreRect ?? window.rect, this.safeRect);
    // A tablet restores to its tile.
    if (window.sizing === 'default' && this.device === 'desktop') {
      const width = workspaceContentWidth(window, this.contentWidths, this.safeRect);
      rect = clampWorkspaceRect({ ...rect, x: Math.round(rect.x + (rect.width - width) / 2), width }, this.safeRect);
    }
    return this.withSidebar({
      ...window, rect, restoreRect: null, maximized: false, snap: null, sidebar: { ...window.sidebar, extraWidth: 0 },
    });
  }

  /**
   * The width side panels can take beside the window's text: a free window grows by its panels, so it has the
   * width it can still grow by within the safe area; a preset keeps its width and has what is left beside its full
   * text column. A panel wider than this is shown over the text instead, and the window keeps its width.
   */
  sidePanelRoom(key: string): number {
    const window = get(this.store).find((item) => item.key === key);
    if (!window) return 0;
    const base = window.rect.width - window.sidebar.extraWidth;
    if (this.isFree(window)) return Math.max(0, this.safeRect.width - base);
    const column = Math.min(base, workspaceContentWidth(window, this.contentWidths, this.safeRect));
    return Math.max(0, window.rect.width - column);
  }

  /** Whether the window's open side panel is docked beside its text rather than shown over it. */
  sidebarDocked(key: string): boolean {
    const window = get(this.store).find((item) => item.key === key);
    const panel = this.panelWidths.get(key) ?? 0;
    return !!window?.sidebar.open && panel > 0 && panel <= this.sidePanelRoom(key);
  }

  /**
   * The window with its side panel applied to its geometry, `rect` being its width without any panel. A free
   * window that can grow by its whole panel within the safe area does, moving left when needed, and records the
   * growth in `sidebar.extraWidth`; when it cannot grow by all of it, the panel overlays the text and the window
   * keeps its width. A window still where the manager placed it grows from, and shrinks back to, that place.
   */
  private withSidebar(window: WorkspaceWindowState): WorkspaceWindowState {
    if (!this.isFree(window)) return window.sidebar.extraWidth ? { ...window, sidebar: { ...window.sidebar, extraWidth: 0 } } : window;
    const base = window.rect.width - window.sidebar.extraWidth;
    const panel = window.sidebar.open ? this.panelWidths.get(window.key) ?? 0 : 0;
    const growth = panel > 0 && base + panel <= this.safeRect.width ? panel : 0;
    const from = { ...window.rect, width: base, x: window.defaultRect ? window.defaultRect.x : window.rect.x };
    const rect = workspaceGrownRect(from, growth, this.safeRect);
    const sidebar = { open: window.sidebar.open, extraWidth: Math.max(0, rect.width - base) };
    if (sameRect(rect, window.rect) && sidebar.extraWidth === window.sidebar.extraWidth) return window;
    return { ...window, rect, sidebar };
  }

  /** The windows with `input` opened among them at its placement. */
  private withPlaced(
    windows: readonly WorkspaceWindowState[],
    input: WorkspaceWindowInput,
    zOrder: number,
    switcherOrder: number,
  ): WorkspaceWindowState[] {
    const { rect, windows: next } = this.placeOpening(windows, input);
    const opened = newWorkspaceWindow(input, rect, zOrder, switcherOrder);
    if (this.device === 'tablet') {
      // A second window takes the right half beside the first; any other fills the safe area.
      opened.defaultRect = null;
      if (next.filter((window) => !window.minimized).length === 1) opened.snap = 'right';
      else opened.maximized = true;
    }
    return [...next, opened];
  }

  /** The rect a window opening now gets, and the open windows with the first moved when the placement moves it. */
  private placeOpening(
    windows: readonly WorkspaceWindowState[],
    opening: Pick<WorkspaceWindowInput, 'kind' | 'wideContent'>,
  ): { rect: WorkspaceRect; windows: WorkspaceWindowState[] } {
    const next = cloneWindows([...windows]);
    // A phone places only the window that opens; the others keep the geometry a larger screen gave them.
    if (!this.laysOut) return { rect: workspacePlacement(this.safeRect, [], workspaceContentWidth(opening, this.contentWidths, this.safeRect)).rect, windows: next };
    const visible = next.filter((window) => !window.minimized).sort((left, right) => left.zOrder - right.zOrder);
    if (this.device === 'tablet') {
      if (visible.length !== 1) return { rect: { ...this.safeRect }, windows: next };
      Object.assign(visible[0], {
        rect: workspacePresetRect('left', this.safeRect, this.device), restoreRect: null, snap: 'left',
        maximized: false, defaultRect: null,
      });
      return { rect: workspacePresetRect('right', this.safeRect, this.device), windows: next };
    }
    // A window the manager placed counts at the width it was placed with, without any side panel it shows.
    const placement = workspacePlacement(
      this.safeRect,
      visible.map((window) => window.defaultRect ?? window.rect),
      workspaceContentWidth(opening, this.contentWidths, this.safeRect),
      visible.length === 1 && visible[0].defaultRect !== null,
    );
    if (placement.existing) {
      // Its open side panel keeps growing it at its new place.
      Object.assign(visible[0], this.withSidebar({
        ...visible[0], rect: { ...placement.existing }, defaultRect: { ...placement.existing },
        sidebar: { ...visible[0].sidebar, extraWidth: 0 },
      }));
    }
    return { rect: placement.rect, windows: next };
  }

  /**
   * A document reports whether it wants the full width. A window still at the width it opened with takes its
   * new default width around the same centre; one the user resized keeps its rect.
   */
  setWideContent(key: string, wide: boolean): void {
    this.store.update((windows) => windows.map((window) => {
      if (window.key !== key || (window.wideContent ?? false) === wide) return window;
      return window.sizing === 'default' ? this.reflow({ ...window, wideContent: wide }, this.safeRect) : { ...window, wideContent: wide };
    }));
  }

  /**
   * A window's side panels are shown (`open`) and take `panelWidth` beside its text. Docked when that fits in the
   * window's room (see `sidePanelRoom`), the window grows by it; otherwise they overlay the text. Hiding them gives
   * back exactly the width the window grew by, whatever moves or safe-area changes happened since. A maximized or
   * snapped window keeps its geometry, and its panels grow it again once it is restored.
   */
  setSidebar(key: string, panelWidth: number, open = panelWidth > 0): void {
    this.panelWidths.set(key, Math.max(0, Math.round(panelWidth)));
    this.store.update((windows) => windows.map((window) => (
      window.key === key ? this.withSidebar({ ...window, sidebar: { ...window.sidebar, open } }) : window
    )));
  }

  setSafeRect(safeRect: WorkspaceSafeRect): void {
    const previousSafeRect = this.safeRect;
    this.safeRect = safeRect;
    this.reconcilingSafeRect = true;
    try {
      this.store.update((windows) => windows.map((window) => this.reflow(window, previousSafeRect)));
    } finally {
      this.reconcilingSafeRect = false;
    }
  }

  open(input: WorkspaceWindowInput, admission?: WorkspaceAdmission): WorkspaceOpenResult {
    if (this.membership && (input.kind === 'conversation' || input.kind === 'agent')) {
      throw new Error('Retained membership requires awaiting requestOpen');
    }
    if (admission && !admission.current()) return { status: 'failed', reason: 'superseded' };
    this.clearDashboardSnapshot();
    const key = workspaceKey(input.kind, input.entityId);
    let current = get(this.store);
    const existing = current.find((window) => window.key === key);
    if (existing) {
      if (existing.minimized) {
        this.restore(key);
      } else {
        this.focus(key);
      }
      return { status: 'focused', key };
    }
    let evicted: WorkspaceWindowState | undefined;
    if (current.length >= MAX_RETAINED_WORKSPACE_WINDOWS) {
      // The least recently used minimized window leaves because this one comes in; an admission may choose another.
      // Kept chats leave through their owner, so only this manager's own windows can make room here. A window whose
      // content guards its close (unsaved changes) is never dropped unasked. With nothing to drop, this one is added anyway.
      const own = this.membership
        ? current.filter((window) => window.kind !== 'conversation' && window.kind !== 'agent') : current;
      const room = admission?.makeRoom(own) ?? null;
      evicted = current.find((window) => window.key === room && this.closeGuards.get(window.key)?.() !== false)
        ?? own.filter((window) => window.minimized && !this.closeGuards.has(window.key))
          .sort((a, b) => this.lastUse(a) - this.lastUse(b))[0];
      if (evicted) current = current.filter((window) => window !== evicted);
    }

    this.store.set(this.withPlaced(
      current, input, current.length + 1, Math.max(0, ...current.map((window) => window.switcherOrder)) + 1,
    ));
    if (evicted) this.notifyClosed(evicted);
    return { status: 'opened', key };
  }

  focus(key: string): void {
    this.clearDashboardSnapshot();
    this.store.update((windows) => raiseWorkspaceWindows(windows, key, true));
  }

  raise(key: string): void {
    this.clearDashboardSnapshot();
    this.store.update((windows) => raiseWorkspaceWindows(windows, key, false));
  }

  reorderSwitcher(
    sourceKey: string,
    targetKey: string,
    placement: WorkspaceSwitcherPlacement,
  ): boolean {
    this.clearDashboardSnapshot();
    const current = get(this.store);
    if (sourceKey === targetKey) return false;
    const source = current.find((window) => window.key === sourceKey);
    const target = current.find((window) => window.key === targetKey);
    if (!source || !target) return false;

    const ordered = [...current].sort((left, right) => left.switcherOrder - right.switcherOrder);
    const withoutSource = ordered.filter((window) => window.key !== sourceKey);
    const targetIndex = withoutSource.findIndex((window) => window.key === targetKey);
    if (targetIndex < 0) return false;
    withoutSource.splice(targetIndex + (placement === 'after' ? 1 : 0), 0, source);
    if (ordered.every((window, index) => window.key === withoutSource[index]?.key)) return false;

    const orderByKey = new Map(withoutSource.map((window, index) => [window.key, index + 1]));
    this.store.update((windows) => windows.map((window) => ({
      ...window,
      switcherOrder: orderByKey.get(window.key) ?? window.switcherOrder,
    })));
    return true;
  }

  async close(key: string): Promise<void> {
    if (this.closeGuards.get(key)?.() === false) return;
    const entry = get(this.store).find((item) => item.key === key);
    if (this.membership && entry && (entry.kind === 'conversation' || entry.kind === 'agent')) {
      return this.membership.close(key);
    }
    this.clearDashboardSnapshot();
    const closed = get(this.store).find((window) => window.key === key);
    this.store.update((windows) => windows.filter((window) => window.key !== key));
    if (closed) this.notifyClosed(closed);
  }

  /** Library-confirmed revision transitions replace identity without duplicating a revision window. */
  navigateDocument(
    key: string,
    input: WorkspaceWindowInput & { kind: 'artifact' | 'deliverable' },
  ): void {
    const current = get(this.store);
    const source = current.find((window) => window.key === key);
    if (!source || (source.kind !== 'artifact' && source.kind !== 'deliverable')) return;
    const nextKey = workspaceKey(input.kind, input.entityId);
    if (nextKey === key) return;
    this.clearDashboardSnapshot();
    const existing = current.find((window) => window.key === nextKey);
    this.store.set(current.filter((window) => window.key !== key).concat(existing ? [] : [{
      ...source, ...input, key: nextKey,
    }]));
    if (existing?.minimized) this.restore(nextKey);
    else this.focus(nextKey);
  }

  minimize(key: string): void {
    this.clearDashboardSnapshot();
    const minimized = get(this.store).find((window) => window.key === key);
    this.store.update((windows) => windows.map((window) => (
      window.key === key ? { ...window, minimized: true } : window
    )));
    if (minimized && !minimized.minimized) this.onVisibilityChanged?.(minimized, false);
  }

  private limiting = false;

  private lastUse(window: WorkspaceWindowState): number {
    return this.usedAt.get(window.key) ?? 0;
  }

  /** Every window, the most recently used first and the minimized ones after the shown ones. */
  recentWindows(): WorkspaceWindowState[] {
    return [...get(this.store)].sort((a, b) => Number(a.minimized) - Number(b.minimized) || this.lastUse(b) - this.lastUse(a));
  }

  /**
   * Keeps at most `limit` windows shown: the least recently used shown windows beyond it are minimized, never the one
   * in front and never one that holds unsent work (asked just before). A change made during a pass starts the next call.
   */
  async limitVisible(limit: number, holdsUnsentWork: (window: WorkspaceWindowState) => Promise<boolean>): Promise<void> {
    if (!this.laysOut || this.limiting) return;
    this.limiting = true;
    try {
      for (;;) {
        const shown = get(this.store).filter((window) => !window.minimized && !window.ephemeral);
        if (shown.length <= limit) return;
        const front = this.focusedTopVisibleKey();
        let picked: WorkspaceWindowState | undefined;
        for (const candidate of shown.filter((window) => window.key !== front).sort((a, b) => this.lastUse(a) - this.lastUse(b))) {
          if (!await holdsUnsentWork(candidate)) { picked = candidate; break; }
        }
        if (!picked) return;
        const live = get(this.store).find((window) => window.key === picked!.key);
        if (live && !live.minimized) this.minimize(live.key);
      }
    } finally {
      this.limiting = false;
    }
  }

  restore(key: string): WorkspaceRestoreResult {
    this.clearDashboardSnapshot();
    const restored = get(this.store).find((window) => window.key === key);
    if (!restored) return { status: 'restored', key };
    if (!restored.minimized) {
      this.focus(key);
      return { status: 'restored', key };
    }
    this.store.update((windows) => raiseWorkspaceWindows(
      windows.map((window) => (
        window.key === key ? { ...window, minimized: false } : window
      )),
      key,
      true,
    ));
    this.onVisibilityChanged?.(restored, true);
    return { status: 'restored', key };
  }

  move(key: string, x: number, y: number): void {
    this.clearDashboardSnapshot();
    this.patchRect(key, (rect) => ({ ...rect, x, y }), false);
  }

  /** A manual resize: the window keeps this size from now on. */
  resize(key: string, width: number, height: number): void {
    this.clearDashboardSnapshot();
    this.patchRect(key, (rect) => ({ ...rect, width, height }), true);
  }

  applyPreset(key: string, preset: WorkspacePreset): void {
    this.clearDashboardSnapshot();
    this.store.update((windows) => windows.map((window) => {
      if (window.key !== key) return window;
      if (preset === 'restore') return window.restoreRect ? this.restoredFromPreset(window) : window;
      const center = preset === 'center' && this.device !== 'tablet';
      const rect = center
        ? workspaceCenteredRect(this.safeRect, workspaceContentWidth(window, this.contentWidths, this.safeRect))
        : workspacePresetRect(preset, this.safeRect, this.device);
      return {
        ...window,
        rect,
        // Restored, it gets its own width back, and an open side panel grows it again.
        restoreRect: window.restoreRect ?? { ...window.rect, width: window.rect.width - window.sidebar.extraWidth },
        maximized: preset === 'maximize' || (preset === 'center' && !center),
        snap: preset === 'left' || preset === 'right' ? preset : null,
        sidebar: { ...window.sidebar, extraWidth: 0 },
        defaultRect: null,
      };
    }));
    this.focus(key);
  }

  restoreForDrag(
    key: string,
    pointerX: number,
    pointerY: number,
    pointerRatioX: number,
    titleOffsetY: number,
  ): WorkspaceRect | null {
    this.clearDashboardSnapshot();
    let restoredRect: WorkspaceRect | null = null;
    this.store.update((windows) => windows.map((window) => {
      if (window.key !== key || !window.restoreRect) return window;
      const restored = this.restoredFromPreset(window);
      restoredRect = clampWorkspaceRect({
        ...restored.rect,
        x: pointerX - restored.rect.width * pointerRatioX,
        y: pointerY - titleOffsetY,
      }, this.safeRect);
      return { ...restored, rect: restoredRect, defaultRect: null };
    }));
    return restoredRect;
  }

  updateMetadata(
    key: string,
    metadata: {
      title?: string; status?: string | null; agentId?: string | null; icon?: DeliverableIcon | null;
      appConfigurationId?: string | null; sidebarOpen?: boolean; contentsOpen?: boolean; mainChat?: boolean;
    },
  ): void {
    this.store.update((windows) => windows.map((window) => (
      window.key === key ? { ...window, ...metadata } : window
    )));
  }

  async setResolvedConversation(key: string, conversationId: string): Promise<void> {
    if (this.membership) return this.membership.resolve(key, conversationId);
    this.store.update((windows) => windows.map((window) => (
      window.key === key
        ? {
            ...window,
            resolvedConversationId: conversationId,
            canonicalHref: `/chat/${conversationId}`,
          }
        : window
    )));
  }

  invalidate(kind: Exclude<WorkspaceEntityKind, 'agent'>, entityId: string): void {
    this.store.update((windows) => windows.map((window) => (
      (
        (window.kind === kind && window.entityId === entityId)
        || (kind === 'conversation' && window.resolvedConversationId === entityId)
      )
        ? { ...window, refreshToken: window.refreshToken + 1 }
        : window
    )));
  }

  private patchRect(key: string, update: (rect: WorkspaceRect) => WorkspaceRect, resized: boolean): void {
    this.store.update((windows) => windows.map((window) => (
      window.key === key
        ? {
          ...window,
          rect: clampWorkspaceRect(update(window.rect), this.safeRect),
          restoreRect: null,
          maximized: false,
          snap: null,
          sizing: resized ? 'user' : window.sizing,
          defaultRect: null,
        }
        : window
    )));
  }

  showDashboard(): WorkspaceDashboardActionResult {
    const current = get(this.store);
    const visible = current.filter((window) => !window.minimized);
    if (visible.length === 0) {
      this.clearDashboardSnapshot();
      return { status: 'empty', count: 0 };
    }
    const snapshot = {
      visibleKeys: visible.map((window) => window.key),
      focusedKey: activeWorkspaceWindowKey(current),
    };
    this.dashboardSnapshot = snapshot;
    this.store.set(current.map((window) => (
      window.minimized ? window : { ...window, minimized: true }
    )));
    for (const window of visible) this.onVisibilityChanged?.(window, false);
    return { status: 'minimized', count: visible.length };
  }

  restoreDashboard(): WorkspaceDashboardActionResult {
    const snapshot = this.dashboardSnapshot;
    if (!snapshot) return { status: 'inactive', count: 0 };
    this.dashboardSnapshot = null;
    const current = get(this.store);
    const byKey = new Map(current.map((window) => [window.key, window]));
    const candidates = snapshot.visibleKeys
      .map((key) => byKey.get(key))
      .filter((window): window is WorkspaceWindowState => window?.minimized === true)
      .sort((left, right) => (
        (left.key === snapshot.focusedKey ? -1 : right.key === snapshot.focusedKey ? 1 : 0)
        || right.zOrder - left.zOrder
      ));
    if (candidates.length === 0) return { status: 'inactive', count: 0 };
    const restoredKeys = new Set(candidates.map((window) => window.key));
    const focusedKey = restoredKeys.has(snapshot.focusedKey ?? '') ? snapshot.focusedKey : candidates[0].key;
    this.store.set(raiseWorkspaceWindows(
      current.map((window) => (
        restoredKeys.has(window.key) ? { ...window, minimized: false } : window
      )),
      focusedKey!,
      true,
    ));
    for (const window of candidates) this.onVisibilityChanged?.(window, true);
    return { status: 'restored', count: candidates.length };
  }

  private clearDashboardSnapshot(): void {
    this.dashboardSnapshot = null;
  }

  private reclamp(): void {
    this.store.update((windows) => windows.map((window) => ({
      ...window,
      rect: clampWorkspaceRect(window.rect, this.safeRect),
      restoreRect: window.restoreRect
        ? clampWorkspaceRect(window.restoreRect, this.safeRect)
        : null,
    })));
  }
}
