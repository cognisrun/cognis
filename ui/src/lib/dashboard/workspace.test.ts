import { get } from 'svelte/store';
import { describe, expect, it, vi } from 'vitest';
import {
  clampWorkspaceRect,
  activeWorkspaceWindowKey,
  dashboardWorkspaceStorageKey,
  dispatchWorkspaceEscape,
  parseWorkspaceWindows,
  serializeWorkspaceWindows,
  workspaceKeyboardOwner,
  WorkspaceManager,
  MAX_RETAINED_WORKSPACE_WINDOWS,
  WORKSPACE_DOCK_GAP,
  visibleWindowLimit,
  workspaceDeviceClass,
  workspacePresetRect,
  workspaceSnapZone,
  workspaceSafeRectAboveDock,
  workspaceSafeRectFromContent,
  workspaceSafeRectWithDock,
} from './workspace';

const safe = { x: 240, y: 64, width: 1200, height: 800 };

describe('document workspace windows', () => {
  it.each(['artifact', 'deliverable'] as const)('opens, focuses and persists exact %s revisions', async (kind) => {
    const manager = new WorkspaceManager('desktop', safe);
    const document = {
      kind, entityId: `${kind}_exact:revision/2`, title: 'Document revision',
      canonicalHref: `/library/${kind}/${encodeURIComponent(`${kind}_exact:revision/2`)}`,
    };
    const first = await manager.requestOpen(document);
    expect(first.status).toBe('opened');
    expect(await manager.requestOpen(document)).toEqual({ status: 'focused', key: `${kind}:${document.entityId}` });
    expect(manager.snapshot()).toHaveLength(1);
    const restored = parseWorkspaceWindows(serializeWorkspaceWindows(manager.snapshot()), safe);
    expect(restored[0]).toMatchObject(document);
    manager.minimize(restored[0].key);
    expect(await manager.requestOpen(document)).toMatchObject({ status: 'focused' });
    expect(manager.snapshot()[0].minimized).toBe(false);
  });

  it('applies close guards to direct close and Escape without clearing newer guards', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open({ kind: 'artifact', entityId: 'art_edit', title: 'Editing', canonicalHref: '/library/artifact/art_edit' });
    const key = manager.snapshot()[0].key;
    const stopOld = manager.registerCloseGuard(key, () => true);
    const guard = vi.fn(() => false);
    const stop = manager.registerCloseGuard(key, guard);
    stopOld();
    await manager.close(key);
    dispatchWorkspaceEscape(manager, {}, true, false);
    expect(guard).toHaveBeenCalledTimes(2);
    expect(manager.snapshot()).toHaveLength(1);
    stop();
    await manager.close(key);
    expect(manager.snapshot()).toHaveLength(0);
  });

  it('reuses an already-open revision when the reader changes revisions', () => {
    const manager = new WorkspaceManager('desktop', safe);
    const old = { kind: 'artifact' as const, entityId: 'art_old', title: 'Old', canonicalHref: '/library/artifact/art_old' };
    const next = { ...old, entityId: 'art_next', title: 'Next', canonicalHref: '/library/artifact/art_next' };
    manager.open(old);
    manager.open(next);
    manager.minimize('artifact:art_next');
    manager.navigateDocument('artifact:art_old', next);
    expect(manager.snapshot()).toHaveLength(1);
    expect(manager.snapshot()[0]).toMatchObject({ ...next, key: 'artifact:art_next', minimized: false });
  });

  it('replaces the document icon on a revision change and does not persist it', () => {
    const manager = new WorkspaceManager('desktop', safe);
    const icon = { kind: 'name' as const, name: 'check', alt: 'Done' };
    manager.open({ kind: 'deliverable', entityId: 'dlv_old', title: 'Old', canonicalHref: '/library/deliverable/dlv_old', icon });
    expect(parseWorkspaceWindows(serializeWorkspaceWindows(manager.snapshot()), safe)[0].icon).toBeUndefined();
    manager.navigateDocument('deliverable:dlv_old', {
      kind: 'deliverable', entityId: 'dlv_new', title: 'New', canonicalHref: '/library/deliverable/dlv_new', icon: null,
    });
    expect(manager.snapshot()[0].icon).toBeNull();
  });
});

