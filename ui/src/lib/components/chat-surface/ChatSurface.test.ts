import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { tick } from 'svelte';

import ChatSurface from './ChatSurface.svelte';
import { clearActivityOverview, setActivityOverview } from '$lib/activityOverviewCache';
import { offlineCache } from '$lib/offline/cache';
import { conversationTimelineScope, type ActivityOverviewResponse, type TimelineScope } from '$lib/chat-v2/types';

/** The activity overview the server returns for the requested scope. */
function overview(scope: TimelineScope, workstreams: unknown[] = []) {
  return { scope, workstreams, summary: { mutations: 0, commands: 0, changed_files: 0, artifacts: 0 }, recent: {} };
}
const requests = vi.hoisted(() => ({
  detail: vi.fn(), managedAction: vi.fn(), activityOverview: vi.fn(), snapshot: vi.fn(), goto: vi.fn(),
}));
vi.mock('$app/navigation', () => ({ goto: requests.goto }));
vi.mock('$lib/stores/confirm', () => ({ confirmAction: vi.fn(async () => true) }));
vi.mock('$lib/chat-v2/api', () => ({
  chatV2Api: { activityOverview: requests.activityOverview, snapshot: requests.snapshot },
}));

vi.mock('$lib/api/client', () => ({
  api: {
    agents: { detail: vi.fn(async (agentId: string) => ({ agent_id: agentId, name: agentId })) },
    conversations: {
      detail: requests.detail,
      managedAction: requests.managedAction,
      sessions: vi.fn(async () => [
        {
          session_id: 'session-root',
          conversation_id: 'conversation-one',
          parent_session_id: null,
          previous_session_id: 'session-predecessor',
          activity_scope_id: 'scope-one',
        },
        {
          session_id: 'session-predecessor',
          conversation_id: 'conversation-one',
          parent_session_id: null,
          previous_session_id: null,
          activity_scope_id: 'scope-one',
        },
      ]),
    },
  },
}));
vi.mock('$lib/components/chat-surface/SurfaceConversation.svelte', async () => (
  import('./ChatSurface.chat-test-fixture.svelte')
));
vi.mock('$lib/components/inspector/SharedInspectorTabs.svelte', async () => (
  import('./ChatSurface.inspector-test-fixture.svelte')
));
vi.mock('$lib/components/session/SessionDetailsButton.svelte', async () => (
  import('./ChatSurface.session-button-test-fixture.svelte')
));

let observedWidth = 1000;
const resizeCallbacks = new Set<ResizeObserverCallback>();