describe('workspace geometry interaction sessions', () => {
  function setup() {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('one'));
    manager.open(input('two'));
    const original = manager.snapshot()[0];
    const token = manager.beginInteraction(original.key, 'move', 500, 250)!;
    return { manager, original, token };
  }

  it('keeps previews unpublished and commits geometry once with unrelated identity intact', () => {
    const { manager, original, token } = setup();
    const other = get(manager)[1];
    const publication = vi.fn();
    const stop = manager.subscribe(publication);
    publication.mockClear();
    for (let index = 1; index <= 24; index++) {
      manager.previewInteraction(token, 500 + index, 250 + index);
    }
    expect(publication).not.toHaveBeenCalled();
    expect(get(manager)[0].rect).toEqual(original.rect);
    manager.updateMetadata(original.key, { title: 'Updated title' });
    manager.resize(other.key, 700, 500);
    expect(manager.isInteractionActive(token)).toBe(true);
    publication.mockClear();
    manager.finishInteraction(token);
    expect(publication).toHaveBeenCalledTimes(1);
    expect(get(manager)[0].rect.x).toBe(original.rect.x + 24);
    expect(get(manager)[0].title).toBe('Updated title');
    const committedOther = get(manager)[1];
    manager.finishInteraction(token);
    expect(publication).toHaveBeenCalledTimes(1);
    expect(get(manager)[1]).toBe(committedOther);
    stop();
  });

  it.each(['minimize', 'close', 'geometry', 'projection', 'remove'] as const)(
    'invalidates on %s and cannot resurrect stale geometry', async (action) => {
      const { manager, original, token } = setup();
      manager.previewInteraction(token, 550, 280);
      if (action === 'minimize') manager.minimize(original.key);
      if (action === 'close') await manager.close(original.key);
      if (action === 'geometry') manager.move(original.key, safe.x + 50, safe.y);
      if (action === 'projection') {
        manager.replaceProjection(manager.snapshot().map((window) => window.key === original.key
          ? { ...window, rect: { ...window.rect, x: safe.x + 50 } } : window));
      }
      if (action === 'remove') manager.replaceProjection([]);
      expect(manager.isInteractionActive(token)).toBe(false);
      const snapshot = manager.snapshot();
      const publication = vi.fn();
      const stop = manager.subscribe(publication);
      publication.mockClear();
      manager.finishInteraction(token);
      expect(manager.snapshot()).toEqual(snapshot);
      expect(publication).not.toHaveBeenCalled();
      stop();
    },
  );

  it('accepts metadata-only projections and reconciles safe bounds at commit', () => {
    const { manager, token } = setup();
    manager.previewInteraction(token, 550, 280);
    manager.replaceProjection(manager.snapshot().map((window) => ({ ...window, title: 'Projected metadata' })));
    expect(manager.isInteractionActive(token)).toBe(true);
    const smaller = { x: 300, y: 100, width: 600, height: 400 };
    manager.setSafeRect(smaller);
    expect(manager.isInteractionActive(token)).toBe(true);
    // The reflow refits the default-sized window to the smaller area; the move keeps that size inside it.
    const reflowed = get(manager)[0].rect;
    manager.finishInteraction(token);
    const { x, y, width, height } = get(manager)[0].rect;
    expect({ width, height }).toEqual({ width: reflowed.width, height: reflowed.height });
    expect(x).toBeGreaterThanOrEqual(smaller.x);
    expect(y).toBeGreaterThanOrEqual(smaller.y);
    expect(x + width).toBeLessThanOrEqual(smaller.x + smaller.width);
    expect(y + height).toBeLessThanOrEqual(smaller.y + smaller.height);
  });

  it('recomputes obsolete snap and unclamped geometry when safe bounds change before finish', () => {
    const { manager, original, token } = setup();
    const x = safe.x + safe.width;
    expect(manager.previewInteraction(token, x, 250)?.snapTarget).toBe('right');
    const wider = { ...safe, width: safe.width + 600 };
    manager.setSafeRect(wider);
    const publication = vi.fn();
    const stop = manager.subscribe(publication);
    publication.mockClear();
    manager.finishInteraction(token);
    expect(publication).toHaveBeenCalledTimes(1);
    expect(get(manager)[0].restoreRect).toBeNull();
    expect(get(manager)[0].rect).toEqual(clampWorkspaceRect({
      ...original.rect, x: original.rect.x + x - 500,
    }, wider));
    stop();
  });

  it('retains cancelled preview without snap and atomically saves snap restore geometry', () => {
    const { manager, token } = setup();
    const preview = manager.previewInteraction(token, safe.x + 10, 250)!;
    manager.finishInteraction(token, true);
    expect(get(manager)[0].rect).toEqual(preview.rect);
    expect(get(manager)[0].restoreRect).toBeNull();
    const next = manager.beginInteraction(token.key, 'move', 500, 250)!;
    const snapped = manager.previewInteraction(next, safe.x, 250)!;
    manager.finishInteraction(next);
    expect(get(manager)[0].rect).toEqual(workspacePresetRect('left', safe, 'desktop'));
    expect(get(manager)[0].restoreRect).toEqual(snapped.rect);
  });

  it('preserves maximized detach threshold and pointer anchor without intermediate publication', () => {
    const { manager, original } = setup();
    manager.applyPreset(original.key, 'maximize');
    const token = manager.beginInteraction(original.key, 'move', 840, 84)!;
    expect(manager.previewInteraction(token, 845, 89)).toBeNull();
    const preview = manager.previewInteraction(token, 880, 124)!;
    expect(preview.rect).toEqual(clampWorkspaceRect({
      ...original.rect, x: 880 - original.rect.width / 2, y: 104,
    }, safe));
    expect(get(manager)[0].rect).toEqual(safe);
    manager.finishInteraction(token, true);
    expect(get(manager)[0].rect).toEqual(preview.rect);
    expect(get(manager)[0].restoreRect).toBeNull();
  });

  it('clamps resize minimums and abandons without publication', () => {
    const { manager, original } = setup();
    const token = manager.beginInteraction(original.key, 'resize', 500, 250)!;
    expect(manager.previewInteraction(token, -1000, -1000)?.rect).toMatchObject({ width: 360, height: 320 });
    manager.abandonInteraction(token);
    manager.finishInteraction(token);
    expect(get(manager)[0].rect).toEqual(original.rect);
  });
});

  function input(
  entityId: string,
  kind: 'conversation' | 'task' | 'agent' | 'schedule' | 'attention' = 'conversation',
) {
  return { kind, entityId, title: entityId, canonicalHref: `/chat/${entityId}` };
}

describe('window placement', () => {
  // Safe areas of a 1440 × 900 and a 1920 × 1080 dashboard (app sidebar on the left, dock clearance below).
  // New windows open 28 px below the safe top, clear of the maximize zone: y 16 + 28 = 44.
  const safe1440 = { x: 264, y: 16, width: 1152, height: 780 };
  const safe1920 = { x: 264, y: 16, width: 1632, height: 960 };
  const chat = (id: string) => input(id);
  const doc = (id: string) => ({ kind: 'deliverable' as const, entityId: id, title: id, canonicalHref: `/library/deliverable/${id}` });
  const rects = (manager: WorkspaceManager) => Object.fromEntries(manager.snapshot().map((window) => [window.entityId, window.rect]));
  const state = (manager: WorkspaceManager, key: string) => manager.snapshot().find((window) => window.key === key)!;

  it('centres the first window at its text column width and the full height below the maximize zone', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    // (1152 - 688) / 2 = 232 from the left edge; 780 - 28 = 752 high.
    expect(rects(manager).c).toEqual({ x: 496, y: 44, width: 688, height: 752 });
    const documents = new WorkspaceManager('desktop', safe1920);
    documents.open(doc('d'));
    // (1632 - 720) / 2 = 456.
    expect(rects(documents).d).toEqual({ x: 720, y: 44, width: 720, height: 932 });
    const schedule = new WorkspaceManager('desktop', safe1440);
    schedule.open(input('s', 'schedule'));
    expect(rects(schedule).s).toEqual({ x: 560, y: 44, width: 560, height: 752 });
  });

  it('puts a second window beside the first, centred as a pair, when both fit (1920)', () => {
    const manager = new WorkspaceManager('desktop', safe1920);
    manager.open(chat('c'));
    manager.open(doc('d'));
    // 688 + 12 + 720 = 1420; (1632 - 1420) / 2 = 106.
    expect(rects(manager)).toEqual({
      c: { x: 370, y: 44, width: 688, height: 932 },
      d: { x: 1070, y: 44, width: 720, height: 932 },
    });
  });

  it('stacks the pair at the edges when it does not fit, the second on top (1440)', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.open(doc('d'));
    // The document ends at the right edge: 264 + 1152 - 720 = 696; the two overlap by 952 - 696 = 256.
    expect(rects(manager)).toEqual({
      c: { x: 264, y: 44, width: 688, height: 752 },
      d: { x: 696, y: 44, width: 720, height: 752 },
    });
    expect(manager.focusedTopVisibleKey()).toBe('deliverable:d');
  });

  it('opens the third window centred and cascades later ones by 24 px', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    for (const id of ['a', 'b', 'c', 'd']) manager.open(chat(id));
    expect(rects(manager).c).toEqual({ x: 496, y: 44, width: 688, height: 752 });
    expect(rects(manager).d).toEqual({ x: 520, y: 68, width: 688, height: 728 });
  });

  it('keeps a moved or resized window where the user put it and opens the next one away from it', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.resize('conversation:c', 900, 600);
    manager.move('conversation:c', 280, 100);
    manager.open(doc('d'));
    expect(rects(manager)).toEqual({
      c: { x: 280, y: 100, width: 900, height: 600 },
      d: { x: 696, y: 44, width: 720, height: 752 },
    });
    // No size is learned: the next chat of the same kind opens at its text column again.
    const next = new WorkspaceManager('desktop', safe1440);
    next.open(chat('e'));
    expect(rects(next).e.width).toBe(688);
  });

  it('gives a wide document the full safe width and leaves a resized one alone', () => {
    const manager = new WorkspaceManager('desktop', safe1920);
    manager.open(doc('wide'));
    manager.setWideContent('deliverable:wide', true);
    expect(rects(manager).wide).toEqual({ x: 264, y: 44, width: 1632, height: 932 });
    const resized = new WorkspaceManager('desktop', safe1920);
    resized.open(doc('mine'));
    resized.resize('deliverable:mine', 800, 700);
    resized.setWideContent('deliverable:mine', true);
    expect(rects(resized).mine.width).toBe(800);
  });

  it('grows a window by its side panel so the column keeps its width, and shrinks it back', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    // 1152 - 688 = 464 beside the column.
    expect(manager.sidePanelRoom('conversation:c')).toBe(464);
    manager.setSidebar('conversation:c', 352);
    // 688 + 352 = 1040 no longer fits from x 496 (496 + 1040 > 1416): it moves left to 1416 - 1040 = 376.
    expect(rects(manager).c).toEqual({ x: 376, y: 44, width: 1040, height: 752 });
    expect(state(manager, 'conversation:c').sidebar).toEqual({ open: true, extraWidth: 352 });
    expect(manager.sidebarDocked('conversation:c')).toBe(true);
    manager.setSidebar('conversation:c', 0);
    expect(rects(manager).c).toEqual({ x: 496, y: 44, width: 688, height: 752 });
    expect(state(manager, 'conversation:c').sidebar).toEqual({ open: false, extraWidth: 0 });
  });

  it('gives back exactly the width a side panel added after the window moved', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.setSidebar('conversation:c', 352);
    manager.resize('conversation:c', 1040, 600);
    manager.move('conversation:c', 300, 120);
    manager.setSafeRect({ ...safe1440, height: 760 });
    manager.setSidebar('conversation:c', 0);
    // 1040 - 352 = 688, wherever the window went since.
    expect(rects(manager).c).toEqual({ x: 300, y: 120, width: 688, height: 600 });
  });

  it('does not grow a window that cannot keep its column beside the panel; the panel overlays', () => {
    const narrow = new WorkspaceManager('desktop', { x: 0, y: 0, width: 900, height: 700 });
    narrow.open(chat('n'));
    const before = rects(narrow).n;
    // 900 - 688 = 212 beside the column is less than the 352 panel: it overlays, and the window is unchanged.
    narrow.setSidebar('conversation:n', 352, true);
    expect(rects(narrow).n).toEqual(before);
    expect(state(narrow, 'conversation:n').sidebar).toEqual({ open: true, extraWidth: 0 });
    expect(narrow.sidebarDocked('conversation:n')).toBe(false);
    // A maximized window keeps its rect; 1152 - 352 = 800 leaves the 688 column its width.
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('m'));
    manager.applyPreset('conversation:m', 'maximize');
    manager.setSidebar('conversation:m', 352);
    expect(rects(manager).m).toEqual(safe1440);
    expect(manager.sidebarDocked('conversation:m')).toBe(true);
  });

  it('overlays a panel a resized window cannot grow by in full, keeping its width', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.resize('conversation:c', 1000, 600);
    const before = rects(manager).c;
    // 1000 + 352 > 1152: the window could grow by 152 only, so the panel overlays the chat.
    manager.setSidebar('conversation:c', 352);
    expect(rects(manager).c).toEqual(before);
    expect(state(manager, 'conversation:c').sidebar).toEqual({ open: true, extraWidth: 0 });
    expect(manager.sidebarDocked('conversation:c')).toBe(false);
    manager.setSidebar('conversation:c', 352, false);
    expect(rects(manager).c).toEqual(before);
  });

  it('drops a window dragged out of maximized at its own width when the screen narrows mid-drag', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.resize('conversation:c', 800, 700);
    manager.setSidebar('conversation:c', 352);
    expect(rects(manager).c.width).toBe(1152);
    manager.applyPreset('conversation:c', 'maximize');
    const drag = manager.beginInteraction('conversation:c', 'move', 700, 30)!;
    manager.previewInteraction(drag, 700, 200);
    // 800 + 352 no longer fits in 950: the panel overlays, and the window keeps the 800 the user gave it.
    manager.setSafeRect({ ...safe1440, width: 950 });
    manager.previewInteraction(drag, 690, 300);
    manager.finishInteraction(drag);
    expect(state(manager, 'conversation:c')).toMatchObject({
      maximized: false, rect: { width: 800, height: 700 }, sidebar: { open: true, extraWidth: 0 },
    });
    manager.setSidebar('conversation:c', 352, false);
    expect(rects(manager).c.width).toBe(800);
  });

  it('gives a maximized or snapped window its own width back on restore, grown again by an open panel', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.setSidebar('conversation:c', 352);
    manager.applyPreset('conversation:c', 'maximize');
    expect(state(manager, 'conversation:c').sidebar).toEqual({ open: true, extraWidth: 0 });
    manager.setSidebar('conversation:c', 352, false);
    manager.applyPreset('conversation:c', 'restore');
    expect(rects(manager).c.width).toBe(688);
    manager.setSidebar('conversation:c', 352);
    manager.applyPreset('conversation:c', 'left');
    manager.applyPreset('conversation:c', 'restore');
    expect(rects(manager).c.width).toBe(1040);
    expect(state(manager, 'conversation:c').sidebar.extraWidth).toBe(352);
  });

  it('saves a window snapped by dragging without its side panel, and grows it again on restore', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.setSidebar('conversation:c', 352);
    manager.move('conversation:c', 300, 300);
    const drag = manager.beginInteraction('conversation:c', 'move', 400, 310)!;
    expect(manager.previewInteraction(drag, 400, safe1440.y)?.snapTarget).toBe('maximize');
    manager.finishInteraction(drag);
    expect(state(manager, 'conversation:c')).toMatchObject({ maximized: true, sidebar: { open: true, extraWidth: 0 } });
    expect(state(manager, 'conversation:c').restoreRect?.width).toBe(688);
    const saved = new WorkspaceManager('desktop', safe1440);
    saved.hydrate(serializeWorkspaceWindows(manager.snapshot()));
    expect(state(saved, 'conversation:c').restoreRect?.width).toBe(688);
    manager.applyPreset('conversation:c', 'restore');
    expect(rects(manager).c.width).toBe(1040);
  });

  it('drags a maximized window out at its own width, grown again by an open panel', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.setSidebar('conversation:c', 352);
    manager.applyPreset('conversation:c', 'maximize');
    const drag = manager.beginInteraction('conversation:c', 'move', 800, safe1440.y + 10)!;
    expect(manager.previewInteraction(drag, 800, 300)?.rect.width).toBe(1040);
    manager.finishInteraction(drag);
    expect(rects(manager).c.width).toBe(1040);
    expect(state(manager, 'conversation:c')).toMatchObject({ maximized: false, sidebar: { open: true, extraWidth: 352 } });
    manager.setSidebar('conversation:c', 352, false);
    expect(rects(manager).c.width).toBe(688);
  });

  it('keeps a resized window its own width when dragged from one preset to another', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.resize('conversation:c', 720, 600);
    manager.setSidebar('conversation:c', 352);
    manager.applyPreset('conversation:c', 'maximize');
    const drag = manager.beginInteraction('conversation:c', 'move', 800, safe1440.y + 10)!;
    expect(manager.previewInteraction(drag, safe1440.x, 400)?.snapTarget).toBe('left');
    manager.finishInteraction(drag);
    expect(state(manager, 'conversation:c').snap).toBe('left');
    manager.setSidebar('conversation:c', 352, false);
    manager.applyPreset('conversation:c', 'restore');
    expect(rects(manager).c.width).toBe(720);
  });

  it('restores a default-sized window at its content width in the current safe area', () => {
    const small = { x: 0, y: 0, width: 600, height: 700 };
    const manager = new WorkspaceManager('desktop', small);
    manager.open(chat('c'));
    manager.applyPreset('conversation:c', 'maximize');
    manager.setSafeRect(safe1440);
    manager.applyPreset('conversation:c', 'restore');
    expect(rects(manager).c.width).toBe(688);
  });

  it('applies a side panel to a minimized window so it comes back at the right width', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.minimize('conversation:c');
    manager.setSidebar('conversation:c', 352);
    manager.restore('conversation:c');
    expect(rects(manager).c.width).toBe(1040);
  });

  it('lets default-sized windows follow a wider safe area, recovering a width the screen clamped', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(doc('wide'));
    manager.setWideContent('deliverable:wide', true);
    manager.setSafeRect(safe1920);
    expect(rects(manager).wide).toEqual({ x: 264, y: 44, width: 1632, height: 932 });
    const small = { x: 0, y: 0, width: 600, height: 700 };
    const clamped = new WorkspaceManager('desktop', small);
    clamped.open(chat('c'));
    expect(rects(clamped).c.width).toBe(600);
    clamped.setSafeRect(safe1440);
    expect(rects(clamped).c).toEqual({ x: 496, y: 44, width: 688, height: 752 });
  });

  it('refits only default-sized windows when the text size changes', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.setContentWidths({ conversation: 740, document: 780, compact: 560 });
    // (1152 - 740) / 2 = 206.
    expect(rects(manager).c).toEqual({ x: 470, y: 44, width: 740, height: 752 });
    manager.open(chat('d'));
    expect(rects(manager).d.width).toBe(740);
    // Resized back to exactly the default width, it is still the user's size.
    manager.resize('conversation:c', 740, 752);
    manager.applyPreset('conversation:d', 'maximize');
    manager.setContentWidths({ conversation: 700, document: 780, compact: 560 });
    expect(rects(manager).c.width).toBe(740);
    expect(rects(manager).d).toEqual(safe1440);
  });

  it('keeps a maximized window maximized across safe-area changes even when it is not the full rect', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('m'));
    manager.applyPreset('conversation:m', 'maximize');
    const smaller = { ...safe1440, height: 700 };
    manager.setSafeRect(smaller);
    expect(rects(manager).m).toEqual(smaller);
    expect(state(manager, 'conversation:m').maximized).toBe(true);
    // A window the user sized to the whole safe area is not maximized: it is clamped, not refit.
    const sized = new WorkspaceManager('desktop', safe1440);
    sized.open(chat('s'));
    sized.resize('conversation:s', safe1440.width, safe1440.height);
    sized.move('conversation:s', safe1440.x, safe1440.y);
    expect(state(sized, 'conversation:s').maximized).toBe(false);
  });

  it('maximizes only when the window is moved up into the top zone', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.move('conversation:c', 400, safe1440.y);
    const sideways = manager.beginInteraction('conversation:c', 'move', 500, safe1440.y + 10)!;
    expect(manager.previewInteraction(sideways, 700, safe1440.y + 10)?.snapTarget).toBeNull();
    manager.finishInteraction(sideways);
    expect(state(manager, 'conversation:c').maximized).toBe(false);
    manager.move('conversation:c', 400, 300);
    const upward = manager.beginInteraction('conversation:c', 'move', 500, 310)!;
    expect(manager.previewInteraction(upward, 500, safe1440.y)?.snapTarget).toBe('maximize');
  });

  it('snaps to a side only when the pointer rests within 8px of the edge for 250 ms, or reaches it', () => {
    vi.useFakeTimers();
    try {
      const manager = new WorkspaceManager('desktop', safe1440);
      manager.open(chat('c'));
      manager.move('conversation:c', 400, 300);
      const drag = manager.beginInteraction('conversation:c', 'move', 500, 310)!;
      const at = (x: number) => manager.previewInteraction(drag, x, 400)!;

      // 20 px from the edge is just placing the window: no snap and no preview, however long it stays.
      expect(at(safe1440.x + 20)).toMatchObject({ snapTarget: null, snapPendingMs: null });
      vi.advanceTimersByTime(300);
      expect(at(safe1440.x + 20)).toMatchObject({ snapTarget: null, snapPendingMs: null });

      // Within 8 px the snap waits for the dwell.
      expect(at(safe1440.x + 6)).toMatchObject({ snapTarget: null, snapPendingMs: 250 });
      vi.advanceTimersByTime(249);
      expect(at(safe1440.x + 6)).toMatchObject({ snapTarget: null, snapPendingMs: 1 });
      vi.advanceTimersByTime(1);
      expect(at(safe1440.x + 6)).toMatchObject({ snapTarget: 'left', snapPendingMs: null });

      // Leaving the zone starts the dwell over; reaching the edge itself snaps at once.
      at(safe1440.x + 20);
      expect(at(safe1440.x + 6).snapPendingMs).toBe(250);
      expect(at(safe1440.x).snapTarget).toBe('left');
      manager.finishInteraction(drag);
      expect(state(manager, 'conversation:c').snap).toBe('left');
    } finally {
      vi.useRealTimers();
    }
  });

  it('does not snap a window released before the dwell is met', () => {
    vi.useFakeTimers();
    try {
      const manager = new WorkspaceManager('desktop', safe1440);
      manager.open(chat('c'));
      manager.move('conversation:c', 400, 300);
      const drag = manager.beginInteraction('conversation:c', 'move', 500, 310)!;
      manager.previewInteraction(drag, safe1440.x + 6, 400);
      vi.advanceTimersByTime(100);
      manager.finishInteraction(drag);
      expect(state(manager, 'conversation:c').snap).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('moves a window the screen narrowed mid-drag at its new width, and its side panel closes back to the user\'s', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.resize('conversation:c', 800, 700);
    manager.move('conversation:c', 300, 100);
    manager.setSidebar('conversation:c', 352);
    expect(rects(manager).c.width).toBe(1152);
    const drag = manager.beginInteraction('conversation:c', 'move', 500, 110)!;
    manager.previewInteraction(drag, 480, 130);
    // 950 px leaves no room to grow by 352 beside 800 px: the panel overlays, the window is the user's 800 again.
    manager.setSafeRect({ ...safe1440, width: 950 });
    expect(rects(manager).c.width).toBe(800);
    manager.previewInteraction(drag, 470, 140);
    manager.finishInteraction(drag);
    expect(rects(manager).c.width).toBe(800);
    manager.setSidebar('conversation:c', 0);
    expect(rects(manager).c.width).toBe(800);
  });

  it('drops a window dragged out of maximized at its own size when its title changes mid-drag', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.resize('conversation:c', 800, 700);
    manager.applyPreset('conversation:c', 'maximize');
    const drag = manager.beginInteraction('conversation:c', 'move', 700, 30)!;
    manager.previewInteraction(drag, 700, 200);
    manager.updateMetadata('conversation:c', { title: 'Renamed' });
    manager.previewInteraction(drag, 690, 300);
    manager.finishInteraction(drag);
    expect(state(manager, 'conversation:c')).toMatchObject({ maximized: false, rect: { width: 800, height: 700 } });
  });

  it('keeps a document window\'s Details and Contents open across a reload', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open({ kind: 'deliverable', entityId: 'dlv_1', title: 'Report', canonicalHref: '/library/dlv_1' });
    manager.updateMetadata('deliverable:dlv_1', { sidebarOpen: true, contentsOpen: true });
    const restored = parseWorkspaceWindows(serializeWorkspaceWindows(manager.snapshot()), safe1440);
    expect(restored[0]).toMatchObject({ sidebarOpen: true, contentsOpen: true });
    manager.updateMetadata('deliverable:dlv_1', { sidebarOpen: false, contentsOpen: false });
    const closed = parseWorkspaceWindows(serializeWorkspaceWindows(manager.snapshot()), safe1440);
    expect(closed[0].sidebarOpen).toBeUndefined();
    expect(closed[0].contentsOpen).toBeUndefined();
  });

  it('persists the size kind and saves the width without the side panel', () => {
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.open(chat('c'));
    manager.open(chat('u'));
    manager.resize('conversation:u', 600, 500);
    manager.setSidebar('conversation:c', 352);
    const restored = new WorkspaceManager('desktop', safe1440);
    restored.hydrate(serializeWorkspaceWindows(manager.snapshot()));
    // Saved without the panel's growth, with the panel still open: it grows the window again once it reports.
    expect(state(restored, 'conversation:c')).toMatchObject({
      sizing: 'default', sidebar: { open: true, extraWidth: 0 }, rect: { width: 688 },
    });
    expect(state(restored, 'conversation:u')).toMatchObject({ sizing: 'user', rect: { width: 600 } });
    restored.setContentWidths({ conversation: 740, document: 780, compact: 560 });
    expect(rects(restored).c.width).toBe(740);
    expect(rects(restored).u.width).toBe(600);
    restored.setSidebar('conversation:c', 352);
    expect(rects(restored).c.width).toBe(740 + 352);
    restored.setSidebar('conversation:c', 0);
    expect(rects(restored).c.width).toBe(740);
  });

  it('keeps layouts saved before windows recorded their size kind as the user made them', () => {
    const legacy = JSON.stringify({ version: 1, windows: [{
      ...chat('old'), key: 'conversation:old', rect: { x: 300, y: 16, width: 688, height: 780 },
      restoreRect: null, minimized: false, zOrder: 1, switcherOrder: 1,
    }] });
    const manager = new WorkspaceManager('desktop', safe1440);
    manager.hydrate(legacy);
    expect(state(manager, 'conversation:old').sizing).toBe('user');
    manager.setContentWidths({ conversation: 740, document: 780, compact: 560 });
    expect(rects(manager).old).toEqual({ x: 300, y: 16, width: 688, height: 780 });
  });
});