describe('ChatSurface window', () => {
  // The conversation's state belongs to the signed-in account.
  beforeEach(async () => { await offlineCache.setOwner('surface-window@example.com'); });
  afterEach(async () => { await offlineCache.setOwner(null); });
  beforeEach(() => {
    // The window reads its conversation's active session and access from the conversation itself.
    requests.detail.mockReset().mockImplementation(async (id: string) => ({
      conversation_id: id, agent_id: 'agent', active_session_id: 'session-root', is_readonly_for_caller: false,
    }));
    requests.managedAction.mockReset();
    requests.goto.mockReset();
    requests.snapshot.mockReset().mockRejectedValue(new Error('no snapshot in tests'));
    clearActivityOverview();
    requests.activityOverview.mockReset().mockImplementation(async (scope: TimelineScope) => overview(scope));
  });
  beforeAll(async () => {
    // The inspector loads on first open; load it once so every test opens it at once.
    await import('$lib/components/inspector/SharedInspectorTabs.svelte');
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly callback: ResizeObserverCallback) {}

      observe(target: Element): void {
        resizeCallbacks.add(this.callback);
        this.callback([{
          target,
          contentRect: { width: observedWidth },
        } as unknown as ResizeObserverEntry], this as unknown as ResizeObserver);
      }

      disconnect(): void {
        resizeCallbacks.delete(this.callback);
      }

      unobserve(): void {}
    });
    Object.defineProperty(HTMLElement.prototype, 'setPointerCapture', {
      configurable: true,
      value: vi.fn(),
    });
    Object.defineProperty(HTMLElement.prototype, 'releasePointerCapture', {
      configurable: true,
      value: vi.fn(),
    });
    Object.defineProperty(HTMLElement.prototype, 'hasPointerCapture', {
      configurable: true,
      value: () => true,
    });
  });

  async function expandManagedActions(): Promise<void> {
    const toggle = await screen.findByRole('button', { name: 'Actions' });
    if (toggle.getAttribute('aria-expanded') === 'false') await fireEvent.click(toggle);
  }

  it('uses the canonical root backing sessions, including successors of the selected session', async () => {
    requests.activityOverview.mockImplementation(async (scope: TimelineScope) => overview(scope, [{
      key: 'root', root_key: 'root', session_id: 'session-next',
      backing_session_ids: ['session-predecessor', 'session-root', 'session-next'],
    }]));
    render(ChatSurface, { variant: 'window', conversationId: 'conversation-one' });
    await waitFor(() => expect(screen.getByTestId('compact-chat-controller-sessions')).toHaveTextContent('session-predecessor,session-root,session-next'));
  });

  it('does not apply a cached overview after the account changed while it was handed out', async () => {
    const scope = conversationTimelineScope('conversation-one');
    setActivityOverview(scope, {
      schema_version: 2, projection_version: 'test', scope,
      summary: { mutations: 0, commands: 0, changed_files: 0, artifacts: 0 },
      materialization: { state: 'live' }, recent: {}, graph_fingerprint: 'graph', graph_truncated: false,
      work_revision: 1, graph_revision: 1,
      workstreams: [{ key: 'root', root_key: 'root', session_id: 'session-next',
        backing_session_ids: ['session-predecessor', 'session-root', 'session-next'] }],
    } as unknown as ActivityOverviewResponse);
    render(ChatSurface, { variant: 'window', conversationId: 'conversation-one' });
    // The fresh cache hit is already on its way to the workspace when the account changes.
    void offlineCache.setOwner('other-account@example.com');
    await tick();
    await tick();
    try {
      expect(screen.getByTestId('compact-chat-controller-sessions')).not.toHaveTextContent('session-next');
    } finally {
      await offlineCache.setOwner(null);
    }
  });

  it('refreshes managed controls when a selected conversation becomes idle', async () => {
    const managed = (turn_state: string) => ({
      conversation_id: 'conversation-managed-a', has_active_turn: turn_state === 'running',
      managed_agent: { conversation_state: 'open', turn_state },
    });
    requests.detail.mockResolvedValue(managed('running'));
    render(ChatSurface, { variant: 'window', conversationId: 'conversation-parent' });
    await fireEvent.click(screen.getByRole('button', { name: 'View conversation-managed-a' }));
    await expandManagedActions();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).toBeDisabled());
    expect(screen.getByTestId('compact-chat-scope')).toHaveTextContent('conversation:conversation-managed-a');
    requests.detail.mockResolvedValue(managed('idle'));
    await fireEvent.click(screen.getByRole('button', { name: 'Runtime idle' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).not.toBeDisabled());
  });

  it('opens the take-control follow-up when the managed conversation remains selected', async () => {
    requests.detail.mockImplementation(async (id: string) => ({
      conversation_id: id, has_active_turn: false,
      managed_agent: { conversation_state: 'open', turn_state: 'idle' },
    }));
    requests.managedAction.mockResolvedValue({
      managed_agent: { conversation_state: 'closed', turn_state: 'idle' },
      result: { conversation_id: 'conversation-follow-up-a' },
    });
    render(ChatSurface, { variant: 'window', conversationId: 'conversation-parent' });
    await fireEvent.click(screen.getByRole('button', { name: 'View conversation-managed-a' }));
    await expandManagedActions();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Take control' })).not.toBeDisabled());
    await fireEvent.click(screen.getByRole('button', { name: 'Take control' }));
    await waitFor(() => expect(requests.goto).toHaveBeenCalledWith('/chat/conversation-follow-up-a'));
  });

  it('restores parent conversations in the workspace rather than navigating to the same URL', async () => {
    requests.detail.mockImplementation(async (id: string) => ({
      conversation_id: id, has_active_turn: true,
      managed_agent: {
        conversation_state: 'open', turn_state: 'running',
        controller_conversation_id: id === 'conversation-managed-b' ? 'conversation-managed-a' : 'conversation-parent',
      },
    }));
    render(ChatSurface, { variant: 'window', conversationId: 'conversation-parent' });
    await fireEvent.click(screen.getByRole('button', { name: 'View conversation-managed-a' }));
    await waitFor(() => expect(screen.getByRole('link', { name: 'Parent conversation' })).toHaveAttribute('href', '/chat/conversation-parent'));
    await fireEvent.click(screen.getByRole('button', { name: 'View conversation-managed-b' }));
    await waitFor(() => expect(screen.getByRole('link', { name: 'Parent conversation' })).toHaveAttribute('href', '/chat/conversation-managed-a'));
    await fireEvent.click(screen.getByRole('link', { name: 'Parent conversation' }));
    await waitFor(() => expect(screen.getByTestId('compact-chat-scope')).toHaveTextContent('conversation:conversation-managed-a'));
    await waitFor(() => expect(screen.getByRole('link', { name: 'Parent conversation' })).toHaveAttribute('href', '/chat/conversation-parent'));
    await fireEvent.click(screen.getByRole('link', { name: 'Parent conversation' }));
    await waitFor(() => expect(screen.getByTestId('compact-chat-scope')).toHaveTextContent('conversation:conversation-parent'));
    expect(screen.queryByTestId('managed-conversation-controls')).not.toBeInTheDocument();
    expect(requests.goto).not.toHaveBeenCalled();
  });

  it.each(['Continue', 'Take control'])('does not apply delayed %s to a subsequently selected conversation', async (actionLabel) => {
    requests.detail.mockImplementation(async (id: string) => ({
      conversation_id: id, has_active_turn: false,
      managed_agent: { conversation_state: 'open', turn_state: 'idle' },
    }));
    let complete!: (response: unknown) => void;
    requests.managedAction.mockReturnValue(new Promise(resolve => { complete = resolve; }));
    render(ChatSurface, { variant: 'window', conversationId: 'conversation-parent' });
    await fireEvent.click(screen.getByRole('button', { name: 'View conversation-managed-a' }));
    await expandManagedActions();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).not.toBeDisabled());
    await fireEvent.click(screen.getByRole('button', { name: actionLabel }));
    await waitFor(() => expect(requests.managedAction).toHaveBeenCalledOnce());
    await fireEvent.click(screen.getByRole('button', { name: 'View conversation-managed-b' }));
    await expandManagedActions();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Continue' })).not.toBeDisabled());
    complete({ managed_agent: { conversation_state: 'open', turn_state: 'running' }, result: { conversation_id: 'conversation-follow-up-a' } });
    await tick();
    expect(screen.getByTestId('compact-chat-scope')).toHaveTextContent('conversation:conversation-managed-b');
    expect(screen.getByRole('button', { name: 'Continue' })).not.toBeDisabled();
    expect(requests.goto).not.toHaveBeenCalled();
  });

  it('does not reopen a child when its pending lookup completes after restoring the parent', async () => {
    requests.detail.mockImplementation(async (id: string) => ({
      conversation_id: id, has_active_turn: false,
      managed_agent: { conversation_state: 'open', turn_state: 'idle', controller_conversation_id: 'conversation-parent' },
    }));
    render(ChatSurface, { variant: 'window', conversationId: 'conversation-parent' });
    await fireEvent.click(screen.getByRole('button', { name: 'View conversation-managed-a' }));
    await screen.findByRole('link', { name: 'Parent conversation' });
    let complete!: (workstreams: unknown[]) => void;
    requests.activityOverview.mockReset().mockImplementation((scope: TimelineScope) => new Promise(resolve => {
      complete = workstreams => resolve(overview(scope, workstreams));
    }));
    await fireEvent.click(screen.getByRole('button', { name: 'View unresolved session' }));
    await waitFor(() => expect(requests.activityOverview).toHaveBeenCalledOnce());
    await fireEvent.click(screen.getByRole('link', { name: 'Parent conversation' }));
    await waitFor(() => expect(screen.getByTestId('compact-chat-scope')).toHaveTextContent('conversation:conversation-parent'));
    complete([{
      key: 'session:session-delayed', kind: 'delegate', parent_key: 'session:root',
      session_id: 'session-delayed', conversation_id: 'conversation-managed-a',
      agent_id: 'agent-1', title: 'Delayed child', status: 'completed',
    }]);
    await tick();
    expect(screen.getByTestId('compact-chat-scope')).toHaveTextContent('conversation:conversation-parent');
    expect(screen.queryByTestId('managed-conversation-controls')).not.toBeInTheDocument();
    expect(requests.goto).not.toHaveBeenCalled();
  });

  beforeEach(() => {
    observedWidth = 1000;
    window.localStorage.clear();
  });

  function resizeContainers(width: number): void {
    observedWidth = width;
    for (const callback of resizeCallbacks) {
      callback([{
        target: document.body,
        contentRect: { width },
      } as unknown as ResizeObserverEntry], {} as ResizeObserver);
    }
  }

  it('toggles a header-controlled desktop inspector without remounting chat', async () => {
    const first = render(ChatSurface, { variant: 'window',
      conversationId: 'conversation-one',
      inspectorControlInHeader: true,
    });

    const firstDraft = screen.getByTestId('compact-chat-draft-conversation-one');
    await fireEvent.input(firstDraft, { target: { value: 'preserved draft' } });

    expect(screen.queryByTestId('conversation-mobile-inspector-control')).not.toBeInTheDocument();
    await first.component.toggleInspector(false);

    expect(screen.queryByTestId('dashboard-conversation-inspector-conversation-one-desktop')).not.toBeInTheDocument();
    expect(screen.getByTestId('compact-chat-draft-conversation-one')).toBe(firstDraft);
    expect(firstDraft).toHaveValue('preserved draft');

    await first.component.toggleInspector(true);
    const inspector = screen.getByTestId('dashboard-conversation-inspector-conversation-one-desktop');
    expect(first.component.getInspectorState()).toEqual({ open: true, controlsId: inspector.id });

    // The same conversation in a second surface controls its own inspector.
    const second = render(ChatSurface, { variant: 'panel', conversationId: 'conversation-one', inspectorOpen: true });
    await second.component.toggleInspector(true);
    expect(second.component.getInspectorState().controlsId).not.toBe(inspector.id);
    expect(document.getElementById(second.component.getInspectorState().controlsId)).not.toBeNull();
  });

  it('shows the root context usage from the displayed timeline without a session snapshot', async () => {
    const view = render(ChatSurface, { variant: 'window',
      conversationId: 'conversation-one', inspectorControlInHeader: true,
    });
    await view.component.toggleInspector(true);
    await fireEvent.click(screen.getByRole('button', { name: 'Runtime context' }));
    const tokens = () => screen.getByTestId('dashboard-conversation-inspector-conversation-one-context-tokens');
    await waitFor(() => expect(tokens()).toHaveTextContent('4321'));
    expect(requests.snapshot).not.toHaveBeenCalled();

    // After rotation the earlier session's usage is not shown as the new one's;
    // the new session's own diagnostics are read instead.
    await fireEvent.click(screen.getByRole('button', { name: 'Rotate session' }));
    await waitFor(() => expect(requests.snapshot).toHaveBeenCalledWith(
      expect.objectContaining({ session_id: 'session-rotated' }), expect.anything(),
    ));
    expect(tokens()).toHaveTextContent('');
  });

  it('falls back to the session diagnostics when the timeline fails or drops its measurement', async () => {
    const view = render(ChatSurface, { variant: 'window',
      conversationId: 'conversation-one', inspectorControlInHeader: true,
    });
    await view.component.toggleInspector(true);
    await fireEvent.click(screen.getByRole('button', { name: 'Runtime context' }));
    const tokens = () => screen.getByTestId('dashboard-conversation-inspector-conversation-one-context-tokens');
    await waitFor(() => expect(tokens()).toHaveTextContent('4321'));
    await fireEvent.click(screen.getByRole('button', { name: 'Timeline failed' }));
    await waitFor(() => expect(requests.snapshot).toHaveBeenCalledWith(
      expect.objectContaining({ session_id: 'session-root' }), expect.anything(),
    ));
    expect(tokens()).toHaveTextContent('');
  });

  it('does not show usage measured for another session as the displayed one', async () => {
    const view = render(ChatSurface, { variant: 'window',
      conversationId: 'conversation-one', inspectorControlInHeader: true,
    });
    await view.component.toggleInspector(true);
    await fireEvent.click(screen.getByRole('button', { name: 'Runtime context for another session' }));
    await waitFor(() => expect(requests.snapshot).toHaveBeenCalledWith(
      expect.objectContaining({ session_id: 'session-root' }), expect.anything(),
    ));
    expect(screen.getByTestId('dashboard-conversation-inspector-conversation-one-context-tokens'))
      .toHaveTextContent('');
  });

  it('switches narrow containers to a collapsed overlay without unmounting chat', async () => {
    observedWidth = 700;
    const view = render(ChatSurface, { variant: 'window', conversationId: 'conversation-mobile' });

    await waitFor(() => expect(screen.getByTestId('chat-surface')).toHaveAttribute('data-layout', 'narrow'));
    expect(screen.getByTestId('dashboard-conversation-chat')).toBeInTheDocument();
    await view.component.toggleInspector(true);
    expect(screen.getByTestId('dashboard-conversation-chat')).toBeInTheDocument();
    const mobileInspector = screen.getByTestId('dashboard-conversation-inspector-conversation-mobile-mobile');
    expect(mobileInspector).toBeInTheDocument();
    expect(mobileInspector).toHaveClass('inset-0', 'isolate', 'w-full', 'bg-canvas');
    expect(mobileInspector).not.toHaveClass('bg-canvas/98');
    await waitFor(() => expect(document.activeElement).toBe(mobileInspector));
    expect(screen.getByTestId('dashboard-conversation-chat')).toHaveAttribute('aria-hidden', 'true');

    await fireEvent.keyDown(mobileInspector, { key: 'Escape' });
    await waitFor(() => {
      expect(screen.queryByTestId('dashboard-conversation-inspector-conversation-mobile-mobile')).not.toBeInTheDocument();
    });
    expect(document.activeElement).toBe(
      screen.getByTestId('dashboard-conversation-inspector-conversation-mobile-mobile-toggle'),
    );

    await view.component.toggleInspector(true);

    resizeContainers(1000);
    await waitFor(() => expect(screen.getByTestId('chat-surface')).toHaveAttribute('data-layout', 'wide'));
    expect(screen.queryByTestId('dashboard-conversation-inspector-conversation-mobile-mobile')).not.toBeInTheDocument();
    expect(screen.getByTestId('dashboard-conversation-inspector-conversation-mobile-desktop')).toBeInTheDocument();

    resizeContainers(700);
    await waitFor(() => expect(screen.getByTestId('chat-surface')).toHaveAttribute('data-layout', 'narrow'));
    expect(screen.queryByTestId('dashboard-conversation-inspector-conversation-mobile-mobile')).not.toBeInTheDocument();
    expect(screen.getByTestId('dashboard-conversation-chat')).toBeInTheDocument();
  });

  it('uses a compact tablet inspector and supports independent keyboard resizing', async () => {
    const view = render(ChatSurface, { variant: 'window', conversationId: 'conversation-resize' });
    await view.component.toggleInspector(true);
    const inspector = await screen.findByTestId('dashboard-conversation-inspector-conversation-resize-desktop');
    const resizer = screen.getByTestId('dashboard-conversation-inspector-conversation-resize-desktop-resizer');

    expect(inspector).toHaveStyle({ width: '352px' });
    await fireEvent.keyDown(resizer, { key: 'ArrowLeft' });
    expect(inspector).toHaveStyle({ width: '362px' });
    expect(window.localStorage.getItem('cognis.dashboardConversationInspector.width.v1')).toBe('362');
    expect(resizer).toHaveClass('touch-resize-handle', 'touch-resize-handle--left');
  });

  it('migrates the former default inspector width to the compact default', async () => {
    window.localStorage.setItem('cognis.dashboardConversationInspector.width.v1', '400');
    const view = render(ChatSurface, { variant: 'window', conversationId: 'conversation-migrated' });
    await view.component.toggleInspector(true);
    expect(await screen.findByTestId('dashboard-conversation-inspector-conversation-migrated-desktop'))
      .toHaveStyle({ width: '352px' });
  });

  it('switches to a selected activity session and returns to the parent scope', async () => {
    render(ChatSurface, { variant: 'window',
      conversationId: 'conversation-one',

    });

    expect(screen.getByTestId('compact-chat-scope')).toHaveTextContent('conversation:conversation-one');
    await waitFor(() => {
      expect(screen.getByTestId('compact-chat-controller-sessions'))
        .toHaveTextContent('session-root,session-predecessor');
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Rotate session' }));
    await waitFor(() => {
      expect(screen.getByTestId('compact-chat-controller-sessions'))
        .toHaveTextContent('session-rotated');
    });
    await fireEvent.click(screen.getByRole('button', { name: 'View child session' }));

    expect(screen.getByTestId('compact-chat-scope')).toHaveTextContent('session:session-child');
    expect(screen.getByTestId('child-header')).toHaveTextContent('Child session');
    expect(screen.getByTestId('dashboard-conversation-chat')).toHaveClass('flex', 'flex-col');
    await fireEvent.click(screen.getByRole('link', { name: 'Back to parent conversation' }));
    expect(screen.getByTestId('compact-chat-scope')).toHaveTextContent('conversation:conversation-one');
  });
});