describe('workspace geometry', () => {
  it('classifies devices', () => {
    expect(workspaceDeviceClass(767, false)).toBe('phone');
    expect(workspaceDeviceClass(1024, true)).toBe('tablet');
    expect(workspaceDeviceClass(1440, false)).toBe('desktop');
  });

  it('puts the pointer in a snap zone only within a few px of the edge, and flags it pushed once it reaches the edge', () => {
    expect(workspaceSnapZone(safe.x + 100, safe.y + 5, safe)).toEqual({ target: 'maximize', pushed: false });
    expect(workspaceSnapZone(safe.x + 100, safe.y, safe)).toEqual({ target: 'maximize', pushed: true });
    expect(workspaceSnapZone(safe.x + 5, safe.y + 100, safe)).toEqual({ target: 'left', pushed: false });
    expect(workspaceSnapZone(safe.x - 3, safe.y + 100, safe)).toEqual({ target: 'left', pushed: true });
    expect(workspaceSnapZone(safe.x + safe.width - 5, safe.y + 100, safe)).toEqual({ target: 'right', pushed: false });
    expect(workspaceSnapZone(safe.x + 20, safe.y + 100, safe)).toBeNull();
    expect(workspaceSnapZone(safe.x + safe.width - 20, safe.y + 100, safe)).toBeNull();
    expect(workspaceSnapZone(safe.x + 100, safe.y + 20, safe)).toBeNull();
  });

  it('clamps position and min/max dimensions to the safe workspace', () => {
    expect(clampWorkspaceRect({
      x: -500, y: 9999, width: 100, height: 9999,
    }, safe)).toEqual({ x: 240, y: 64, width: 360, height: 800 });
  });

  it('produces centered and exact split/maximize presets', () => {
    // Centred below the 28 px maximize zone.
    expect(workspacePresetRect('center', safe, 'desktop')).toEqual({ x: 496, y: 92, width: 688, height: 772 });
    expect(workspacePresetRect('left', safe, 'desktop')).toEqual({
      x: 240, y: 64, width: 600, height: 800,
    });
    expect(workspacePresetRect('right', safe, 'desktop')).toEqual({
      x: 840, y: 64, width: 600, height: 800,
    });
    expect(workspacePresetRect('maximize', safe, 'tablet')).toEqual(safe);
  });

  it('uses content bounds for the full vertical paint area without bottom or vertical workspace insets', () => {
    expect(workspaceSafeRectFromContent(
      { top: 24, right: 1210, bottom: 834, left: 56 },
      { top: 0, right: 0, bottom: 0, left: 0 },
      0,
      1210,
    )).toEqual({
      x: 68,
      y: 24,
      width: 1130,
      height: 810,
    });
  });

  it('subtracts the measured dock height and gap and restores the base safe rectangle', () => {
    expect(workspaceSafeRectWithDock(safe, 64)).toEqual({ ...safe, height: 724 });
    expect(workspaceSafeRectWithDock(safe, 0)).toEqual(safe);
    expect(workspaceSafeRectWithDock({ ...safe, height: 50 }, 64)).toEqual({
      ...safe,
      height: 0,
    });
  });

  it('uses the dock top edge so bottom safe-area offsets are fully reserved', () => {
    const dockHeight = 64;
    const bottomSafeInset = 28;
    const dockBottomGap = 12;
    const dockTop = safe.y + safe.height - bottomSafeInset - dockBottomGap - dockHeight;

    const dockSafe = workspaceSafeRectAboveDock(safe, dockTop);

    expect(dockSafe).toEqual({
      ...safe,
      height: safe.height - bottomSafeInset - dockBottomGap - dockHeight - WORKSPACE_DOCK_GAP,
    });
    expect(workspacePresetRect('maximize', dockSafe, 'tablet')).toEqual(dockSafe);
    expect(workspacePresetRect('left', dockSafe, 'tablet').height).toBe(dockSafe.height);
    expect(workspaceSafeRectAboveDock(safe, null)).toEqual(safe);
  });

  it('uses a user-scoped client storage key', () => {
    expect(dashboardWorkspaceStorageKey(' User@Example.COM ')).toBe(
      'cognis.dashboard.workspace.v1:user%40example.com',
    );
  });
});

it('excludes ephemeral attention windows from serialization and hydration', () => {
  const manager = new WorkspaceManager('desktop', safe);
  manager.open(input('conversation-1'));
  manager.open({ ...input('approval-1', 'attention'), ephemeral: true });

  const serialized = serializeWorkspaceWindows(get(manager));
  expect(serialized).not.toContain('approval-1');
  expect(parseWorkspaceWindows(serialized, safe)).toHaveLength(1);
});

describe('WorkspaceManager', () => {
  it('deduplicates, focuses, and closes explicitly', () => {
    const closed = vi.fn();
    const manager = new WorkspaceManager('desktop', safe, closed);
    expect(manager.open(input('one')).status).toBe('opened');
    expect(manager.open(input('one')).status).toBe('focused');
    manager.open(input('two', 'task'));
    manager.open(input('three', 'agent'));
    manager.open(input('four'));
    manager.open(input('five'));
    manager.close('task:two');
    expect(closed).toHaveBeenCalledWith(expect.objectContaining({ entityId: 'two' }));
    expect(get(manager)).toHaveLength(4);
  });

  it('publishes focus and restore as one atomic store update', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('one'));
    manager.open(input('two'));
    let emissions = 0;
    const unsubscribe = manager.subscribe(() => { emissions += 1; });
    emissions = 0;

    manager.focus('conversation:one');
    expect(emissions).toBe(1);
    expect(get(manager).find((window) => window.key === 'conversation:one')).toMatchObject({
      key: 'conversation:one',
      zOrder: 2,
      focusRevision: 2,
    });
    expect(get(manager).map((window) => window.key)).toEqual([
      'conversation:one',
      'conversation:two',
    ]);

    manager.minimize('conversation:one');
    emissions = 0;
    manager.restore('conversation:one');
    expect(emissions).toBe(1);
    expect(get(manager).find((window) => window.key === 'conversation:one')).toMatchObject({
      key: 'conversation:one',
      minimized: false,
      zOrder: 2,
      focusRevision: 3,
    });
    expect(get(manager).map((window) => window.key)).toEqual([
      'conversation:one',
      'conversation:two',
    ]);
    unsubscribe();
  });

  it('keeps switcher order stable through focus, visibility, metadata, geometry, and persistence', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('a'));
    manager.open(input('b'));
    manager.open(input('c'));
    manager.focus('conversation:b');
    manager.focus('conversation:a');
    manager.minimize('conversation:c');
    manager.restore('conversation:c');
    manager.updateMetadata('conversation:b', { title: 'Updated B', status: 'running' });
    manager.invalidate('conversation', 'b');
    manager.setSafeRect({ x: 0, y: 0, width: 900, height: 600 });

    expect([...get(manager)].sort((left, right) => left.switcherOrder - right.switcherOrder)
      .map((window) => window.key)).toEqual([
      'conversation:a',
      'conversation:b',
      'conversation:c',
    ]);
    expect(manager.focusedTopVisibleKey()).toBe('conversation:c');

    const restored = new WorkspaceManager('desktop', safe);
    restored.hydrate(serializeWorkspaceWindows(manager.snapshot()));
    expect([...get(restored)].sort((left, right) => left.switcherOrder - right.switcherOrder)
      .map((window) => window.key)).toEqual([
      'conversation:a',
      'conversation:b',
      'conversation:c',
    ]);
  });

  it('reorders only switcher order and ignores invalid or unchanged requests', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('a'));
    manager.open(input('b'));
    manager.open(input('c'));
    manager.focus('conversation:b');
    const before = get(manager).map((window) => ({
      key: window.key,
      zOrder: window.zOrder,
      minimized: window.minimized,
      rect: window.rect,
    }));

    expect(manager.reorderSwitcher('conversation:b', 'conversation:a', 'before')).toBe(true);
    expect([...get(manager)].sort((left, right) => left.switcherOrder - right.switcherOrder)
      .map((window) => window.key)).toEqual(['conversation:b', 'conversation:a', 'conversation:c']);
    expect(get(manager).map((window) => ({
      key: window.key,
      zOrder: window.zOrder,
      minimized: window.minimized,
      rect: window.rect,
    }))).toEqual(before);
    expect(manager.reorderSwitcher('missing', 'conversation:a', 'before')).toBe(false);
    expect(manager.reorderSwitcher('conversation:b', 'missing', 'before')).toBe(false);
    expect(manager.reorderSwitcher('conversation:b', 'conversation:b', 'after')).toBe(false);

    const restored = new WorkspaceManager('desktop', safe);
    restored.hydrate(serializeWorkspaceWindows(manager.snapshot()));
    expect([...get(restored)].sort((left, right) => left.switcherOrder - right.switcherOrder)
      .map((window) => window.key)).toEqual(['conversation:b', 'conversation:a', 'conversation:c']);
  });

  it.each([
    ['desktop', { x: 0, y: 0, width: 1024, height: 768 }],
    ['desktop', { x: 0, y: 0, width: 1366, height: 1024 }],
    ['tablet', { x: 0, y: 0, width: 1024, height: 768 }],
  ] as const)('opens six %s windows one after another, the latest focused and on screen (%o)', (device, area) => {
    const manager = new WorkspaceManager(device, area);
    for (let index = 0; index < 6; index += 1) {
      expect(manager.open(input(String(index)))).toEqual({ status: 'opened', key: `conversation:${index}` });
    }
    const windows = get(manager);
    expect(windows.filter((window) => !window.minimized)).toHaveLength(6);
    expect(manager.focusedTopVisibleKey()).toBe('conversation:5');
    const latest = windows.find((window) => window.key === 'conversation:5')!;
    expect(latest.rect.x).toBeGreaterThanOrEqual(area.x);
    expect(latest.rect.y).toBeGreaterThanOrEqual(area.y);
    expect(latest.rect.x + latest.rect.width).toBeLessThanOrEqual(area.x + area.width);
    expect(latest.rect.y + latest.rect.height).toBeLessThanOrEqual(area.y + area.height);
  });

  it('never refuses to open: a full set drops its least recently used minimized window, never a guarded one', () => {
    const manager = new WorkspaceManager('desktop', safe);
    for (let index = 0; index < MAX_RETAINED_WORKSPACE_WINDOWS; index += 1) {
      expect(manager.open(input(String(index))).status).toBe('opened');
      manager.minimize(`conversation:${index}`);
    }
    expect(get(manager)).toHaveLength(MAX_RETAINED_WORKSPACE_WINDOWS);
    manager.registerCloseGuard('conversation:0', () => false);
    expect(manager.open(input('overflow'))).toEqual({ status: 'opened', key: 'conversation:overflow' });
    const keys = get(manager).map((window) => window.key);
    expect(keys).toHaveLength(MAX_RETAINED_WORKSPACE_WINDOWS);
    expect(keys).toContain('conversation:0');
    expect(keys).not.toContain('conversation:1');
  });

  it('adds a window to a full set of shown windows rather than refusing', () => {
    const manager = new WorkspaceManager('desktop', safe);
    for (let index = 0; index < MAX_RETAINED_WORKSPACE_WINDOWS; index += 1) manager.open(input(String(index)));
    expect(manager.open(input('overflow')).status).toBe('opened');
    expect(get(manager)).toHaveLength(MAX_RETAINED_WORKSPACE_WINDOWS + 1);
  });

  it('shows about one window per 220 px, between 3 and 8', () => {
    expect([1366, 1440, 1024, 768, 3000].map(visibleWindowLimit)).toEqual([6, 6, 4, 3, 8]);
  });

  it('minimizes the least recently used shown windows beyond the limit, sparing the front one and unsent work', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    for (let index = 0; index < 8; index += 1) manager.open(input(String(index)));
    manager.focus('conversation:0');
    const holding = new Set(['conversation:1']);
    await manager.limitVisible(6, async (window) => holding.has(window.key));
    const shown = get(manager).filter((window) => !window.minimized).map((window) => window.key);
    // 1 has gone longest unused but holds a draft; 2 and 3 give way, the front window 0 stays.
    expect(shown.sort()).toEqual(['conversation:0', 'conversation:1', 'conversation:4', 'conversation:5', 'conversation:6', 'conversation:7']);
    expect(get(manager)).toHaveLength(8);
  });

  it('leaves the shown windows alone when every candidate holds unsent work', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    for (let index = 0; index < 4; index += 1) manager.open(input(String(index)));
    await manager.limitVisible(2, async () => true);
    expect(get(manager).filter((window) => !window.minimized)).toHaveLength(4);
  });

  it('limits nothing on a phone', async () => {
    const manager = new WorkspaceManager('desktop', safe);
    for (let index = 0; index < 4; index += 1) manager.open(input(String(index)));
    manager.setDevice('phone');
    await manager.limitVisible(2, async () => false);
    expect(get(manager).filter((window) => !window.minimized)).toHaveLength(4);
  });

  it('restores a minimized window while five others are visible', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('minimized'));
    manager.minimize('conversation:minimized');
    for (let index = 0; index < 5; index += 1) manager.open(input(`visible-${index}`));

    expect(manager.restore('conversation:minimized')).toEqual({ status: 'restored', key: 'conversation:minimized' });
    expect(get(manager).filter((window) => !window.minimized)).toHaveLength(6);
    expect(manager.focusedTopVisibleKey()).toBe('conversation:minimized');
  });

  it('keeps minimized windows mounted and preserves identity through restore', () => {
    const visibility = vi.fn();
    const manager = new WorkspaceManager('desktop', safe, undefined, visibility);
    manager.open(input('one'));
    const key = get(manager)[0].key;
    manager.minimize(key);
    expect(get(manager)[0]).toMatchObject({ key, minimized: true });
    manager.restore(key);
    expect(get(manager)[0]).toMatchObject({ key, minimized: false });
    expect(visibility.mock.calls).toEqual([
      [expect.objectContaining({ key }), false],
      [expect.objectContaining({ key }), true],
    ]);
  });

  it('minimizes and restores the exact visible set without changing persisted workspace state', () => {
    const visibility = vi.fn();
    const manager = new WorkspaceManager('desktop', safe, undefined, visibility);
    manager.open(input('a'));
    manager.open(input('b', 'task'));
    manager.open(input('c'));
    manager.focus('task:b');
    const before = manager.snapshot();
    const serializedBefore = serializeWorkspaceWindows(before);

    expect(manager.showDashboard()).toEqual({ status: 'minimized', count: 3 });
    expect(manager.hasDashboardSnapshot()).toBe(true);
    expect(get(manager).every((window) => window.minimized)).toBe(true);
    expect(manager.restoreDashboard()).toEqual({ status: 'restored', count: 3 });
    expect(manager.hasDashboardSnapshot()).toBe(false);
    expect(manager.snapshot().map((window) => ({
      key: window.key,
      minimized: window.minimized,
      rect: window.rect,
      switcherOrder: window.switcherOrder,
    }))).toEqual(before.map((window) => ({
      key: window.key,
      minimized: window.minimized,
      rect: window.rect,
      switcherOrder: window.switcherOrder,
    })));
    expect(manager.focusedTopVisibleKey()).toBe('task:b');
    expect(serializeWorkspaceWindows(manager.snapshot())).toBe(serializedBefore);
    expect(visibility.mock.calls.map(([window, visible]) => [window.key, visible])).toEqual([
      ['conversation:a', false],
      ['task:b', false],
      ['conversation:c', false],
      ['task:b', true],
      ['conversation:c', true],
      ['conversation:a', true],
    ]);
  });

  it('excludes pre-minimized windows and clears the dashboard snapshot after an explicit action', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('a'));
    manager.open(input('b'));
    manager.open(input('already-minimized'));
    manager.minimize('conversation:already-minimized');

    manager.showDashboard();
    expect(manager.hasDashboardSnapshot()).toBe(true);
    expect(manager.restoreDashboard()).toEqual({ status: 'restored', count: 2 });
    expect(get(manager).find((window) => window.key === 'conversation:already-minimized')?.minimized).toBe(true);

    manager.showDashboard();
    manager.reorderSwitcher('conversation:b', 'conversation:a', 'before');
    expect(manager.hasDashboardSnapshot()).toBe(false);
    expect(manager.restoreDashboard()).toEqual({ status: 'inactive', count: 0 });
    expect(get(manager).every((window) => window.minimized)).toBe(true);

    manager.restore('conversation:a');
    manager.restore('conversation:b');
    manager.showDashboard();
    manager.close('conversation:b');
    expect(manager.hasDashboardSnapshot()).toBe(false);
    expect(manager.restoreDashboard()).toEqual({ status: 'inactive', count: 0 });
    expect(get(manager).find((window) => window.key === 'conversation:b')).toBeUndefined();
  });

  it('restores every snapshot window and keeps the focused one on top after a device change', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('a'));
    manager.open(input('b'));
    manager.open(input('c'));
    manager.focus('conversation:b');
    manager.showDashboard();
    manager.setDevice('tablet');

    expect(manager.restoreDashboard()).toEqual({ status: 'restored', count: 3 });
    expect(manager.focusedTopVisibleKey()).toBe('conversation:b');
  });

  it('is idempotent when no windows are visible', () => {
    const manager = new WorkspaceManager('desktop', safe);
    expect(manager.showDashboard()).toEqual({ status: 'empty', count: 0 });
    expect(manager.restoreDashboard()).toEqual({ status: 'inactive', count: 0 });
    manager.open(input('minimized'));
    manager.minimize('conversation:minimized');
    expect(manager.showDashboard()).toEqual({ status: 'empty', count: 0 });
    expect(manager.hasDashboardSnapshot()).toBe(false);
  });

  it('keeps dashboard-only minimization out of the persisted snapshot', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('a'));
    manager.open(input('b'));
    manager.showDashboard();

    expect(manager.snapshot().every((window) => window.minimized)).toBe(true);
    expect(manager.persistentSnapshot().every((window) => !window.minimized)).toBe(true);
    expect(parseWorkspaceWindows(
      serializeWorkspaceWindows(manager.persistentSnapshot()),
      safe,
    ).every((window) => !window.minimized)).toBe(true);
  });

  it('persists and hydrates open geometry, minimization, ordering, and resolved identity', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('one'));
    manager.open(input('agent-one', 'agent'));
    manager.resize('conversation:one', 720, 510);
    manager.move('conversation:one', 310, 120);
    manager.minimize('conversation:one');
    manager.setResolvedConversation('agent:agent-one', 'resolved-conversation');
    const serialized = serializeWorkspaceWindows(manager.snapshot());
    const visibility = vi.fn();
    const restored = new WorkspaceManager('desktop', safe, undefined, visibility);

    restored.hydrate(serialized);

    expect(get(restored)).toEqual([
      expect.objectContaining({
        key: 'conversation:one',
        minimized: true,
        rect: { x: 310, y: 120, width: 720, height: 510 },
        refreshToken: 0,
      }),
      expect.objectContaining({
        key: 'agent:agent-one',
        minimized: false,
        resolvedConversationId: 'resolved-conversation',
        canonicalHref: '/chat/resolved-conversation',
      }),
    ]);
    expect(visibility).toHaveBeenCalledOnce();
    expect(visibility).toHaveBeenCalledWith(
      expect.objectContaining({ key: 'agent:agent-one' }),
      true,
    );
  });

  it('invalidates agent windows through their resolved conversation', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('agent-one', 'agent'));
    manager.setResolvedConversation('agent:agent-one', 'resolved-conversation');

    manager.invalidate('conversation', 'resolved-conversation');

    expect(manager.snapshot()[0].refreshToken).toBe(1);
  });

  it('rejects malformed, external, duplicate, and unsupported persisted windows', () => {
    const serialized = JSON.stringify({
      version: 1,
      windows: [
        {
          ...input('one'),
          key: 'forged',
          rect: { x: -1000, y: -1000, width: 9999, height: 9999 },
          restoreRect: null,
          minimized: false,
          zOrder: 8,
        },
        {
          ...input('one'),
          canonicalHref: 'javascript:alert(1)',
          rect: safe,
        },
        {
          ...input('external'),
          canonicalHref: '//example.com',
          rect: safe,
        },
        {
          ...input('backslash-external'),
          canonicalHref: '/\\evil.example',
          rect: safe,
        },
        {
          ...input('unknown'),
          kind: 'unknown',
          rect: safe,
        },
      ],
    });

    expect(parseWorkspaceWindows(serialized, safe)).toEqual([
      expect.objectContaining({
        key: 'conversation:one',
        rect: safe,
        zOrder: 1,
      }),
    ]);
    expect(parseWorkspaceWindows('{bad json', safe)).toEqual([]);
  });

  it('migrates persisted windows without switcher order from stored array order', () => {
    const serialized = JSON.stringify({
      version: 1,
      windows: [
        { ...input('second'), rect: safe, restoreRect: null, minimized: false, zOrder: 2 },
        { ...input('first'), rect: safe, restoreRect: null, minimized: false, zOrder: 1 },
      ],
    });

    const windows = parseWorkspaceWindows(serialized, safe);
    expect(windows.map((window) => window.key)).toEqual([
      'conversation:second',
      'conversation:first',
    ]);
    expect(activeWorkspaceWindowKey(windows)).toBe('conversation:second');
  });

  it('selects the highest visible window for active-surface keyboard handling', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('one', 'task'));
    manager.open(input('two', 'task'));
    const topKey = 'task:two';
    expect(activeWorkspaceWindowKey(get(manager))).toBe(topKey);
    manager.minimize(topKey);
    expect(activeWorkspaceWindowKey(get(manager))).toBe('task:one');
    manager.minimize('task:one');
    expect(activeWorkspaceWindowKey(get(manager))).toBeNull();
  });

  it('yields keyboard ownership to phone fallback and blocking overlays', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('one', 'task'));
    expect(workspaceKeyboardOwner(get(manager), true, false)).toBe('task:one');
    expect(workspaceKeyboardOwner(get(manager), false, false)).toBeNull();
    expect(workspaceKeyboardOwner(get(manager), true, true)).toBeNull();
  });

  it('dispatches Escape only to the focused top visible window without fanout', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('one', 'task'));
    manager.open(input('two', 'task'));
    manager.open(input('three', 'task'));
    const one = { handleEscape: vi.fn(() => false) };
    const two = { handleEscape: vi.fn(() => false) };
    const three = { handleEscape: vi.fn(() => true) };
    const targets = {
      'task:one': one,
      'task:two': two,
      'task:three': three,
    };

    expect(dispatchWorkspaceEscape(manager, targets, true, false)).toBe(true);
    expect(three.handleEscape).toHaveBeenCalledOnce();
    expect(two.handleEscape).not.toHaveBeenCalled();
    expect(one.handleEscape).not.toHaveBeenCalled();
    expect(get(manager)).toHaveLength(3);

    three.handleEscape.mockReturnValue(false);
    expect(dispatchWorkspaceEscape(manager, targets, true, false)).toBe(true);
    expect(get(manager).map((window) => window.key)).toEqual(['task:one', 'task:two']);
    expect(two.handleEscape).not.toHaveBeenCalled();
  });

  it('yields Escape to blocking overlays and skips minimized windows', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('one', 'task'));
    manager.open(input('two', 'task'));
    const one = { handleEscape: vi.fn(() => true) };
    const two = { handleEscape: vi.fn(() => true) };
    const targets = { 'task:one': one, 'task:two': two };

    expect(dispatchWorkspaceEscape(manager, targets, true, true)).toBe(false);
    expect(one.handleEscape).not.toHaveBeenCalled();
    expect(two.handleEscape).not.toHaveBeenCalled();

    manager.minimize('task:two');
    expect(dispatchWorkspaceEscape(manager, targets, true, false)).toBe(true);
    expect(one.handleEscape).toHaveBeenCalledOnce();
    expect(two.handleEscape).not.toHaveBeenCalled();
  });

  it('uses snap-first tablet geometry and restores prior geometry', () => {
    const manager = new WorkspaceManager('tablet', safe);
    manager.open(input('one'));
    expect(get(manager)[0].rect).toEqual(safe);
    manager.open(input('two'));
    expect(get(manager).map((window) => window.rect)).toEqual([
      workspacePresetRect('left', safe, 'tablet'),
      workspacePresetRect('right', safe, 'tablet'),
    ]);
    manager.applyPreset('conversation:one', 'maximize');
    manager.applyPreset('conversation:one', 'restore');
    expect(get(manager).find((window) => window.key === 'conversation:one')?.rect)
      .toEqual(workspacePresetRect('left', safe, 'tablet'));
  });

  it('moves, resizes, reclamps, updates metadata, and invalidates only matches', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('one'));
    manager.open(input('task', 'task'));
    manager.move('conversation:one', -100, -100);
    manager.resize('conversation:one', 9999, 100);
    expect(get(manager)[0].rect).toEqual({ x: 240, y: 64, width: 1200, height: 320 });
    manager.updateMetadata('conversation:one', { title: 'Updated', status: 'closed' });
    manager.invalidate('conversation', 'one');
    manager.invalidate('task', 'elsewhere');
    manager.open(input('schedule', 'schedule'));
    manager.invalidate('schedule', 'schedule');
    expect(get(manager)[0]).toMatchObject({
      title: 'Updated', status: 'closed', refreshToken: 1,
    });
    expect(get(manager)[1].refreshToken).toBe(0);
    expect(get(manager)[2].refreshToken).toBe(1);
    manager.setSafeRect({ x: 0, y: 0, width: 800, height: 600 });
    expect(get(manager)[0].rect.width).toBe(800);
  });

  it('resizes snapped windows when dock-safe geometry shrinks and restores', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('maximized'));
    manager.applyPreset('conversation:maximized', 'maximize');
    const dockSafe = workspaceSafeRectWithDock(safe, 64);

    manager.setSafeRect(dockSafe);
    expect(get(manager)[0].rect).toEqual(dockSafe);

    manager.setSafeRect(safe);
    expect(get(manager)[0].rect).toEqual(safe);
  });

  it('preserves floating restore geometry while the dock safe rectangle is temporary', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('restorable'));
    const floating = get(manager)[0].rect;
    manager.applyPreset('conversation:restorable', 'maximize');

    manager.setSafeRect(workspaceSafeRectWithDock(safe, 64));
    manager.setSafeRect(safe);
    manager.applyPreset('conversation:restorable', 'restore');

    expect(get(manager)[0].rect).toEqual(floating);
  });

  it('does not clamp restore geometry when the unchanged device is synchronized', () => {
    const manager = new WorkspaceManager('desktop', safe);
    manager.open(input('same-device'));
    const key = 'conversation:same-device';
    const floating = {
      x: safe.x + 100,
      y: safe.y + safe.height - 420,
      width: 700,
      height: 400,
    };
    manager.resize(key, floating.width, floating.height);
    manager.move(key, floating.x, floating.y);
    manager.applyPreset(key, 'maximize');

    manager.setSafeRect(workspaceSafeRectAboveDock(safe, safe.y + safe.height - 100));
    manager.setDevice('desktop');
    manager.setSafeRect(safe);
    manager.applyPreset(key, 'restore');

    expect(get(manager)[0].rect).toEqual(floating);
  });
});
